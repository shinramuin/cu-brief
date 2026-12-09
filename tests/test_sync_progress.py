from cu_brief import locking as fcntl
import tempfile
import unittest
from unittest.mock import patch

from cu_brief.archive import Archive
from cu_brief.cli import sync


class SyncProgressTest(unittest.TestCase):
    def test_plan_and_per_source_progress_match_work_and_outcomes(self):
        with tempfile.TemporaryDirectory() as folder:
            archive = Archive(folder)
            self.addCleanup(archive.db.close)
            events = []

            def reader(scan, creds, full):
                if scan.source == "mail":
                    raise RuntimeError("private message")
                for i in range(4):
                    scan.put("private scope", i, "message", "private title")
                if scan.source == "yandex":
                    scan.issue("private scope", "partial calendar")

            with (
                (archive.folder / "time.lock").open("a") as lock,
                patch("cu_brief.cli.credentials", return_value={}),
                patch("cu_brief.cli.collect_links", return_value={}),
                patch("cu_brief.cli.time.monotonic", return_value=100.0),
                patch("cu_brief.cli.importlib.import_module") as module,
            ):
                fcntl.flock(lock, fcntl.LOCK_EX)
                module.return_value.sync.side_effect = reader
                self.assertFalse(
                    sync(
                        archive,
                        ["lms", "time", "mail", "yandex", "lms"],
                        progress=events.append,
                    )
                )
            self.assertEqual(events[0], {"sources": ["lms", "time", "mail", "yandex"]})
            states = [e for e in events[1:] if e["source"] == "lms"]
            self.assertEqual(states[0]["stage"], "reading")
            self.assertTrue(
                any(e["stage"] == "reading" and e["records"] > 0 for e in states)
            )
            self.assertEqual(states[-2]["stage"], "files")
            self.assertEqual(
                states[-1], {"source": "lms", "stage": "done", "records": 4}
            )
            self.assertLess(len(states), 7)
            self.assertEqual(
                {e["source"]: e["stage"] for e in events[1:]},
                {"lms": "done", "time": "busy", "mail": "failed", "yandex": "partial"},
            )
            self.assertNotIn("private", str(events))
