import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from cu_brief.archive import Archive
from cu_brief.extract import attachment


class LibraryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = Archive(tmp.name)
        self.addCleanup(self.archive.db.close)
        self.scan = self.archive.start("lms")

    def test_file_maintenance_visits_attachments_instead_of_all_messages(self):
        from cu_brief.retry_files import backfill, retry

        db = self.archive.db
        scan = self.archive.start("time")
        db.executemany("INSERT INTO channels VALUES (?,?)", [("mine", 1), ("left", 0)])
        with db:
            db.execute("BEGIN")
            for i in range(2500):
                scan.put("mine", str(i), "message", "Ordinary post", "Hello")
            scan.put("mine", "f", "attachment", "Notes.txt", "Text", version="1")
            scan.put("left", "f", "attachment", "Left.txt", coverage="unavailable")
        with patch("cu_brief.retry_files.loader") as loader:
            for operation in ("backfill", "retry"):
                with self.subTest(operation=operation):
                    chunks = []
                    db.set_progress_handler(
                        lambda steps=chunks: steps.append(1) or 0, 500
                    )
                    try:
                        if operation == "backfill":
                            result = backfill(self.archive, ["time"], limit=0)
                            self.assertEqual(result["time"]["deferred"], 1)
                        else:
                            self.assertEqual(retry(self.archive, ["time"]), {})
                    finally:
                        db.set_progress_handler(None, 0)
                    self.assertLess(len(chunks), 6)
            loader.assert_not_called()

    def test_video_reuses_transcript_on_rescan_and_decodes_changed_version(self):
        source = Mock(side_effect=[b"original video", b"edited video"])
        with patch(
            "cu_brief.extract.transcribe", side_effect=["old speech", "new speech"]
        ) as speech:
            for version in ("1", "1", "2"):
                scan = self.archive.start("lms")
                attachment(scan, "course", "video", version, "lecture.mp4", "", source)
                scan.complete("course")
                record = self.archive.db.execute(
                    "SELECT body,coverage FROM records"
                ).fetchone()
                self.assertEqual(
                    tuple(record),
                    (
                        ("old speech" if version == "1" else "new speech")
                        + "\nVisual track not indexed.",
                        "partial",
                    ),
                )
            self.assertEqual((speech.call_count, source.call_count), (2, 2))

    def test_video_with_no_speech_retries_from_local_original(self):
        source = Mock(return_value=b"video")
        with patch(
            "cu_brief.extract.transcribe", side_effect=["", "audible now"]
        ) as speech:
            for _ in range(2):
                attachment(
                    self.scan,
                    "scope",
                    "clip",
                    "1",
                    "clip",
                    "",
                    source,
                    mime="video/mp4",
                )
            self.assertEqual((speech.call_count, source.call_count), (2, 1))
            self.assertEqual(len(self.archive.search("audible")), 1)

    def test_video_backfills_a_missing_original_without_losing_its_transcript(self):
        body = "Recorded speech\nVisual track not indexed."
        self.scan.put(
            "scope",
            "clip",
            "attachment",
            "clip.mp4",
            body,
            coverage="partial",
            version="1",
        )
        loader = Mock(side_effect=[OSError("download interrupted"), b"restored"])
        with patch("cu_brief.extract.transcribe") as speech:
            for _ in range(2):
                scan = self.archive.start("lms")
                attachment(scan, "scope", "clip", "1", "clip.mp4", "", loader)
                self.assertEqual(len(self.archive.search("Recorded")), 1)
            self.assertEqual(loader.call_count, 2)
            speech.assert_not_called()
        from cu_brief.library import original_path

        self.assertEqual(
            original_path(self.archive, "lms", "scope", "clip", "1").read_bytes(),
            b"restored",
        )

    def test_retains_opaque_versions_and_deduplicates_between_records(self):
        from cu_brief.library import original_path

        for key, version, data in [
            ("a", "1", b"first"),
            ("b", "1", b"first"),
            ("a", "2", b"second"),
        ]:
            attachment(
                self.scan,
                "scope",
                key,
                version,
                "../../sample.xyz",
                "",
                lambda data=data: data,
                channel="Course/1",
            )
        paths = [
            original_path(self.archive, "lms", "scope", key, version)
            for key, version in [("a", "1"), ("b", "1"), ("a", "2")]
        ]
        self.assertEqual(
            [p.read_bytes() for p in paths], [b"first", b"first", b"second"]
        )
        self.assertEqual(paths[0].stat().st_ino, paths[1].stat().st_ino)
        if os.name != "nt":
            self.assertEqual(os.stat(paths[0]).st_mode & 0o077, 0)
        self.assertTrue(paths[0].is_relative_to(self.archive.folder / "files" / "lms"))

    def test_cache_backfills_missing_original_without_erasing_index(self):
        from cu_brief.library import original_path

        self.scan.put("s", "k", "attachment", "text.txt", "indexed", version="1")
        get = Mock(return_value=b"text")
        for _ in range(2):
            attachment(self.scan, "s", "k", "1", "text.txt", "", get)
        self.assertEqual(get.call_count, 1)
        self.assertEqual(
            original_path(self.archive, "lms", "s", "k", "1").read_bytes(), b"text"
        )
        self.assertEqual(
            self.archive.db.execute("SELECT body FROM records").fetchone()[0], "indexed"
        )

    def test_backfill_resumes_and_counts_failures(self):
        from cu_brief.retry_files import backfill

        for key in ["a", "b"]:
            self.scan.put("s", key, "attachment", "x.bin", version="1")
        get = Mock(side_effect=[(b"data", ""), OSError(), (b"next", "")])
        with patch("cu_brief.retry_files.loader", return_value=(Mock(), get)):
            self.assertEqual(backfill(self.archive, ["lms"])["lms"]["failed"], 1)
            result = backfill(self.archive, ["lms"])["lms"]
        self.assertEqual((result["saved"], result["existing"]), (1, 1))
        self.assertEqual(get.call_count, 3)

    def test_refuses_symlink_directories_and_scrubs_signed_filenames(self):
        from cu_brief.common import Problem
        from cu_brief.library import save_original

        target = self.archive.folder / "outside"
        root = self.archive.folder / "files"
        target.mkdir()
        root.mkdir()
        (root / "lms").symlink_to(target, target_is_directory=True)
        with self.assertRaises(Problem):
            save_original(self.archive, "lms", "course", "k", 1, "x", b"a")
        (root / "lms").unlink()
        path = save_original(
            self.archive,
            "lms",
            "course",
            "k",
            1,
            "https://example.test/lesson.pdf?token=private",
            b"a",
        )
        self.assertEqual(path.suffix, ".pdf")
        self.assertNotIn("private", str(path))

    def test_exhausted_disk_defers_remaining_downloads(self):
        from cu_brief.retry_files import backfill

        for key in ["a", "b"]:
            self.scan.put("s", key, "attachment", "x", version="1")
        get = Mock(return_value=(b"a", ""))
        with (
            patch("cu_brief.retry_files.loader", return_value=(Mock(), get)),
            patch("cu_brief.library.shutil.disk_usage", return_value=Mock(free=0)),
        ):
            result = backfill(self.archive, ["lms"])["lms"]
        self.assertEqual(result["deferred"], 1)
        self.assertEqual(get.call_count, 1)

    def test_bounded_resume_visits_untried_files_before_retrying_failure(self):
        from cu_brief.retry_files import backfill

        for key in ["a", "b"]:
            self.scan.put("s", key, "attachment", "x", version="1")
        keys = []

        def read(row):
            keys.append(row["key"])
            if row["key"] == "a":
                raise OSError()
            return b"b", ""

        with patch("cu_brief.retry_files.loader", return_value=(Mock(), read)):
            backfill(self.archive, ["lms"], limit=1)
            backfill(self.archive, ["lms"], limit=1)
        self.assertEqual(keys, ["a", "b"])

    def test_network_read_allows_concurrent_writer_to_checkpoint(self):
        from cu_brief.retry_files import backfill

        self.scan.put("s", "a", "attachment", "x", version="1")
        self.scan.put("s", "b", "attachment", "y", version="1")
        other = Archive(self.archive.folder)
        self.addCleanup(other.db.close)
        other.db.execute("PRAGMA busy_timeout=100")
        states = []

        def read(row):
            other.db.execute("UPDATE records SET channel='updated' WHERE key='b'")
            states.append(
                other.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
            )
            return b"data", ""

        with patch("cu_brief.retry_files.loader", return_value=(Mock(), read)):
            self.assertEqual(backfill(self.archive, ["lms"])["lms"]["saved"], 2)
        self.assertEqual(states, [0, 0])

    def test_same_time_display_name_keeps_channels_separate(self):
        from cu_brief.library import save_original

        a, b = [
            save_original(
                self.archive,
                "time",
                ch,
                ch + "/file/1",
                "1",
                "notes.pdf",
                b"pdf",
                channel="General",
            )
            for ch in ["c1", "c2"]
        ]
        self.assertNotEqual(a.parent, b.parent)
        self.assertIn("General", a.parent.name)

    def test_telegram_client_lifecycle_stays_in_one_loop(self):
        import asyncio

        from cu_brief.retry_files import _telegram_reader

        loops = []

        class Client:
            def __init__(self, _):
                loops.append(asyncio.get_running_loop())

            async def connect(self):
                loops.append(asyncio.get_running_loop())

            async def is_user_authorized(self):
                return True

            async def iter_dialogs(self):
                for item in ():
                    yield item

            async def disconnect(self):
                loops.append(asyncio.get_running_loop())

        with (
            patch("cu_brief.retry_files.credentials", return_value={}),
            patch("cu_brief.sources.telegram.client", Client),
        ):
            close, _fetch = _telegram_reader()
            close()
        self.assertEqual(len(set(loops)), 1)

    def test_mail_auth_redirect_requests_reconnect_without_following_it(self):
        from unittest.mock import MagicMock

        from cu_brief.common import Problem
        from cu_brief.yandex_web import page

        api = Mock(base="https://mail.yandex.ru")
        response = MagicMock(
            is_redirect=True, headers={"Location": "https://passport.yandex.ru/auth"}
        )
        response.__enter__.return_value = response
        api.http.get.return_value = response
        with self.assertRaisesRegex(Problem, "connect mail"):
            page(api)
        self.assertEqual(api.http.get.call_count, 1)

    def test_streamed_original_larger_than_extraction_budget_remains_available(self):
        from contextlib import nullcontext

        from cu_brief.library import original_path

        response = Mock(headers={"Content-Length": "6"})
        response.iter_content.return_value = iter([b"abc", b"def"])
        with (
            patch("cu_brief.extract.max_bytes", return_value=3),
            patch("cu_brief.extract.extract") as decoder,
        ):
            attachment(
                self.scan,
                "s",
                "k",
                "v",
                "slides.pptx",
                "",
                lambda: nullcontext(response),
            )
            attachment(
                self.scan,
                "s",
                "k",
                "v",
                "slides.pptx",
                "",
                lambda: self.fail("downloaded twice"),
            )
        decoder.assert_not_called()
        path = original_path(self.archive, "lms", "s", "k", "v")
        self.assertEqual(path.read_bytes(), b"abcdef")
        coverage, body = self.archive.db.execute(
            "SELECT coverage,body FROM records"
        ).fetchone()
        self.assertEqual(coverage, "unparsed")
        self.assertIn("CU_FILE_MIB", body)

    def test_incomplete_stream_never_publishes_files(self):
        from contextlib import nullcontext

        from cu_brief.common import Problem
        from cu_brief.library import original_path, save_original

        response = Mock(headers={"Content-Length": "8"})
        response.iter_content.return_value = iter([b"abc"])
        with self.assertRaisesRegex(Problem, "incomplete"):
            save_original(
                self.archive, "time", "s", "k", "v", "slides", nullcontext(response)
            )
        self.assertIsNone(original_path(self.archive, "time", "s", "k", "v"))
        self.assertFalse(
            any(f.is_file() for f in (self.archive.folder / "files").rglob("*"))
        )

    def test_size_cap_and_reserve_apply_during_unknown_length_stream(self):
        from contextlib import nullcontext

        from cu_brief.library import DiskReserve, save_original

        response = Mock(headers={})
        response.iter_content.return_value = iter([b"a", b"b"])
        with (
            patch(
                "cu_brief.library.shutil.disk_usage",
                side_effect=[Mock(free=2**40), Mock(free=2**40), Mock(free=0)],
            ),
            self.assertRaises(DiskReserve),
        ):
            save_original(
                self.archive, "time", "s", "k", "v", "slides", nullcontext(response)
            )
        self.assertFalse(
            any(f.is_file() for f in (self.archive.folder / "files").rglob("*"))
        )
        response.iter_content.return_value = iter([b"x" * 2**20, b"b"])
        with (
            patch.dict(os.environ, CU_ORIGINAL_MIB="1"),
            self.assertRaisesRegex(Exception, "CU_ORIGINAL_MIB"),
        ):
            save_original(
                self.archive, "time", "s", "k", "v", "slides", nullcontext(response)
            )
        self.assertFalse(
            any(f.is_file() for f in (self.archive.folder / "files").rglob("*"))
        )

    def test_partial_http_response_cannot_be_published_as_the_whole_original(self):
        from contextlib import nullcontext

        from cu_brief.common import Problem
        from cu_brief.library import save_original

        response = Mock(
            status_code=206,
            headers={"Content-Length": "3", "Content-Range": "bytes 0-2/9"},
        )
        response.iter_content.return_value = iter([b"abc"])
        with self.assertRaisesRegex(Problem, "partial"):
            save_original(
                self.archive, "lms", "course", "k", 1, "x", nullcontext(response)
            )
        self.assertFalse(
            any(f.is_file() for f in (self.archive.folder / "files").rglob("*"))
        )
