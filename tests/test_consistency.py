"""Regression tests for archive identity, writer coordination and file upgrades."""

import contextlib
import io
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

from cu_brief import cli
from cu_brief import locking as fcntl
from cu_brief.archive import Archive
from cu_brief.common import Problem
from cu_brief.extract import parse_deferred


class ConsistencyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.dict(os.environ, {"CU_BRIEF_HOME": tmp.name}))
        self.archive = Archive()
        self.addCleanup(self.archive.db.close)

    def test_removed_citation_never_opens_another_record_after_restart(self):
        original = self.archive.start("lms")
        original.put("day", "a", "task", "stable")
        original.put("day", "b", "task", "removed")
        original.finish()
        stable = self.archive.search("stable")[0]["id"]
        retired = self.archive.search("removed")[0]["id"]
        refresh = self.archive.start("lms")
        refresh.put("day", "a", "task", "edited")
        refresh.complete("day")
        refresh.finish()
        self.assertIsNone(self.archive.read(retired))
        reopened = Archive()
        with contextlib.closing(reopened.db):
            other = reopened.start("mail")
            other.put("inbox", "z", "letter", "unrelated")
            other.finish()
            self.assertIsNone(reopened.read(retired))
            self.assertEqual(reopened.read(stable)["title"], "edited")
            self.assertGreater(reopened.search("unrelated")[0]["id"], retired)
            self.assertEqual(reopened.search("removed"), [])

    def invoke(self, *args):
        mask = os.umask(0o077)
        try:
            with (
                patch.object(sys, "argv", ["cu-brief", *args]),
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                return cli.main()
        finally:
            os.umask(mask)

    def test_file_maintenance_respects_both_writer_locks(self):
        for lock in ("lms", "time.new"):
            source = lock.split(".")[0]
            with (self.archive.folder / (lock + ".lock")).open("a") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                for command, func in (
                    ("retry-files", "retry"),
                    ("save-files", "backfill"),
                ):
                    with (
                        self.subTest(command=command, lock=lock),
                        patch(
                            "cu_brief.retry_files." + func,
                            return_value={source: {"failed": 0, "deferred": 0}},
                        ) as work,
                        patch(
                            "cu_brief.linked_files.sync_links", return_value={}
                        ) as links,
                    ):
                        self.assertEqual(self.invoke(command, "--source", source), 2)
                        work.assert_not_called()
                        links.assert_not_called()

    def test_channel_repair_does_not_change_source_freshness(self):
        s = self.archive.start("time")
        s.issue("channel/file/42", "unavailable")
        s.finish()
        self.archive.db.execute("INSERT INTO channels VALUES('channel',1)")
        before = self.archive.status()["time"]["success"]
        with (
            patch("cu_brief.sources.time.sync") as sync,
            patch("cu_brief.jobs.credentials", return_value={}),
        ):
            sync.side_effect = lambda *a, **k: self.archive.db.execute(
                "DELETE FROM issues"
            )
            self.assertEqual(self.invoke("retry-time"), 0)
            self.assertEqual(sync.call_args.kwargs["only_channels"], {"channel"})
        self.assertEqual(self.archive.status()["time"]["success"], before)

    def test_offline_upgrade_failure_preserves_searchable_text_and_retry_state(self):
        s = self.archive.start("lms")
        s.put(
            "week",
            "1",
            "attachment",
            "slides.pptx",
            "Lecture transcript",
            state="parse:text",
            coverage="deferred",
            version="1",
        )
        s.finish()
        with (
            patch("cu_brief.extract.original_path", return_value="slides.pptx"),
            patch(
                "cu_brief.extract.extract_original",
                side_effect=Problem("OCR unavailable"),
            ),
        ):
            self.assertFalse(parse_deferred(self.archive, "lms", "all", lambda: None))
        entry = self.archive.search("transcript")[0]
        self.assertEqual(
            (entry["coverage"], entry["state"]), ("deferred", "parse:text")
        )

    def test_failed_full_refresh_preserves_gaps_until_a_successful_scan(self):
        old = self.archive.start("lms")
        old.issue("week", "missing page")
        old.finish()
        failed = self.archive.start("lms")
        failed.finish("connection error")
        self.assertEqual(len(self.archive.status()["lms"]["issues"]), 2)
        repeat = self.archive.start("lms")
        repeat.issue("week", "missing page")
        self.assertFalse(repeat.finish())
        self.assertEqual(len(self.archive.status()["lms"]["issues"]), 1)
        self.assertTrue(self.archive.start("lms").finish())
        self.assertEqual(self.archive.status()["lms"]["issues"], [])

    def test_reader_observes_one_snapshot_without_blocking_a_writer(self):
        scan = self.archive.start("mail")
        scan.put("inbox", "1", "letter", "before")
        reader = Archive.for_query()
        with contextlib.closing(reader.db):
            self.assertTrue(reader.search("before"))
            scan.put("inbox", "1", "letter", "after")
            self.assertTrue(reader.search("before"))
            self.assertTrue(self.archive.search("after"))
            import sqlite3

            with self.assertRaises(sqlite3.OperationalError):
                reader.db.execute("DELETE FROM records")

    def test_interruption_releases_writer_and_records_failure(self):
        with (
            patch("cu_brief.sources.handlog.sync", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            cli.sync(self.archive, ["handlog"])
        self.assertEqual(self.archive.status()["handlog"]["result"], "failed")
        with patch("cu_brief.sources.handlog.sync"):
            self.assertTrue(cli.sync(self.archive, ["handlog"]))

    def test_busy_source_does_not_block_independent_or_duplicate_requests(self):
        with (
            (self.archive.folder / "lms.lock").open("a") as handle,
            patch(
                "cu_brief.retry_files.retry", return_value={"mail": {"failed": 0}}
            ) as work,
        ):
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(
                self.invoke(
                    "retry-files",
                    "--source",
                    "lms",
                    "--source",
                    "mail",
                    "--source",
                    "mail",
                ),
                2,
            )
            self.assertEqual(work.call_count, 1)
            self.assertEqual(work.call_args.args[1], ["mail"])

    def test_event_end_uses_full_calendar_record_but_returns_a_short_excerpt(self):
        from datetime import datetime

        from cu_brief.attention import ZONE, attention

        now = datetime(2026, 12, 12, 0, 15, tzinfo=ZONE)
        scan = self.archive.start("yandex")
        for key, body in [
            ("shared", "end: 2026-12-11T21:40:00Z"),
            ("ical", "DTSTART: 20261211T180000\nDTEND: 20261211T190000"),
            ("past", "end: 2026-12-11T21:15:00Z"),
        ]:
            scan.put(
                "cal",
                key,
                "event",
                key,
                "x" * 1700 + "\n" + body,
                due="2026-12-11T23:40:00+03:00",
            )
        events = attention(self.archive, at=now)["events"]
        self.assertEqual({row["key"] for row in events}, {"shared", "ical"})
        self.assertTrue(all(len(row["excerpt"]) <= 1600 for row in events))

    def test_existing_database_upgrades_without_changing_citations(self):
        s = self.archive.start("lms")
        s.put("week", "1", "task", "legacy")
        s.finish()
        rid = self.archive.search("legacy")[0]["id"]
        db = self.archive.db
        db.execute("DROP TRIGGER remember_retired_id")
        db.execute("DROP TABLE retired_record_id")
        migrated = Archive()
        with contextlib.closing(migrated.db):
            self.assertEqual(migrated.read(rid)["title"], "legacy")
            refresh = migrated.start("lms")
            refresh.complete("week")
            refresh.put("week", "2", "task", "replacement")
            refresh.finish()
            self.assertIsNone(migrated.read(rid))
            self.assertGreater(migrated.search("replacement")[0]["id"], rid)
            self.assertEqual(
                migrated.db.execute("PRAGMA integrity_check").fetchone()[0], "ok"
            )
            migrated.db.execute("INSERT INTO idx(idx,rank) VALUES('integrity-check',1)")

    def test_related_records_keep_mail_threads_across_folders_only(self):
        for source in ("time", "mail"):
            scan = self.archive.start(source)
            scan.put("inbox", "1", "message", "root")
            scan.put("sent", "2", "reply", "reply", parent="1")
            scan.finish()
            rid = self.archive.search("root", source)[0]["id"]
            self.assertEqual(len(self.archive.related(rid)), int(source == "mail"))

    def test_related_finds_root_children_and_siblings_with_indexed_parent_probes(self):
        scan = self.archive.start("time")
        for key, parent in [
            ("root", ""),
            ("a", "root"),
            ("b", "root"),
            ("file", "a"),
            ("other", ""),
        ]:
            scan.put("chat", key, "message", key, parent=parent)
        rid = self.archive.search("a")[0]["id"]
        queries = []
        self.archive.db.set_trace_callback(queries.append)
        rows = self.archive.related(rid)
        self.archive.db.set_trace_callback(None)
        self.assertEqual([r["key"] for r in rows], ["root", "b", "file"])
        self.assertEqual(self.archive.related(rid, offset=1, limit=1), rows[1:2])
        plan = list(self.archive.db.execute("EXPLAIN QUERY PLAN " + queries[-1]))
        self.assertTrue(any("by_parent" in r[3] for r in plan), plan)

    def test_targeted_thread_does_not_race_time_file_repair(self):
        from cu_brief.jobs import maintenance

        with (
            maintenance(self.archive, "time") as acquired,
            patch("cu_brief.jobs.credentials") as credentials,
        ):
            self.assertTrue(acquired)
            self.assertEqual(self.invoke("sync-thread", "a" * 26), 1)
            credentials.assert_not_called()

    def test_status_and_gap_cleanup_commit_together(self):
        import sqlite3

        old = self.archive.start("lms")
        old.issue("week", "missing page")
        old.finish()
        new = self.archive.start("lms")
        self.archive.db.execute("""CREATE TEMP TRIGGER simulate_error
            BEFORE UPDATE ON runs BEGIN SELECT RAISE(ABORT, 'fixture'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            new.finish()
        self.assertEqual(len(self.archive.status()["lms"]["issues"]), 1)
        self.archive.db.execute("DROP TRIGGER simulate_error")
        self.assertTrue(new.finish())
        self.assertFalse(self.archive.status()["lms"]["issues"])

    def test_partial_traversal_does_not_remove_unvisited_gaps(self):
        old = self.archive.start("lms")
        old.issue("week/1", "missing page")
        old.finish()
        current = self.archive.start("lms")
        current.issue("weeks", "could not load directory")
        self.assertFalse(current.finish())
        self.assertEqual(
            {r["scope"] for r in self.archive.status()["lms"]["issues"]},
            {"week/1", "weeks"},
        )
