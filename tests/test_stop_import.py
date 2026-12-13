"""A desktop stop request only affects the reader that owns its input pipe."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

from cu_brief import jobs, progress
from cu_brief.archive import Archive, Scan
from cu_brief.common import Api
from cu_brief.library import save_original
from cu_brief.read_ahead import read_ahead
from cu_brief.sources import handlog
from cu_brief.sources.handlog_model import Entry


class StopImportTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = Archive(tmp.name)
        self.addCleanup(self.archive.db.close)
        self.stop = threading.Event()
        self.events = []
        self.enterContext(patch("cu_brief.jobs.credentials", return_value={}))

    def test_pipe_requires_explicit_opt_in_and_stop_marker(self):
        program = """
import sys
from unittest.mock import patch
from threading import Event
from cu_brief.cli import main
from cu_brief.progress import checkpoint

wait = sys.argv.pop() == 'wait'
def read(*_):
    if wait:
        for _ in range(200):
            checkpoint()
            Event().wait(.01)

with patch('cu_brief.sources.handlog.sync', read):
    sys.argv = ['cu-brief', 'sync', '--source', 'handlog', '--progress-json']
    sys.exit(main())
"""
        for control, marker, expected in (
            ("stdin", b"!", 130),
            ("stdin", b"", 0),
            ("stdin", b"x", 0),
            ("", b"!", 0),
        ):
            with self.subTest(control=control, marker=marker):
                result = subprocess.run(
                    [sys.executable, "-c", program, "wait" if expected else "finish"],
                    check=False,
                    input=marker,
                    capture_output=True,
                    env=dict(
                        os.environ,
                        CU_BRIEF_HOME=str(self.archive.folder),
                        CU_BRIEF_CONTROL=control,
                    ),
                    timeout=12,
                )
                events = [json.loads(line) for line in result.stdout.splitlines()]
                self.assertEqual(result.returncode, expected, result.stderr)
                self.assertEqual(
                    events[0],
                    {"control": "ready"} if control else {"sources": ["handlog"]},
                )
                if expected:
                    self.assertEqual(events[-1], {"control": "stopped"})
                else:
                    self.assertEqual(events[-1]["stage"], "done")

    def test_incomplete_scope_preserves_record_cursor_gaps_and_last_success(self):
        old = self.archive.start("handlog")
        old.put("one", "old", "article", "Existing", "Earlier")
        old.complete("one", "10")
        old.finish()
        before = self.archive.status()["handlog"]["success"]
        old.issue("previous", "Existing issue")

        def read(scan, *_):
            scan.put("one", "new", "article", "New", "Keep this")
            self.stop.set()
            with scan.guard("one"):
                scan.complete("one", "20")

        with (
            patch.object(handlog, "sync", read),
            progress.stop_when(self.stop),
            self.assertRaises(progress.StopRequested),
        ):
            jobs.sync(self.archive, ["handlog", "mail"], progress=self.events.append)
        status = self.archive.status()
        self.assertEqual(status["handlog"]["result"], "stopped")
        self.assertEqual(status["handlog"]["success"], before)
        self.assertEqual(status["handlog"]["records"], 2)
        self.assertEqual(status["mail"]["result"], "never synced")
        self.assertEqual(Scan(self.archive, "handlog").checkpoint("one"), "10")
        issues = self.archive.db.execute("SELECT scope FROM issues").fetchall()
        self.assertEqual([x[0] for x in issues], ["previous"])
        with jobs.maintenance(self.archive, "handlog") as acquired:
            self.assertTrue(acquired)
        with patch.object(handlog, "sync"):
            self.assertTrue(jobs.sync(self.archive, ["handlog"]))

    def test_stopping_time_recent_pass_leaves_the_history_reader_running(self):
        with jobs.locked_scan(self.archive, "time", False, "text"):
            before = self.archive.status()["time"]

            def read(scan, *_):
                self.assertTrue(scan.during_history)
                self.stop.set()
                scan.complete("one", "42")

            with (
                progress.stop_when(self.stop),
                patch("cu_brief.sources.time.sync", read),
                self.assertRaises(progress.StopRequested),
            ):
                jobs.sync(
                    self.archive, ["time"], new_only=True, progress=self.events.append
                )
            self.assertEqual(self.archive.status()["time"], before)
            row = self.archive.db.execute("SELECT 1 FROM new_entry_cursors").fetchone()
            self.assertIsNone(row)
            self.assertTrue(self.events[-1]["during_history"])

    def test_stop_between_sources_keeps_finished_lms_check_and_never_opens_calendar(
        self,
    ):
        def publish(event):
            self.events.append(event)
            if event.get("stage") == "done":
                self.stop.set()

        with (
            progress.stop_when(self.stop),
            patch("cu_brief.sources.lms.check_deadlines", return_value=(2, 0)),
            patch("cu_brief.sources.yandex.sync") as calendar,
            self.assertRaises(progress.StopRequested),
        ):
            jobs.check_day(self.archive, publish)
        self.assertEqual(self.events[-1]["stage"], "done")
        calendar.assert_not_called()
        self.assertEqual(self.archive.status()["yandex"]["result"], "never synced")

    def test_stop_reaches_streamed_reads_without_sharing_foreground_progress(self):
        from cu_brief.file_io import read_response

        client = MagicMock()
        response = MagicMock()
        seen = []

        def pieces():
            yield b"first"
            self.stop.set()
            yield b"stop"
            seen.append("drained")

        def fetch(_client, _path):
            list(progress.track("emails", [1]))
            return read_response(response)

        response.iter_content.return_value = pieces()
        monitor = progress.SourceProgress("mail", self.events.append)
        with (
            progress.stop_when(self.stop),
            monitor.monitor(),
            read_ahead(lambda: client, fetch=fetch) as start,
            self.assertRaises(progress.StopRequested),
        ):
            start("/mail").result(timeout=3)
        self.assertEqual(self.events, [])
        self.assertEqual(seen, [])
        response.__exit__.assert_called_once()
        client.http.close.assert_called_once()
        progress.checkpoint()

    def test_no_read_is_submitted_after_stop_during_worker_preparation(self):
        client = MagicMock()

        def open_client():
            self.stop.set()
            return client

        with (
            progress.stop_when(self.stop),
            read_ahead(open_client) as start,
            self.assertRaises(progress.StopRequested),
        ):
            start("/unneeded")
        client.json.assert_not_called()
        client.http.close.assert_called_once()

    def test_stop_before_next_request_and_saved_file(self):
        progress.checkpoint()
        client = Api("https://example.org")
        self.addCleanup(client.http.close)
        Scan(self.archive, "mail").put(
            "m", "f", "attachment", "file.pdf", "", coverage="deferred"
        )

        def publish(event):
            if event.get("stage") == "local":
                self.stop.set()

        with progress.stop_when(self.stop):
            with (
                patch("cu_brief.extract.parse_deferred") as parse,
                self.assertRaises(progress.StopRequested),
            ):
                jobs.parse_saved(self.archive, ["mail"], "all", publish)
            parse.assert_not_called()
            with (
                patch.object(client.http, "request") as get,
                self.assertRaises(progress.StopRequested),
            ):
                client.request("GET", "/")
            get.assert_not_called()
        progress.checkpoint()
        with jobs.maintenance(self.archive, "mail") as acquired:
            self.assertTrue(acquired)

    def test_stop_mid_download_discards_temporary_file_without_replacing_saved_original(
        self,
    ):
        args = (self.archive, "lms", "course", "file", 1, "notes.pdf")
        previous = save_original(*args, b"saved")

        def chunks(size):
            yield b"new"
            self.stop.set()
            yield b"incomplete"

        stream = MagicMock(status_code=200, headers={})
        stream.__enter__.return_value = stream
        stream.iter_content.side_effect = chunks
        with progress.stop_when(self.stop), self.assertRaises(progress.StopRequested):
            save_original(*args, stream)
        stream.__exit__.assert_called_once()
        self.assertEqual(list(self.archive.folder.rglob(".incoming-*")), [])
        self.assertEqual(previous.read_bytes(), b"saved")
        row = self.archive.db.execute("SELECT path FROM file_originals").fetchone()
        self.assertEqual(self.archive.folder / "files" / row["path"], previous)

    def test_handbook_stops_without_draining_the_entire_directory(self):
        entries = [Entry(str(i), str(i), "", "", False) for i in range(100)]

        def load(*_):
            self.stop.set()
            return "Title", "Content", "text"

        with (
            progress.stop_when(self.stop),
            patch.object(handlog, "fetch", return_value=None),
            patch("cu_brief.sources.handlog_reader.directory", return_value=entries),
            patch("cu_brief.sources.handlog_reader.read", side_effect=load) as read,
            self.assertRaises(progress.StopRequested),
        ):
            jobs.sync(self.archive, ["handlog"], progress=self.events.append)
        self.assertGreaterEqual(read.call_count, 1)
        self.assertLessEqual(read.call_count, 3)
        self.assertEqual(self.archive.status()["handlog"]["result"], "stopped")
