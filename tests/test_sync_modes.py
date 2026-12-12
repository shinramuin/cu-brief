import io
import tempfile
import unittest
import zipfile
from unittest.mock import Mock, patch

from cu_brief.archive import Archive
from cu_brief.extract import attachment, extract
from cu_brief.library import original_path


class SyncModesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = Archive(tmp.name)
        self.addCleanup(self.archive.db.close)

    def test_text_saves_original_and_full_upgrades_without_downloading_again(self):
        load = Mock(return_value=b"recording")
        with patch(
            "cu_brief.extract.transcribe", return_value="lecture words"
        ) as speech:
            for profile in ("text", "ocr", "all", "text"):
                scan = self.archive.start("lms")
                scan.content = profile
                attachment(scan, "course", "video", "1", "lecture.mp4", "", load)
                scan.complete("course")
                if profile == "ocr":
                    speech.assert_not_called()
                    self.assertEqual(
                        original_path(
                            self.archive, "lms", "course", "video", "1"
                        ).read_bytes(),
                        b"recording",
                    )
            self.assertEqual(speech.call_count, 1)
            load.assert_called_once()
            self.assertEqual(len(self.archive.search("lecture words")), 1)

    def test_nested_media_respects_selected_decoders(self):
        blob = io.BytesIO()
        with zipfile.ZipFile(blob, "w") as archive:
            for name in ("notes.txt", "scan.png", "lecture.mp3"):
                archive.writestr(name, b"readable")
        with (
            patch("cu_brief.extract.ocr", return_value="picture") as ocr,
            patch("cu_brief.extract.transcribe", return_value="speech") as speech,
        ):
            text, coverage = extract("bundle.zip", blob.getvalue(), profile="text")
            self.assertIn("readable", text)
            self.assertEqual(coverage, "deferred")
            ocr.assert_not_called()
            speech.assert_not_called()
            text, coverage = extract("bundle.zip", blob.getvalue(), profile="ocr")
            self.assertIn("picture", text)
            self.assertEqual(coverage, "deferred")
            speech.assert_not_called()

    def test_new_only_retains_history_skips_known_files_and_uses_own_cursor(self):
        a = self.archive
        first = a.start("time")
        first.put("room", "old", "message", "Original")
        first.put(
            "room", "file", "attachment", "old.mp3", coverage="deferred", version="1"
        )
        first.complete("room", "50")
        a.db.execute("UPDATE scans SET last_full='2020-01-01'")
        scan = a.start("time")
        scan.new_only = True
        self.assertEqual(scan.checkpoint("room"), "50")
        scan.put("room", "old", "message", "edited")
        source = Mock(return_value=b"file")
        attachment(scan, "room", "file", "2", "new.mp3", "", source)
        source.assert_not_called()
        scan.put("room", "new", "message", "New")
        scan.complete("room", "75")
        self.assertEqual(scan.checkpoint("room"), "75")
        self.assertEqual(a.db.execute("SELECT cursor FROM scans").fetchone()[0], "50")
        self.assertEqual(
            [r[0] for r in a.db.execute("SELECT title FROM records ORDER BY id")],
            ["Original", "old.mp3", "New"],
        )

    def test_native_text_in_unknown_extension_and_svg_remains_searchable(self):
        for name, data, mime, expected in [
            ("notes.custom", "Зачёт 10 декабря".encode(), "", "Зачёт"),
            (
                "figure.svg",
                b'<svg xmlns="http://www.w3.org/2000/svg"><text>Revenue</text></svg>',
                "image/svg+xml",
                "Revenue",
            ),
        ]:
            with patch("cu_brief.extract.ocr", side_effect=AssertionError):
                body, status = extract(name, data, mime, profile="text")
                self.assertEqual(status, "text")
                self.assertIn(expected, body)

    def test_new_only_time_reads_missing_child_but_keeps_existing_post_and_file(self):
        from cu_brief.sources.time import _store_post

        a = self.archive
        first = a.start("time")
        first.put("room", "post", "message", "Old body")
        first.put("room", "post/file/old", "attachment", "old.txt")
        scan = a.start("time")
        scan.new_only = True
        api = Mock()
        author = Mock(side_effect=AssertionError("Already indexed author"))
        with patch("cu_brief.sources.time.attachment") as attach:
            _store_post(
                scan,
                api,
                {"id": "me"},
                author,
                "room",
                "course",
                "https://time.cu.ru/cu",
                "post",
                {
                    "message": "Edited",
                    "file_ids": ["new", "old"],
                    "metadata": {"files": [{"id": "new", "name": "new.txt"}]},
                },
            )
            self.assertEqual(
                [call.args[2] for call in attach.call_args_list], ["post/file/new"]
            )
            api.json.assert_not_called()
        self.assertEqual(
            a.db.execute("SELECT title FROM records WHERE key='post'").fetchone()[0],
            "Old body",
        )

    def test_calendar_skips_unchanged_daily_feed_then_discovers_new_uid(self):
        from cu_brief.sources import yandex

        def feed(ids):
            return (
                "BEGIN:VCALENDAR\nVERSION:2.0\n"
                + "".join(
                    f"BEGIN:VEVENT\nUID:{i}\nDTSTART:20291210T120000Z\nSUMMARY:Event {i}\nEND:VEVENT\n"
                    for i in ids
                )
                + "END:VCALENDAR"
            )

        scan = self.archive.start("yandex")
        scan.new_only = True
        yandex.parse(scan, "cal", feed(["a"]), "Calendar")
        with patch.object(
            yandex.Calendar,
            "from_ical",
            side_effect=AssertionError("unchanged feed decoded"),
        ):
            yandex.parse(scan, "cal", feed(["a"]), "Calendar")
        yandex.parse(scan, "cal", feed(["b"]), "Calendar")
        self.assertEqual(
            [
                r[0]
                for r in scan.db.execute(
                    "SELECT title FROM records WHERE kind='calendar entry' ORDER BY id"
                )
            ],
            ["Event a", "Event b"],
        )

    def test_failed_upgrade_keeps_the_native_text_of_same_file_version(self):
        scan = self.archive.start("lms")
        scan.put(
            "c",
            "file",
            "attachment",
            "slides.pdf",
            "Important native text",
            version="v1",
            coverage="deferred",
            state="parse:text",
        )
        scan.content = "all"
        with patch(
            "cu_brief.extract.extract", side_effect=ValueError("decoder failed")
        ):
            attachment(scan, "c", "file", "v1", "slides.pdf", "", lambda: b"original")
        row = scan.db.execute(
            "SELECT body, coverage, state FROM records WHERE key='file'"
        ).fetchone()
        self.assertEqual(
            tuple(row), ("Important native text", "deferred", "parse:text")
        )

    def test_append_only_links_skip_old_and_full_pass_uses_saved_media(self):
        from cu_brief.linked_files import PREFIX, sync_links

        a = self.archive
        scan = a.start("time")
        a.db.execute("INSERT INTO channels VALUES ('room',1)")
        scan.put("room", "1", "message", "Clip", PREFIX + "class.mp3")
        with (
            patch("cu_brief.linked_files.download", return_value=b"saved") as fetch,
            patch(
                "cu_brief.extract.transcribe", return_value="spoken words"
            ) as transcribe,
        ):
            sync_links(a, "time", content="text", new_only=True)
            transcribe.assert_not_called()
            sync_links(a, "time", content="all", new_only=True)
            transcribe.assert_not_called()
            sync_links(a, "time", content="all")
            fetch.assert_called_once()
            transcribe.assert_called_once()
            self.assertEqual(len(a.search("spoken words")), 1)

    def test_on_demand_deferred_files_upgrade_offline_and_do_not_change_source_history(
        self,
    ):
        from cu_brief.cli import parse_saved

        scan = self.archive.start("mail")
        scan.content = "text"
        attachment(
            scan,
            "folder",
            "part",
            "digest",
            "inline-3",
            "",
            lambda: b"recording",
            mime="audio/ogg",
        )
        scan.complete("folder")
        scan.finish()
        previous = tuple(self.archive.db.execute("SELECT * FROM runs").fetchone())
        with (
            patch("cu_brief.jobs.credentials", side_effect=AssertionError("network")),
            patch(
                "cu_brief.extract.transcribe", return_value="oral instructions"
            ) as talk,
        ):
            self.assertTrue(parse_saved(self.archive, None, "ocr", None))
            talk.assert_not_called()
            self.assertTrue(parse_saved(self.archive, None, "all", None))
            self.assertTrue(parse_saved(self.archive, None, "all", None))
            talk.assert_called_once()
        self.assertEqual(len(self.archive.search("oral instructions")), 1)
        self.assertEqual(
            tuple(self.archive.db.execute("SELECT * FROM runs").fetchone()), previous
        )

    def test_existing_lms_assignment_skips_detail_and_discovers_new_comment(self):
        from cu_brief.sources import lms
        from tests.test_sources import Router

        task = {"id": 5, "exercise": {"name": "Vectors"}, "state": "reworking"}
        routes = {
            "/tasks/student": [task],
            "/deadlines": [{"id": 5, "deadline": "2030-01-03"}],
            "/tasks/5": task,
            "/tasks/5/comments": [{"id": 7, "text": "First"}],
        }
        api = Router("https://my.cu.ru", {lms.ROOT + k: v for k, v in routes.items()})
        scan = self.archive.start("lms")
        lms.collect_work(scan, api, {})
        routes["/tasks/5/comments"].append({"id": 8, "text": "New note"})
        routes["/deadlines"][0]["deadline"] = "2030-02-01"
        api.requests.clear()
        scan = self.archive.start("lms")
        scan.new_only = True
        lms.collect_work(scan, api, {})
        self.assertNotIn(lms.ROOT + "/tasks/5", [path for path, _ in api.requests])
        self.assertEqual(self.archive.search("New note")[0]["kind"], "comment")
        self.assertEqual(
            scan.db.execute(
                "SELECT due FROM records WHERE kind='assignment'"
            ).fetchone()[0],
            "2030-01-03",
        )

    def test_saturated_time_delta_stops_after_creation_boundary(self):
        from cu_brief.sources.time import history

        api = Mock()
        api.json.side_effect = [
            {"posts": {"edited": {"create_at": 1}}, "has_next": True},
            {"order": ["new"], "posts": {"new": {"create_at": 100000}}},
            {"order": ["old"], "posts": {"old": {"create_at": 1000}}},
        ]
        pages = list(history(api, "room", "80000", new_only=True))
        self.assertEqual(
            [list(posts) for posts, _ in pages], [["edited"], ["new"], ["old"]]
        )
        self.assertTrue(all(not full for _, full in pages))

    def test_handlog_catalog_fetches_only_unseen_article_bodies(self):
        from cu_brief.sources import handlog

        a = self.archive
        seed = handlog.SEED
        old = seed[:-1] + "1"
        new = seed[:-1] + "2"
        s = a.start("handlog")
        s.put(handlog.SCOPE, old, "handbook article", "Keep original")
        s = a.start("handlog")
        s.new_only = True
        body = b"<main><h1>Title</h1><article>Text</article></main>"
        entries = [
            handlog.Entry(path, "title", "", "section", False) for path in (old, new)
        ]
        with (
            patch.object(handlog, "catalog", return_value=entries),
            patch.object(handlog, "fetch", return_value=body) as fetch,
        ):
            handlog.sync(s, {})
            self.assertEqual(
                [call.args[0] for call in fetch.call_args_list], [seed, new]
            )
        self.assertEqual(
            a.db.execute(
                "SELECT count(*) FROM records WHERE kind='handbook article'"
            ).fetchone()[0],
            2,
        )

    def test_scanned_pdf_defers_ocr_in_text_mode(self):
        from pypdf import PdfWriter

        out = io.BytesIO()
        pdf = PdfWriter()
        pdf.add_blank_page(width=100, height=100)
        pdf.write(out)
        with patch(
            "cu_brief.extract.execute",
            side_effect=AssertionError("image decoder launched"),
        ):
            body, status = extract("scan.pdf", out.getvalue(), profile="text")
        self.assertIn("1", body)
        self.assertEqual(status, "deferred")

    def test_append_keeps_prior_coverage_issues_until_reconciliation(self):
        first = self.archive.start("lms")
        first.issue("course", "Missing course details")
        first.finish()
        update = self.archive.start("lms", new_only=True, content="text")
        self.assertTrue(update.finish())
        self.assertEqual(self.archive.status()["lms"]["issues"][0]["scope"], "course")
        self.assertEqual(self.archive.status()["lms"]["result"], "ok")
        update = self.archive.start("lms", new_only=True, content="text")
        update.issue("course", "Missing course details")
        self.assertFalse(update.finish())
        self.assertEqual(self.archive.status()["lms"]["result"], "partial")
