"""Historical Time data must not make each local briefing scan the entire archive."""

import tempfile
import unittest
from datetime import datetime

from cu_brief.archive import Archive
from cu_brief.attention import ZONE, attention


class AttentionIndexTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.archive = Archive(d.name)
        self.db = self.archive.db
        self.addCleanup(self.db.close)
        self.now = datetime(2026, 12, 12, 23, 45, tzinfo=ZONE)

    def test_idle_message_history_does_not_add_query_work_to_every_brief(self):
        # VM instruction count is deterministic, unlike a wall-clock budget.
        self.db.execute("""WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<5000)
            INSERT INTO records SELECT i,'time','room',cast(i as text),'message','Please register',
            '','', '', '', '', '2019-01-01T10:00:00Z','','','text','','' FROM n""")
        scan = self.archive.start("time")
        scan.put("room", "recent", "reply", "Please register", published=self.now)
        work = []
        self.db.set_progress_handler(lambda: work.append(1) or 0, 1000)
        try:
            result = attention(self.archive, at=self.now)
        finally:
            self.db.set_progress_handler(None, 0)
        self.assertEqual([r["key"] for r in result["messages to check"]], ["recent"])
        self.assertLess(len(work), 10, "Briefing still scans thousands of old rows")

    def test_same_candidates_with_legacy_schema_ties_visibility_and_nonstandard_timestamps(
        self,
    ):
        scan = self.archive.start("time")
        self.db.executemany(
            "INSERT INTO channels VALUES (?,?)", [("in", 1), ("out", 0)]
        )
        for room in ("in", "out"):
            for key, published, state in (
                ("one", "2026-12-12T10:00:00Z", ""),
                ("two", "2026-12-12T10:00:00Z", "unread"),
                ("three", "20261211T100000", ""),
                ("four", "2026-W50-3T08:00:00", ""),
                ("old", "2018-01-02", ""),
                ("self", "2026-12-11", "own"),
                ("failure", "2019-01-01", "FAILED"),
            ):
                scan.put(
                    room,
                    key,
                    "message",
                    "Submit work",
                    published=published,
                    state=state,
                    due=self.now,
                )
        results = attention(self.archive, at=self.now)
        self.assertCountEqual(
            [row["key"] for row in results["messages to check"]],
            ["one", "two", "three", "four"],
        )
        self.assertEqual(
            [r["key"] for r in results["recently marked failed"]], ["failure"]
        )
        self.db.execute("DROP INDEX IF EXISTS by_attention_exception")
        self.assertEqual(attention(self.archive, at=self.now), results)
