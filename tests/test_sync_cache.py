"""Routine imports should not repeat expensive local work on unchanged originals."""

import tempfile
import unittest
from unittest.mock import patch

from cu_brief.archive import Archive, Scan
from cu_brief.common import Problem
from cu_brief.extract import attachment
from cu_brief.handlog_files import preserve_current
from cu_brief.jobs import parse_saved
from cu_brief.sources.handlog import SCOPE

IMAGE_URL = "https://cuhandlog.ru/attachments/12345678-0000-0000-0000-123456789abc"


class SyncCacheTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = Archive(tmp.name)
        self.addCleanup(self.archive.db.close)

    def test_equal_history_rows_are_checked_without_rewriting_large_bodies(self):
        db = self.archive.db
        text = "Задание на неделю. " * 2048
        for source, kind in (("lms", "lesson"), ("yandex", "calendar entry")):
            with self.subTest(source=source):
                initial = self.archive.start(source)
                initial.put("s", "keep", kind, "Keep", text, channel="Course")
                initial.put("s", "gone", kind, "Retire", "Old")
                initial.finish()
                record = self.archive.search("Keep", source)[0]["id"]
                scan = self.archive.start(source)
                progress = []
                scan.on_record = lambda progress=progress: progress.append(1)
                before = db.total_changes
                scan.put("s", "keep", kind, "Keep", text, channel="Course")
                self.assertEqual(db.total_changes, before)
                self.assertEqual(progress, [1])
                scan.complete("s")
                self.assertTrue(scan.finish())
                self.assertEqual(self.archive.search("неделю", source)[0]["id"], record)
                self.assertFalse(self.archive.search("Retire", source))
                following = self.archive.start(source)
                following.complete("s")
                self.assertFalse(self.archive.search("Keep", source))

    def test_metadata_only_changes_and_targeted_assignment_tags_still_write(self):
        db = self.archive.db
        initial = self.archive.start("lms")
        initial.put("task/5", "task", "assignment", "Lab", "Instructions")
        initial.finish()
        scan = self.archive.start("lms")
        fields = {
            "due": "2032-01-03",
            "coverage": "partial",
            "url": "https://example.org/lab",
        }
        scan.put("task/5", "task", "assignment", "Lab", "Instructions", **fields)
        scan.complete("task/5")
        scan.finish()
        row = db.execute("SELECT id,due,coverage,url,seen FROM records").fetchone()
        self.assertEqual(
            (row["due"], row["coverage"], row["url"], row["seen"]),
            (*fields.values(), scan.tag),
        )
        # A targeted refresh marks this exact row before transferring files.
        targeted = Scan(self.archive, "lms")
        targeted.put("task/5", "task", "assignment", "Lab", "Instructions", **fields)
        after = db.execute("SELECT id,seen FROM records").fetchone()
        self.assertEqual(tuple(after), (row["id"], targeted.tag))

    def test_a_cache_hit_survives_reconciliation_without_a_write_or_an_index_update(
        self,
    ):
        first = self.archive.start("lms")
        for scope in ("course", "other"):
            for name in ("notes", "withdrawn"):
                first.put(
                    scope, name, "attachment", name, "Защита проекта", version="a"
                )
        first.finish()
        db = self.archive.db
        scan = self.archive.start("lms")
        changes = db.total_changes
        progress = []
        scan.on_record = lambda: progress.append(1)
        self.assertTrue(scan.cached("course", "notes", "a"))
        self.assertTrue(scan.cached("course", "notes", "a"))
        self.assertFalse(scan.cached("course", "withdrawn", "b"))
        self.assertEqual(progress, [1, 1])
        self.assertEqual(db.total_changes, changes)
        scan.complete("course")
        self.assertEqual(len(self.archive.search("Защита")), 3)
        scan.complete("other")
        self.assertEqual(len(self.archive.search("Защита")), 1)
        self.assertEqual(
            db.execute("SELECT seen FROM records").fetchone()[0], first.tag
        )
        scan.finish()
        # A later clean scan must not inherit retention from the previous one.
        following = self.archive.start("lms")
        following.complete("course")
        self.assertFalse(self.archive.search("Защита"))

    def test_unfinished_cache_check_keeps_last_data_without_publishing_a_new_cursor(
        self,
    ):
        previous = self.archive.start("time")
        previous.put("room", "f", "attachment", "Report", "Previous", version="ok")
        previous.complete("room", "123")
        previous.finish()
        scan = self.archive.start("time")
        self.assertTrue(scan.cached("room", "f", "ok"))
        scan.finish("Network unavailable")
        self.assertEqual(scan.checkpoint("room"), "123")
        record = self.archive.db.execute("SELECT seen,body FROM records").fetchone()
        self.assertEqual(tuple(record), (previous.tag, "Previous"))

    def test_a_large_list_of_cached_files_does_not_exceed_the_sqlite_parameter_limit(
        self,
    ):
        first = self.archive.start("lms")
        with self.archive.db:
            self.archive.db.execute("BEGIN")
            for n in range(1200):
                first.put("course", n, "attachment", "File", "Text", version="v")
        first.finish()
        scan = self.archive.start("lms")
        for n in range(1100):
            self.assertTrue(scan.cached("course", str(n), "v"))
        scan.complete("course")
        self.assertEqual(
            self.archive.db.execute(
                "SELECT count(*) FROM records WHERE seen=?", (first.tag,)
            ).fetchone()[0],
            1100,
        )

    def test_repeated_full_width_record_ids_survive_clean_reconciliation(self):
        first = self.archive.start("time")
        first.put("room", "a", "message", "Welcome")
        self.archive.db.execute(
            "INSERT INTO retired_record_id VALUES(1,?)", (2**53 + 2,)
        )
        first.put("room", "b", "message", "Retained")
        first.put("room", "c", "message", "Removed")
        first.finish()
        scan = self.archive.start("time")
        # A root can be observed first in a thread, then in a later page.
        keep = 2**53 + 3
        scan.retain("room", keep, 1)
        scan.retain("room", keep)
        scan.complete("room")
        scan.complete("room")
        self.assertEqual(
            [
                r[0]
                for r in self.archive.db.execute("SELECT id FROM records ORDER BY id")
            ],
            [1, keep],
        )

    def sync_image(self, profile, version="1"):
        scan = self.archive.start("lms", content=profile)
        attachment(
            scan,
            "course",
            "img",
            version,
            "Logo.PNG",
            "",
            lambda: b"PNG" + version.encode(),
        )
        scan.complete("course")
        scan.finish()
        return self.archive.db.execute(
            "SELECT id,coverage,body FROM records WHERE key='img'"
        ).fetchone()

    def test_blank_image_is_reused_but_manual_offline_retry_can_improve_it(self):
        with patch("cu_brief.extract.ocr", side_effect=["", "Recovered"]) as ocr:
            first = self.sync_image("ocr")
            previous = self.archive.db.execute("SELECT seen FROM records").fetchone()[0]
            second = self.sync_image("all")
            self.assertEqual(
                self.archive.db.execute("SELECT seen FROM records").fetchone()[0],
                previous,
            )
            self.assertEqual(second, first)
            self.assertEqual(ocr.call_count, 1)
            self.assertTrue(parse_saved(self.archive, ["lms"], "ocr", None))
        self.assertEqual(self.archive.read(first["id"])["text"], "Recovered")

    def test_changed_version_and_decoder_errors_remain_retryable(self):
        with patch(
            "cu_brief.extract.ocr",
            side_effect=["", Problem("Tesseract missing"), "New text"],
        ):
            first = self.sync_image("all")
            second = self.sync_image("all", "2")
            self.assertIn("missing", second["body"])
            final = self.sync_image("all", "2")
        self.assertEqual(first["id"], final["id"])
        self.assertEqual((final["coverage"], final["body"]), ("text", "New text"))

    def test_partial_pdf_does_not_repeat_ocr_when_speech_is_added(self):
        with patch(
            "cu_brief.extract.extract_original", return_value=("Good page", "partial")
        ) as read:
            for profile in ("ocr", "all", "all"):
                scan = self.archive.start("lms", content=profile)
                attachment(scan, "course", "pdf", "3", "Slides.pdf", "", lambda: b"pdf")
                scan.complete("course")
                scan.finish()
        self.assertEqual(read.call_count, 1)
        self.assertEqual(self.archive.search("Good page")[0]["coverage"], "partial")

    def test_handbook_reuses_empty_ocr_and_new_only_avoids_original_path_lookups(self):
        with (
            patch("cu_brief.handlog_files.download", return_value=b"PNG"),
            patch("cu_brief.extract.ocr", return_value="") as ocr,
        ):
            for profile in ("ocr", "all"):
                scan = self.archive.start("handlog", content=profile)
                scan.put(
                    SCOPE,
                    "one",
                    "handbook article",
                    "Files",
                    f"📎 logo.png ({IMAGE_URL})",
                )
                result = preserve_current(scan)
                scan.complete(SCOPE)
                scan.finish()
                if profile == "ocr":
                    previous = scan.tag
            row = self.archive.db.execute(
                "SELECT seen FROM records WHERE kind='attachment'"
            ).fetchone()
            self.assertEqual(row[0], previous)
            self.assertEqual(ocr.call_count, 1)
            self.assertEqual(result["existing"], 1)
        scan = self.archive.start("handlog", new_only=True, content="all")
        queries = []
        self.archive.db.set_trace_callback(queries.append)
        self.assertEqual(preserve_current(scan)["existing"], 1)
        self.archive.db.set_trace_callback(None)
        self.assertFalse(any("file_originals" in sql for sql in queries))
        self.assertEqual(self.archive.status()["handlog"]["records"], 2)

    def test_new_reference_to_known_handbook_file_can_reuse_its_original(self):
        with patch(
            "cu_brief.handlog_files.download", return_value=b"Article text"
        ) as get:
            for key in ("first", "second"):
                scan = self.archive.start("handlog", new_only=True, content="text")
                scan.put(
                    SCOPE, key, "handbook article", key, f"📎 file.txt ({IMAGE_URL})"
                )
                preserve_current(scan)
                scan.finish()
        self.assertEqual(get.call_count, 1)
        self.assertEqual(
            {row["parent"] for row in self.archive.search("Article text")},
            {"first", "second"},
        )

    def test_explicit_partial_pdf_repair_retains_previous_text_if_no_improvement(self):
        with patch(
            "cu_brief.extract.extract_original", return_value=("Good page", "partial")
        ):
            scan = self.archive.start("lms", content="all")
            attachment(scan, "course", "pdf", "9", "Lesson.pdf", "", lambda: b"test")
            scan.finish()
        with patch(
            "cu_brief.extract.extract_original",
            side_effect=[Problem("bad decoder"), ("Good page and new page", "text")],
        ):
            self.assertFalse(parse_saved(self.archive, ["lms"], "ocr", None))
            self.assertTrue(self.archive.search("Good page"))
            self.assertTrue(parse_saved(self.archive, ["lms"], "ocr", None))
            self.assertTrue(self.archive.search("new page"))
