"""Upgrades are local work. No source was checked until the plan arrives."""

import contextlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

from cu_brief import progress
from cu_brief.archive import Archive


class ArchiveSetupTest(unittest.TestCase):
    def setUp(self):
        self.home = self.enterContext(tempfile.TemporaryDirectory())
        self.db = self.enterContext(contextlib.closing(Archive(self.home).db))
        self.db.execute("""INSERT INTO records VALUES
            (1, 'lms','course/1','private key','attachment','private title.pdf',
             'private text','','','','','','','','text','v1','seen')""")
        self.db.execute("DELETE FROM record_changes")
        self.db.execute("DROP INDEX by_recent")
        self.db.execute("DROP INDEX by_source_recent")
        self.events = []

    def opened(self):
        return self.enterContext(
            contextlib.closing(Archive(self.home, prepare=self.events.append).db)
        )

    def test_only_missing_indexes_report_steps_and_repeat_opens_are_quiet(self):
        cold = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(
            contextlib.closing(Archive(cold, prepare=self.events.append).db)
        )
        self.enterContext(
            contextlib.closing(
                Archive(self.home, readonly=True, prepare=self.events.append).db
            )
        )
        self.assertEqual(self.events, [])
        self.opened()
        self.assertEqual(
            self.events, [{"preparing": {"completed": n, "total": 2}} for n in range(3)]
        )
        self.events.clear()
        self.opened()
        self.assertEqual(self.events, [])
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM record_changes").fetchone()[0], 0
        )
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 0)

    def test_stop_between_indexes_resumes_only_unfinished_work(self):
        event = threading.Event()

        def report(update):
            self.events.append(update)
            if update["preparing"]["completed"] == 1:
                event.set()

        with progress.stop_when(event), self.assertRaises(progress.StopRequested):
            Archive(self.home, prepare=report)
        self.assertEqual(len(self.events), 2)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 0)
        self.events.clear()
        self.opened()
        self.assertEqual(
            self.events, [{"preparing": {"completed": n, "total": 1}} for n in range(2)]
        )

    def test_stop_while_indexing_only_rolls_back_active_statement(self):
        event = threading.Event()
        db = self.db
        db.execute("""WITH RECURSIVE n(i) AS (SELECT 2 UNION ALL SELECT i+1 FROM n WHERE i<5000)
            INSERT INTO records SELECT i, 'lms','course/1',cast(i as text),'material','text',
             'body','','','','','','','','text','v1','seen' FROM n""")

        def signal(action, *_):
            if action == sqlite3.SQLITE_CREATE_INDEX:
                event.set()
            return sqlite3.SQLITE_OK

        db.set_authorizer(signal)
        try:
            with (
                progress.stop_when(event),
                self.assertRaises(progress.StopRequested),
                progress.interruptible(db),
            ):
                db.execute("CREATE INDEX interrupted ON records(state)")
        finally:
            db.set_authorizer(None)
        self.assertIsNone(
            db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='interrupted'"
            ).fetchone()
        )
        db.execute("CREATE INDEX resumed ON records(state)")
        self.assertEqual(db.execute("SELECT count(*) FROM records").fetchone()[0], 5000)

    def test_waiting_for_other_writer_can_stop_without_touching_its_transaction(self):
        wait = threading.Event()
        stop = threading.Event()

        def report(event):
            self.events.append(event)
            if event["preparing"].get("waiting"):
                stop.set()
                wait.set()

        def prepare():
            with progress.stop_when(stop):
                Archive(self.home, prepare=report).db.close()

        self.db.execute("BEGIN IMMEDIATE")
        with ThreadPoolExecutor(1) as pool:
            result = pool.submit(prepare)
            try:
                self.assertTrue(wait.wait(3))
                with self.assertRaises(progress.StopRequested):
                    result.result(timeout=3)
                self.assertTrue(self.db.in_transaction)
                self.assertEqual(
                    self.events[-1],
                    {"preparing": {"total": 2, "completed": 0, "waiting": True}},
                )
            finally:
                self.db.rollback()
        self.events.clear()
        self.opened()
        self.assertEqual(self.events[-1], {"preparing": {"total": 2, "completed": 2}})

    def test_short_lock_wait_resumes_silently_and_restores_the_original_timeout(self):
        waiting = threading.Event()

        def report(event):
            self.events.append(event)
            if event["preparing"].get("waiting"):
                waiting.set()

        def prepare():
            with progress.stop_when(threading.Event()):
                a = Archive(self.home, prepare=report)
                with contextlib.closing(a.db):
                    return a.db.execute("PRAGMA busy_timeout").fetchone()[0]

        self.db.execute("BEGIN IMMEDIATE")
        with ThreadPoolExecutor(1) as pool:
            result = pool.submit(prepare)
            try:
                self.assertTrue(waiting.wait(3))
            finally:
                self.db.rollback()
            self.assertEqual(
                result.result(timeout=3),
                self.db.execute("PRAGMA busy_timeout").fetchone()[0],
            )
        self.assertEqual(
            sum(bool(e["preparing"].get("waiting")) for e in self.events), 1
        )
        self.assertEqual(self.events[-1], {"preparing": {"total": 2, "completed": 2}})

    def test_opted_in_desktop_pipe_announces_control_and_indexing_before_plan(self):
        program = """
import sys
from unittest.mock import patch
from cu_brief.cli import main
with patch('cu_brief.sources.handlog.sync'):
    sys.argv=['cu-brief','sync','--source','handlog','--progress-json']
    sys.exit(main())
"""
        for opt_in in ("0", "1"):
            with self.subTest(opt_in=opt_in):
                result = subprocess.run(
                    [sys.executable, "-c", program],
                    input=b"",
                    capture_output=True,
                    check=True,
                    env=dict(
                        os.environ,
                        CU_BRIEF_HOME=self.home,
                        CU_BRIEF_CONTROL="stdin",
                        CU_BRIEF_ARCHIVE_PROGRESS=opt_in,
                    ),
                    timeout=15,
                )
                events = [json.loads(line) for line in result.stdout.splitlines()]
                self.assertEqual(events[0], {"control": "ready"})
                position = events.index({"sources": ["handlog"]})
                self.assertEqual(position, 4 if opt_in == "1" else 1)
                self.assertEqual(events[-1]["stage"], "done")
                self.assertNotIn(b"private", result.stdout)
                self.db.execute("DROP INDEX by_recent")
                self.db.execute("DROP INDEX by_source_recent")
