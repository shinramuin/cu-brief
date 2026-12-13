"""The day shortcut checks two independent sources without starting the full import."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from unittest.mock import call, patch

from cu_brief import cli, jobs
from cu_brief.archive import Archive
from cu_brief.auth import MissingCredentials
from cu_brief.common import SessionExpired
from cu_brief.sources import lms, yandex


class DayCheckTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = Archive(tmp.name)
        self.addCleanup(self.archive.db.close)
        self.events = []
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.creds = self.enterContext(
            patch.object(jobs, "credentials", side_effect=lambda s: {"source": s})
        )
        self.lms = self.enterContext(
            patch.object(lms, "check_deadlines", return_value=(2, 0))
        )
        self.events_read = self.enterContext(patch.object(yandex, "sync"))
        self.links = self.enterContext(patch.object(jobs, "collect_links"))

    def check(self):
        return jobs.check_day(self.archive, self.events.append)

    def test_only_checks_lms_and_incremental_calendar_with_one_plan(self):
        self.assertTrue(self.check())
        self.assertEqual(self.creds.call_args_list, [call("lms"), call("yandex")])
        self.assertEqual(self.events[0], {"sources": ["lms", "yandex"]})
        self.assertEqual(
            [e.get("stage") for e in self.events[1:]],
            ["reading", "done", "reading", "done"],
        )
        self.assertEqual(
            self.events[2], {"source": "lms", "stage": "done", "records": 2}
        )
        self.lms.assert_called_once()
        self.events_read.assert_called_once()
        scan, credentials, full = self.events_read.call_args.args
        self.assertTrue(scan.new_only)
        self.assertEqual(scan.content, "text")
        self.assertEqual(credentials, {"source": "yandex"})
        self.assertFalse(full)
        self.links.assert_not_called()
        self.assertEqual(
            [
                r[0]
                for r in self.archive.db.execute(
                    "SELECT source FROM runs WHERE success IS NOT NULL"
                )
            ],
            ["yandex"],
        )

    def test_busy_or_failed_lms_leaves_calendar_available(self):
        with jobs.maintenance(self.archive, "lms") as acquired:
            self.assertTrue(acquired)
            self.assertFalse(self.check())
        self.lms.assert_not_called()
        self.assertEqual(self.events[1]["stage"], "busy")
        self.assertEqual(self.events[-1]["stage"], "done")
        self.events.clear()
        self.lms.side_effect = SessionExpired("LMS")
        self.assertFalse(self.check())
        self.assertTrue(self.events[2]["sign_in_required"])
        self.assertEqual(self.events[-1]["stage"], "done")
        self.assertEqual(self.events_read.call_count, 2)

    def test_busy_calendar_does_not_undo_lms_or_claim_success(self):
        with jobs.maintenance(self.archive, "yandex") as acquired:
            self.assertTrue(acquired)
            self.assertFalse(self.check())
        self.assertEqual(self.events[2]["stage"], "done")
        self.assertEqual(self.events[-1]["stage"], "busy")
        self.events_read.assert_not_called()
        self.assertFalse(list(self.archive.db.execute("SELECT * FROM runs")))

    def test_missing_calendar_credentials_mark_only_that_service(self):
        self.creds.side_effect = [{}, MissingCredentials("missing")]
        self.assertFalse(self.check())
        self.assertEqual(self.events[2]["stage"], "done")
        self.assertEqual(self.events[-1]["stage"], "failed")
        self.assertTrue(self.events[-1]["sign_in_required"])
        self.events_read.assert_not_called()

    def test_cli_partial_is_not_complete(self):
        self.lms.return_value = (1, 3)
        with (
            patch.dict(os.environ, CU_BRIEF_HOME=str(self.archive.folder)),
            patch("sys.argv", ["cu-brief", "check-day", "--progress-json"]),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            self.assertEqual(cli.main(), 2)
        events = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(events[0], {"sources": ["lms", "yandex"]})
        self.assertEqual(events[2]["stage"], "partial")
        self.assertEqual(events[-1]["stage"], "done")
