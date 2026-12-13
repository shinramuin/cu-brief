"""Public university file failures must not invalidate an authenticated source."""

import contextlib
import io
import tempfile
import unittest
from unittest.mock import patch

from cu_brief import jobs
from cu_brief.archive import Archive
from cu_brief.common import HttpProblem
from cu_brief.linked_files import PREFIX, sync_links
from cu_brief.sources import time as time_source


class PublicLinkGapTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = Archive(tmp.name)
        self.db = self.archive.db
        self.addCleanup(self.db.close)
        self.db.executemany("INSERT INTO channels VALUES (?,1)", [("a",), ("b",)])
        self.post("a")
        self.get = self.enterContext(patch("cu_brief.linked_files.download"))
        self.get.side_effect = HttpProblem(403, "Restricted")
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.enterContext(patch.object(jobs, "credentials", return_value={}))
        self.enterContext(patch.object(time_source, "sync"))
        self.now = 1_900_000_000
        self.clock = self.enterContext(
            patch("cu_brief.linked_files.time", return_value=self.now)
        )

    def post(self, scope, body=PREFIX + "workshop.txt"):
        scan = self.archive.start("time")
        scan.put(scope, "post", "message", "Worksheet", body, channel=scope)
        scan.finish()

    def check(self, *, full=False):
        self.events = []
        return jobs.sync(
            self.archive,
            ["time"],
            full=full,
            new_only=not full,
            progress=self.events.append,
            content="text",
        )

    def status(self):
        return self.archive.status()["time"]

    def test_denial_changes_file_coverage_not_message_status_and_cools_for_one_day(
        self,
    ):
        self.assertTrue(self.check())
        self.assertEqual(self.events[-1]["stage"], "done")
        self.assertNotIn("sign_in_required", self.events[-1])
        self.assertEqual(self.status()["unavailable_linked_files"], 1)
        self.assertEqual(self.status()["result"], "ok")
        initial = tuple(
            self.db.execute(
                "SELECT id,state,seen FROM records WHERE kind='linked attachment'"
            ).fetchone()
        )
        held = self.db.execute("SELECT * FROM linked_file_retries").fetchone()
        self.assertEqual(held["code"], 403)
        self.assertEqual(held["retry_after"], self.now + 86400)
        self.assertEqual(len(held["version"]), 64)
        self.clock.return_value += 86399
        self.assertTrue(self.check())
        self.assertEqual(self.get.call_count, 1)
        self.assertEqual(
            tuple(
                self.db.execute(
                    "SELECT id,state,seen FROM records WHERE kind='linked attachment'"
                ).fetchone()
            ),
            initial,
        )
        self.post("b")
        self.assertTrue(self.check())
        self.assertEqual(self.get.call_count, 1)
        self.assertEqual(self.status()["unavailable_linked_files"], 2)
        self.db.execute("UPDATE channels SET joined=0 WHERE id='b'")
        self.assertEqual(self.status()["unavailable_linked_files"], 1)
        self.clock.return_value += 1
        self.get.side_effect = None
        self.get.return_value = b"Recovered"
        self.assertTrue(self.check())
        self.assertEqual(self.get.call_count, 2)
        self.assertEqual(self.status()["unavailable_linked_files"], 0)
        self.assertEqual(self.archive.search("Recovered")[0]["id"], initial[0])
        self.assertFalse(list(self.db.execute("SELECT 1 FROM linked_file_retries")))

    def test_full_and_manual_file_jobs_retry_early_and_legacy_errors_clear(self):
        self.db.execute(
            "INSERT INTO issues VALUES('time','linked files','Earlier issue')"
        )
        self.get.side_effect = HttpProblem(404, "Missing")
        self.assertTrue(self.check())
        self.assertFalse(self.status()["issues"])
        self.assertTrue(self.check(full=True))
        self.assertEqual(self.get.call_count, 2)
        totals, ok = jobs.file_jobs(self.archive, ["time"], retry=False)
        self.assertFalse(ok)
        self.assertEqual(totals["time"]["linked_files"]["unavailable"], 1)
        self.assertEqual(self.get.call_count, 3)
        self.post("a", "No link")
        self.assertTrue(self.check(full=True))
        self.assertFalse(list(self.db.execute("SELECT * FROM linked_file_retries")))
        self.assertEqual(self.status()["unavailable_linked_files"], 0)

    def test_transient_failures_are_reported_and_do_not_use_a_stale_denial(self):
        self.get.side_effect = HttpProblem(410, "Gone")
        self.assertTrue(self.check())
        self.get.side_effect = HttpProblem(503, "Unavailable")
        self.assertFalse(self.check(full=True))
        self.assertEqual(self.status()["result"], "partial")
        self.assertEqual(self.events[-1]["stage"], "partial")
        self.assertFalse(list(self.db.execute("SELECT * FROM linked_file_retries")))
        self.assertFalse(self.check())
        self.assertEqual(self.get.call_count, 3)
        self.assertTrue(self.status()["issues"])

    def test_cooldown_does_not_consume_a_download_slot_or_cross_sources(self):
        self.assertTrue(self.check())
        self.post("b", PREFIX + "notes.txt")
        self.get.side_effect = None
        self.get.return_value = b"Notes"
        counts = sync_links(self.archive, "time", limit=1, new_only=True)
        self.assertEqual(
            (counts["saved"], counts["unavailable"], counts["pending"]), (1, 1, 0)
        )
        for source, kind in [("mail", "email"), ("lms", "comment")]:
            scan = self.archive.start(source)
            scan.put("s", "p", kind, "Worksheet", PREFIX + "workshop.txt")
            self.assertEqual(
                sync_links(self.archive, source, new_only=True)["saved"], 1
            )
        self.assertEqual(self.get.call_count, 4)
