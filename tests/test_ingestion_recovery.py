import os
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch

from cu_brief import yandex_web
from cu_brief.archive import Archive
from cu_brief.cli import parse_saved
from cu_brief.common import Problem
from cu_brief.extract import attachment, extract
from cu_brief.library import original_path
from cu_brief.sources import handlog, lms, mail, time


class IngestionRecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = Archive(tmp.name)
        self.addCleanup(self.archive.db.close)
        reserve = patch.dict(os.environ, {"CU_LIBRARY_RESERVE_MIB": "0"})
        reserve.start()
        self.addCleanup(reserve.stop)

    def test_successful_refresh_clears_old_connection_error_and_retains_record_gaps(
        self,
    ):
        old = self.archive.start("mail", new_only=True)
        old.issue("folder/1/5", "Previous attachment gap")
        self.assertFalse(old.finish("ConnectionError"))
        self.assertEqual(self.archive.status()["mail"]["result"], "failed")
        new = self.archive.start("mail", new_only=True)
        self.assertTrue(new.finish())
        self.assertEqual(
            self.archive.status()["mail"]["issues"],
            [
                {"scope": "folder/1/5", "detail": "Previous attachment gap"},
            ],
        )

    def test_attachment_fetch_failure_is_visible_and_retryable(self):
        s = self.archive.start("lms", content="text")
        source = Mock(side_effect=[Problem("Source returned HTTP 503"), b"assignment"])
        attachment(s, "course", "file", 1, "guide.txt", "", source)
        self.assertFalse(s.finish())
        self.assertEqual(self.archive.search("", "lms")[0]["coverage"], "unavailable")
        s = self.archive.start("lms", content="text", new_only=True)
        attachment(s, "course", "file", 1, "guide.txt", "", source)
        self.assertTrue(s.finish())
        self.assertTrue(self.archive.search("assignment", "lms"))
        self.assertEqual(source.call_count, 2)

    def test_offline_parse_recovers_saved_failure_without_fetching(self):
        s = self.archive.start("time", content="ocr")
        with patch("cu_brief.extract.ocr", side_effect=Problem("OCR unavailable")):
            attachment(
                s, "group", "file", 1, "inline-1", "", lambda: b"PNG", mime="image/png"
            )
        self.assertTrue(original_path(self.archive, "time", "group", "file", 1))
        self.assertEqual(self.archive.search("", "time")[0]["coverage"], "unparsed")
        with (
            patch("cu_brief.jobs.credentials", side_effect=AssertionError("network")),
            patch("cu_brief.extract.ocr", return_value="Recovered worksheet") as ocr,
        ):
            self.assertTrue(parse_saved(self.archive, ["time"], "ocr", None))
            self.assertTrue(parse_saved(self.archive, ["time"], "ocr", None))
        ocr.assert_called_once_with(b"PNG")
        self.assertTrue(self.archive.search("Recovered", "time"))

    def test_offline_parse_replaces_stale_error_with_latest_diagnostic(self):
        scan = self.archive.start("time", content="ocr")
        with patch("cu_brief.extract.ocr", side_effect=Problem("OCR unavailable")):
            attachment(
                scan,
                "group",
                "file",
                1,
                "inline-1",
                "",
                lambda: b"PNG",
                mime="image/png",
            )
        for result, error, expected in (
            ("", None, "File contained no extractable text"),
            (
                None,
                Problem("OCR could not decode this file"),
                "OCR could not decode this file",
            ),
        ):
            with (
                self.subTest(diagnostic=expected),
                patch("cu_brief.extract.ocr", return_value=result, side_effect=error),
            ):
                self.assertFalse(parse_saved(self.archive, ["time"], "ocr", None))
            row = self.archive.db.execute(
                "SELECT body,coverage,state FROM records"
            ).fetchone()
            self.assertEqual(tuple(row), (expected, "unparsed", "parse:ocr:image/png"))
        self.assertTrue(original_path(self.archive, "time", "group", "file", 1))

    def test_offline_parse_extracts_an_original_that_was_saved_without_text(self):
        from cu_brief.library import save_original

        scan = self.archive.start("handlog")
        save_original(
            self.archive, "handlog", "guide", "part", 1, "guide.txt", b"Reading list"
        )
        scan.put(
            "guide", "part", "attachment", "guide.txt", coverage="original", version=1
        )
        self.assertTrue(parse_saved(self.archive, ["handlog"], "text", None))
        self.assertTrue(self.archive.search("Reading list", "handlog"))

    def test_offline_parse_revisits_legacy_empty_file_marked_as_text(self):
        from cu_brief.library import save_original

        scan = self.archive.start("handlog")
        for key in ("blank", "readable"):
            save_original(
                self.archive, "handlog", "guide", key, 1, "sample.png", b"PNG"
            )
            scan.put(
                "guide",
                key,
                "attachment",
                "sample.png",
                "Previously indexed text" if key == "readable" else "",
                coverage="text",
                version=1,
                state="parse:all",
            )
        scan.finish()
        before = self.archive.status()["handlog"]["success"]
        with patch("cu_brief.extract.ocr", return_value="Recovered diagram") as ocr:
            self.assertTrue(parse_saved(self.archive, ["handlog"], "ocr", None))
        ocr.assert_called_once_with(b"PNG")
        self.assertTrue(self.archive.search("Recovered", "handlog"))
        self.assertTrue(self.archive.search("Previously", "handlog"))
        self.assertEqual(self.archive.status()["handlog"]["success"], before)

    def test_handlog_reader_never_labels_empty_ocr_output_as_searchable_text(self):
        from cu_brief.handlog_files import native_text

        with patch("cu_brief.extract.ocr", return_value=""):
            body, status = native_text("sample.png", b"PNG", "all")
        self.assertEqual(status, "unparsed")
        self.assertEqual(body, "File contained no extractable text")

    def test_failed_decoding_does_not_index_pdf_or_video_diagnostics_as_text(self):
        from cu_brief.handlog_files import native_text

        page = Mock()
        page.extract_text.return_value = ""
        with (
            patch("cu_brief.extract.PdfReader", return_value=Mock(pages=[page])),
            patch("cu_brief.extract.shutil.which", return_value=None),
            patch("cu_brief.extract.transcribe", return_value="\n"),
        ):
            pdf_body, pdf_status = native_text("scan.pdf", b"%PDF-", "ocr")
            _, text_only_status = native_text("scan.pdf", b"%PDF-", "text")
            video_body, video_status = native_text("silent.mp4", b"video", "all")
        self.assertEqual((pdf_status, video_status), ("unparsed", "unparsed"))
        self.assertEqual(text_only_status, "deferred")
        self.assertEqual(pdf_body, "PDF contains no extractable text")
        self.assertEqual(video_body, "File contained no extractable text")

    def test_backfilled_original_can_be_parsed_offline_by_its_mime(self):
        from cu_brief.retry_files import backfill

        scan = self.archive.start("mail")
        scan.put(
            "folder",
            "inline",
            "attachment",
            "inline-1",
            coverage="unavailable",
            version=1,
        )
        with patch(
            "cu_brief.retry_files.loader",
            return_value=(Mock(), Mock(return_value=(b"PNG", "image/png"))),
        ):
            self.assertEqual(backfill(self.archive, ["mail"])["mail"]["saved"], 1)
        self.assertEqual(self.archive.search("", "mail")[0]["coverage"], "original")
        with patch("cu_brief.extract.ocr", return_value="Annotated schedule") as ocr:
            self.assertTrue(parse_saved(self.archive, ["mail"], "ocr", None))
        ocr.assert_called_once_with(b"PNG")
        self.assertTrue(self.archive.search("Annotated schedule", "mail"))

    def test_retry_keeps_mime_after_a_successful_download_and_failed_decode(self):
        from cu_brief.retry_files import retry

        scan = self.archive.start("mail")
        scan.put(
            "folder",
            "inline",
            "attachment",
            "inline",
            coverage="unavailable",
            version=1,
        )
        with (
            patch(
                "cu_brief.retry_files.loader",
                return_value=(Mock(), Mock(return_value=(b"PNG", "image/png"))),
            ),
            patch("cu_brief.extract.ocr", side_effect=Problem("OCR unavailable")),
        ):
            self.assertEqual(retry(self.archive, ["mail"])["mail"]["failed"], 1)
        self.assertEqual(self.archive.search("", "mail")[0]["coverage"], "original")
        with patch("cu_brief.extract.ocr", return_value="Recovered text"):
            self.assertTrue(parse_saved(self.archive, ["mail"], "ocr", None))
        self.assertTrue(self.archive.search("Recovered", "mail"))

    def test_retry_uses_saved_mime_and_stops_repeated_sign_in_failures(self):
        from cu_brief.library import save_original
        from cu_brief.retry_files import retry

        scan = self.archive.start("mail")
        for key in ("missing-1", "missing-2", "saved"):
            scan.put(
                "folder",
                key,
                "attachment",
                key,
                coverage="unparsed",
                version=1,
                state="parse:ocr:image/png",
            )
        save_original(self.archive, "mail", "folder", "saved", 1, "saved", b"PNG")
        with (
            patch(
                "cu_brief.retry_files.loader",
                side_effect=Problem("Yandex session expired"),
            ) as loader,
            patch("cu_brief.extract.ocr", return_value="Recovered text"),
        ):
            status = retry(self.archive, ["mail"])["mail"]
        loader.assert_called_once_with("mail")
        self.assertEqual(
            (status["improved"], status["failed"], status["deferred"]), (1, 1, 1)
        )
        self.assertTrue(self.archive.search("Recovered", "mail"))

    def test_file_retry_reports_empty_decoder_output(self):
        from cu_brief.retry_files import retry

        scan = self.archive.start("mail", content="ocr")
        with patch("cu_brief.extract.ocr", side_effect=Problem("OCR unavailable")):
            attachment(scan, "folder", "file", 1, "scan.png", "", lambda: b"PNG")
        with (
            patch("cu_brief.retry_files.loader", side_effect=AssertionError("network")),
            patch("cu_brief.extract.ocr", return_value=""),
        ):
            status = retry(self.archive, ["mail"])["mail"]
        self.assertEqual(status["failed"], 1)
        self.assertEqual(status["first_error"], "File contained no extractable text")
        self.assertEqual(status["improved"], 0)
        self.assertTrue(original_path(self.archive, "mail", "folder", "file", 1))

    def test_pdf_preserves_other_pages_when_one_page_decoder_fails(self):
        pages = [Mock(), Mock()]
        pages[0].extract_text.return_value = "Read the introduction"
        pages[1].extract_text.return_value = ""
        with (
            patch("cu_brief.extract.PdfReader", return_value=Mock(pages=pages)),
            patch("cu_brief.extract.shutil.which", return_value="/tool"),
            patch(
                "cu_brief.extract.execute",
                side_effect=Problem("pdftoppm could not decode this file"),
            ),
        ):
            text, coverage = extract("slides.pdf", b"%PDF-")
        self.assertIn("Read the introduction", text)
        self.assertIn("2", text)
        self.assertEqual(coverage, "partial")

    def test_lms_keeps_previous_task_detail_when_its_fetch_fails(self):
        first = self.archive.start("lms")
        first.put(
            "task/5",
            "task",
            "assignment",
            "Course task",
            "Full detail",
            due="2030-01-03",
            state="backlog",
        )
        first.finish()
        api = Mock(base="https://my.cu.ru")
        api.json.side_effect = [[{"id": 5}], [], Problem("Source returned HTTP 503")]
        scan = self.archive.start("lms")
        lms.collect_work(scan, api, {})
        self.assertFalse(scan.finish())
        row = self.archive.db.execute(
            "SELECT title,body,due,state FROM records"
        ).fetchone()
        self.assertEqual(
            tuple(row), ("Course task", "Full detail", "2030-01-03", "backlog")
        )

    def test_lms_new_only_completes_an_assignment_previously_saved_from_listing(self):
        item = {"id": 5, "exercise": {"name": "Task"}}
        api = Mock(base="https://my.cu.ru")
        api.json.side_effect = [[item], [], Problem("detail unavailable")]
        scan = self.archive.start("lms")
        lms.collect_work(scan, api, {})
        self.assertFalse(scan.finish())
        saved = self.archive.search("Task", "lms")[0]
        self.assertEqual(saved["coverage"], "partial")
        api.json.side_effect = [
            [item],
            [],
            {"id": 5, "description": "Complete directions"},
            [],
        ]
        scan = self.archive.start("lms", new_only=True)
        lms.collect_work(scan, api, {})
        self.assertTrue(scan.finish())
        recovered = self.archive.search("Complete directions", "lms")[0]
        self.assertEqual(recovered["id"], saved["id"])
        self.assertEqual(recovered["coverage"], "text")

    def test_lms_new_only_retries_failed_file_of_known_task(self):
        item = {"id": 5, "exercise": {"name": "Task"}}
        detail = {"id": 5, "exercise": {"name": "Task"}}
        s = self.archive.start("lms")
        s.put("task/5", "task", "assignment", "Task", "Original task body")
        attachment(
            s,
            "task/5",
            "file",
            1,
            "handout.txt",
            "",
            Mock(side_effect=Problem("network")),
            parent="task",
        )
        self.assertFalse(s.finish())
        new = self.archive.start("lms", new_only=True)
        api = Mock(base="https://my.cu.ru")
        api.json.side_effect = [[item], [], detail, []]
        with patch.object(lms, "store_files") as files:
            lms.collect_work(new, api, {})
        files.assert_called_once_with(
            new, api, "task/5", "task", detail, "https://my.cu.ru/learn/tasks", ""
        )
        self.assertTrue(self.archive.search("Original task body"))

    def test_calendar_retains_old_events_if_an_attachment_download_fails(self):
        from cu_brief.sources import yandex

        old = self.archive.start("yandex")
        old.put("feed/" + "a" * 20, "old", "event", "Saved event")
        old.finish()
        scan = self.archive.start("yandex")
        url = "https://calendar.yandex.ru/export/ics.xml"
        scope = "feed/" + yandex.hashlib.sha256(url.encode()).hexdigest()[:20]
        scan.put(scope, "prior", "event", "Previously saved")
        # Give the saved event an earlier scan marker.
        scan.db.execute("UPDATE records SET seen='previous' WHERE key='prior'")

        def failed_file(current, source_scope, *_):
            current.issue(source_scope + "/file/part", "Attachment read failed")

        with (
            patch.object(yandex, "validate_feed"),
            patch.object(yandex, "session", return_value=MagicMock()),
            patch.object(yandex, "checked", return_value=MagicMock()),
            patch.object(yandex, "parse", side_effect=failed_file),
        ):
            yandex.sync(scan, {"feeds": [url]})
        self.assertFalse(scan.finish())
        self.assertTrue(self.archive.search("Previously saved", "yandex"))

    def test_mail_keeps_previous_body_when_eml_fetch_fails(self):
        first = self.archive.start("mail")
        first.put("folder/1", "5", "email", "Subject", "Full body", version="700")
        first.finish()
        scan = self.archive.start("mail")
        api = Mock()
        api.request.side_effect = Problem("Source returned HTTP 503")
        with (
            patch.object(mail, "Api", return_value=api),
            patch.object(
                mail,
                "bootstrap",
                return_value=({"uid": "me"}, [{"api": {"message-source": "/eml"}}]),
            ),
            patch.object(mail, "model", return_value={"folder": [{"fid": "1"}]}),
            patch.object(
                mail,
                "messages",
                return_value=[{"mid": "5", "size": 701, "firstline": "Preview"}],
            ),
        ):
            mail.sync(scan, {})
        self.assertFalse(scan.finish())
        self.assertTrue(self.archive.search("Full body", "mail"))

    def test_lms_nonidentical_repeated_pages_cannot_report_complete(self):
        api = Mock()
        api.json.side_effect = [
            {"items": [{"id": 5}, {"id": 6}], "paging": {"totalCount": 4}},
            {"items": [{"id": 6}, {"id": 5}], "paging": {"totalCount": 4}},
        ]
        with self.assertRaisesRegex(Problem, "repeated"):
            list(lms.listing(api, "/tasks/student", limit=2))

    def test_handbook_directory_read_retries_transient_timeout(self):
        from requests import Timeout

        from cu_brief.sources import handlog_reader

        result = MagicMock()
        response = result.__enter__.return_value
        response.status_code = 200
        response.ok = True
        response.json.return_value = {"articles": []}
        client = MagicMock()
        client.__enter__.return_value.post.side_effect = [Timeout("temporary"), result]
        with patch.object(handlog_reader, "session", return_value=client):
            self.assertEqual(handlog_reader.search_page(1), {"articles": []})
        self.assertEqual(client.__enter__.return_value.post.call_count, 2)

    def test_unavailable_handbook_entry_keeps_saved_content(self):
        first = self.archive.start("handlog")
        first.put(
            handlog.SCOPE, handlog.SEED, "handbook article", "Handbook", "Complete text"
        )
        first.finish()
        entry = handlog.Entry(handlog.SEED, "Handbook", "", "General", True)
        scan = self.archive.start("handlog")
        with (
            patch.object(handlog, "fetch", return_value=b"fake"),
            patch.object(handlog, "catalog", return_value=[entry]),
        ):
            handlog.sync(scan, {})
        self.assertFalse(scan.finish())
        self.assertTrue(self.archive.search("Complete text", "handlog"))

    def test_time_preserves_saved_file_when_its_metadata_is_unavailable(self):
        old = self.archive.start("time")
        attachment(
            old,
            "class",
            "post/file/f",
            3,
            "brief.txt",
            "",
            lambda: b"Saved evidence",
            parent="post",
        )
        old.finish()
        scan = self.archive.start("time")
        api = Mock()
        api.json.side_effect = Problem("Source returned HTTP 503")
        time._store_post(
            scan,
            api,
            {"id": "me"},
            lambda sender: sender,
            "class",
            "Class",
            "https://time.cu.ru/cu",
            "post",
            {"file_ids": ["f"]},
        )
        self.assertFalse(scan.finish())
        self.assertTrue(self.archive.search("Saved evidence", "time"))
        self.assertTrue(original_path(self.archive, "time", "class", "post/file/f", 3))

    def test_mail_rejects_overlapping_pages(self):
        with (
            patch.object(
                mail,
                "model",
                side_effect=[
                    {
                        "message": [{"mid": "1"}, {"mid": "2"}],
                        "details": {"has-more": True},
                    },
                    {
                        "message": [{"mid": "2"}, {"mid": "3"}],
                        "details": {"has-more": False},
                    },
                ],
            ),
            self.assertRaisesRegex(Problem, "repeated"),
        ):
            list(mail.messages(Mock(), {}, "1"))

    def test_time_history_rejects_an_inconsistent_page(self):
        api = Mock()
        api.json.return_value = {"order": [], "posts": {"p": {"id": "p"}}}
        with self.assertRaisesRegex(Problem, "Unexpected Time post list"):
            list(time.history(api, "class", None))

    def test_redirect_to_yandex_auth_bootstrap_is_actionable(self):
        api = MagicMock(base=yandex_web.BASE["yandex"])
        response = api.http.get.return_value.__enter__.return_value
        response.is_redirect = True
        response.headers = {"Location": "https://id.yandex.ru/auth"}
        with self.assertRaisesRegex(Problem, "Yandex session expired.*connect yandex"):
            yandex_web.page(api)
        api.http.get.assert_called_once()
