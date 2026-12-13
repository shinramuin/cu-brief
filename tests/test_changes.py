"""Import activity is observed locally and independent of provider timestamps."""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from cu_brief.archive import Archive
from cu_brief.common import Problem


class ChangesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.a = Archive(self.root)
        self.db = self.a.db
        self.addCleanup(self.db.close)
        self.scan = self.a.start("lms")

    def page(self, **args):
        from cu_brief.changes import recent_changes

        return recent_changes(self.a, **args)

    def test_existing_archive_can_open_while_a_writer_is_active(self):
        # A quick job must reach the per-service lock without waiting for a
        # different import to commit. Use zero timeout to make contention visible.
        started = self.page()["tracking_started_at"]
        connect = sqlite3.connect

        def immediate(*args, **kwargs):
            return connect(*args, **{**kwargs, "timeout": 0})

        with self.db, patch("cu_brief.archive.sqlite3.connect", immediate):
            self.db.execute("BEGIN IMMEDIATE")
            self.scan.put("one", "task", "assignment", "Uncommitted")
            other = Archive(self.root)
            self.addCleanup(other.db.close)
            self.assertFalse(other.db.in_transaction)
            self.assertEqual(other.db.total_changes, 0)
            self.assertEqual(other.search("Uncommitted"), [])
        self.assertEqual(len(other.search("Uncommitted")), 1)
        self.assertEqual(self.page()["tracking_started_at"], started)

    def test_interrupted_setup_restores_the_missing_tracking_marker(self):
        self.db.execute("DELETE FROM change_tracking")
        restored = Archive(self.root)
        self.addCleanup(restored.db.close)
        self.assertIsNotNone(self.page()["tracking_started_at"])
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM change_tracking").fetchone()[0], 1
        )

    def test_arrival_updated_status_and_moved_dates_have_one_row_per_record(self):
        def task(**options):
            self.scan.put("task/3", "task", "assignment", "Тест", **options)
            return self.page()["items"][0]

        item = task(body="summary", published="2001-01-01")
        self.assertEqual(item["change"], "added")
        self.assertEqual(item["published"], "2001-01-01")
        self.assertGreater(datetime.fromisoformat(item["changed_at"]).year, 2001)
        self.assertEqual(task(body="second")["change"], "updated")
        self.assertEqual(task(state="Review")["change"], "status")
        self.assertEqual(task(state="Review", due="2030-01-01")["change"], "date")
        self.assertEqual([x["id"] for x in self.page()["items"]], [item["id"]])
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM record_changes").fetchone()[0], 1
        )

    def test_repeated_refresh_metadata_and_reconciliation_do_not_create_activity(self):
        self.scan.put("task/3", "task", "assignment", "Тест", "text")
        self.db.execute("UPDATE record_changes SET changed_at=1")
        scan = self.a.start("lms")
        scan.put(
            "task/3",
            "task",
            "assignment",
            "Тест",
            "text",
            version="a",
            channel="course",
        )
        scan.complete("task/3")
        scan.put("basic", "info", "student information", "Student", "profile")
        scan.put("basic", "info2", "course information", "Course", "roster")
        self.assertEqual(self.page()["items"], [])
        self.assertEqual(
            self.db.execute("SELECT changed_at FROM record_changes").fetchone()[0], 1
        )
        self.a.start("lms").complete("task/3")
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM record_changes").fetchone()[0], 0
        )

    def test_only_visible_changes_roll_over_by_elapsed_hours(self):
        self.scan.put("1", "t1", "assignment", "First")
        self.scan.put("2", "t2", "assignment", "Second")
        self.scan.put("3", "t3", "attachment", "Saved.pdf", "long" * 1000)
        self.db.execute(
            "UPDATE record_changes SET changed_at=unixepoch()-90000 WHERE record_id=1"
        )
        time = self.a.start("time")
        time.put("left", "m", "message", "hidden")
        time.put("joined", "p", "reply", "reply")
        self.db.execute("INSERT INTO channels VALUES('left',0)")
        page = self.page(limit=2)
        self.assertEqual([x["title"] for x in page["items"]], ["reply", "Saved.pdf"])
        self.assertLessEqual(len(page["items"][1]["excerpt"]), 400)
        self.assertEqual(page["next_offset"], 2)
        self.assertIsNone(self.page(offset=2)["next_offset"])
        self.assertEqual(
            [x["title"] for x in self.page(source="lms", hours=48)["items"]],
            ["Saved.pdf", "Second", "First"],
        )
        self.assertNotIn("hidden", json.dumps(self.page()))
        self.assertIsNotNone(page["tracking_started_at"])
        self.assertIsNotNone(datetime.fromisoformat(page["tracking_started_at"]).tzinfo)
        self.assertEqual(self.page(source="time")["items"][0]["kind"], "reply")

    def test_legacy_read_is_explicit_and_never_backdates_records_on_upgrade(self):
        self.scan.put("1", "task", "assignment", "Saved")
        for (name,) in self.db.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE 'record_change_%'"
        ).fetchall():
            self.db.execute(f"DROP TRIGGER {name}")
        self.db.execute("DROP TABLE record_changes")
        self.db.execute("DROP TABLE change_tracking")
        from cu_brief.changes import recent_changes

        old = Archive(self.root, readonly=True)
        self.addCleanup(old.db.close)
        legacy_page = recent_changes(old)
        self.assertIsNone(legacy_page["tracking_started_at"])
        self.assertEqual(legacy_page["items"], [])
        self.assertEqual(old.db.total_changes, 0)
        upgraded = Archive(self.root)
        self.addCleanup(upgraded.db.close)
        self.assertEqual(self.page()["items"], [])
        upgraded.start("lms").put("1", "task", "assignment", "Saved", "edit")
        self.assertEqual(self.page()["items"][0]["change"], "updated")

    def test_change_marker_rolls_back_with_the_record(self):
        with self.assertRaises(sqlite3.IntegrityError), self.db:
            self.db.execute("BEGIN")
            self.scan.put("1", "task", "assignment", "Draft")
            self.db.execute("INSERT INTO channels VALUES('empty',NULL)")
        self.assertEqual(self.page()["items"], [])

    def test_rejects_bad_filters(self):
        for args in (
            {"source": "nope"},
            {"hours": 0},
            {"hours": 721},
            {"limit": 51},
            {"offset": -1},
            {"hours": True},
        ):
            with self.subTest(**args), self.assertRaises(Problem):
                self.page(**args)

    def test_cli_and_readonly_agent_return_the_same_page(self):
        from cu_brief import agent

        self.scan.put("task/7", "task", "assignment", "Финансы", published="2004-01-01")
        with patch.dict(
            os.environ,
            {"CU_BRIEF_HOME": self.root, "PYTHONIOENCODING": "utf-8", "PYTHONPATH": ""},
        ):
            output = subprocess.run(
                [
                    sys.executable,
                    "-S",
                    "-m",
                    "cu_brief.cli",
                    "changes",
                    "--hours",
                    "48",
                    "--source",
                    "lms",
                ],
                cwd=Path(__file__).resolve().parents[1],
                check=False,
                capture_output=True,
                timeout=10,
            )
            self.assertEqual(output.returncode, 0, output.stderr)
            page = agent.recent_changes(hours=48, source="lms")
            self.assertEqual(json.loads(output.stdout), page)
            self.assertEqual(page["items"][0]["title"], "Финансы")
