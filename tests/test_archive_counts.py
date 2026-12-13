"""Read-only aggregate queries should not walk excluded chat histories."""

import tempfile
import unittest

from cu_brief.archive import Archive
from cu_brief.library import save_original
from cu_brief.study import file_coverage, originals


class CountsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.archive = Archive(folder.name)
        self.db = self.archive.db
        self.addCleanup(self.db.close)
        self.db.execute("INSERT INTO channels VALUES ('left',0),('current',1)")

    def test_status_skips_large_unjoined_history_and_includes_local_only_scopes(self):
        self.assertEqual(self.archive.status()["time"]["records"], 0)
        scan = self.archive.start("time")
        with self.db:
            self.db.execute("BEGIN")
            for i in range(2500):
                scan.put("left", i, "message", "hidden")
            scan.put("current", "a", "message", "current")
            scan.put("current", "b", "reply", "reply")
            scan.put("local-only", "c", "attachment", "notes", coverage="deferred")
            scan.put("left", "d", "attachment", "gone", coverage="unavailable")
        steps = []
        self.db.set_progress_handler(lambda: steps.append(1) or 0, 500)
        status = self.archive.status()["time"]
        self.db.set_progress_handler(None, 0)
        self.assertEqual(status["records"], 3)
        self.assertEqual(status["files_needing_extraction"], 1)
        self.assertEqual(status["discovered_channels"], 1)
        self.assertLess(len(steps), 20)
        self.db.execute("UPDATE channels SET joined=1 WHERE id='left'")
        self.assertEqual(self.archive.status()["time"]["records"], 2504)

    def test_originals_filter_version_visibility_pagination_and_casefold_once(self):
        for source, scope, count in (
            ("lms", "course", 42),
            ("time", "left", 3),
            ("time", "current", 2),
            ("time", "local", 1),
        ):
            scan = self.archive.start(source)
            for i in range(count):
                key = str(i)
                title = f"Лекция {i}.txt"
                scan.put(scope, key, "attachment", title, version="1", channel="ГРУППА")
                save_original(self.archive, source, scope, key, "1", title, b"notes")
        self.db.execute("UPDATE records SET version='2' WHERE source='lms' AND key='5'")
        self.assertEqual(
            file_coverage(self.archive),
            {
                "lms": {"indexed": 42, "available": 41},
                "time": {"indexed": 3, "available": 3},
            },
        )
        all_files = originals(self.archive)
        self.assertEqual((len(all_files["files"]), all_files["total"]), (40, 44))
        self.assertEqual(originals(self.archive, "группа", "time")["total"], 3)
        self.assertEqual(originals(self.archive, source="time")["total"], 3)
        self.assertEqual(originals(self.archive, "лекция", "lms", 100)["total"], 41)
        self.assertEqual(originals(self.archive, "absent", "lms", 100)["total"], 0)
        queries = []
        self.db.set_trace_callback(queries.append)
        page = originals(self.archive, "ЛЕКЦИЯ", "lms", 40)
        self.db.set_trace_callback(None)
        self.assertEqual(len(page["files"]), 1)
        self.assertEqual(page["total"], 41)
        self.assertEqual(len([s for s in queries if "fold(" in s]), 1)

    def test_before_manifest_creation_keeps_pending_handbook_coverage(self):
        self.archive.start("handlog").put(
            "h",
            "rules",
            "handbook article",
            "rules",
            "https://static.centraluniversity.ru/rules.pdf\nhttps://static.centraluniversity.ru/more.pdf",
        )
        self.assertEqual(
            originals(self.archive),
            {
                "files": [],
                "total": 0,
                "offset": 0,
                "coverage": {"handlog": {"indexed": 2, "available": 0}},
            },
        )

    def test_file_coverage_uses_version_index_and_still_reads_older_archives(self):
        self.archive.start("lms").put("c", "file", "attachment", "Work", version="v")
        save_original(self.archive, "lms", "c", "file", "v", "Work.pdf", b"doc")
        queries = []
        self.db.set_trace_callback(queries.append)
        before = file_coverage(self.archive)
        self.db.set_trace_callback(None)
        q = next(q for q in queries if "JOIN file_originals" in q)
        plan = list(self.db.execute("EXPLAIN QUERY PLAN " + q))
        self.assertTrue(any("INDEX by_file_version" in r[3] for r in plan), plan)
        self.db.execute("DROP INDEX by_file_version")
        self.assertEqual(file_coverage(self.archive), before)
