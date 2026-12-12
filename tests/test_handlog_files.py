import io
import tempfile
import unittest
import zipfile
from unittest.mock import patch

from cu_brief.archive import Archive
from cu_brief.common import Problem
from cu_brief.handlog_files import (
    backfill,
    download,
    native_text,
    preserve_current,
    resources,
)
from cu_brief.library import original_path
from cu_brief.sources.handlog import SCOPE

URL = "https://cuhandlog.ru/attachments/12345678-1234-1234-1234-123456789abc"
PDF = "https://static.centraluniversity.ru/documents/rules.pdf"


class HandbookFilesTest(unittest.TestCase):
    def test_strict_discovery(self):
        body = f"📎 ../Картинка.png ({URL})\nПравила ({PDF})\n{URL}/extra\n{URL}?token=x\nhttps://cuhandlog.ru/at/123\nhttps://outside.test/a.pdf"
        self.assertEqual(resources(body), {URL: "Картинка.png", PDF: "rules.pdf"})
        for bad in [URL + "?token=x", URL + "/extra", "https://outside.test/a.pdf"]:
            with self.assertRaises(Problem):
                download(bad)

    def test_extracts_native_word_text(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr(
                "word/document.xml",
                "<document><p><t>Текст документа</t></p></document>",
            )
        text, coverage = native_text("sample.docx", data.getvalue())
        self.assertIn("Текст документа", text)
        self.assertEqual(coverage, "text")

    def test_normal_sync_reconciles_removed_references(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            Archive(folder) as archive,
            patch("cu_brief.handlog_files.download", return_value=b"content") as get,
        ):
            self.addCleanup(archive.db.close)
            for article_text in (URL, URL, "link removed"):
                scan = archive.start("handlog")
                scan.put(SCOPE, "article", "handbook article", "Раздел", article_text)
                preserve_current(scan)
                scan.complete(SCOPE)
            get.assert_called_once_with(URL)
            self.assertEqual(
                archive.db.execute(
                    "SELECT COUNT(*) FROM records WHERE kind='attachment'"
                ).fetchone()[0],
                0,
            )

    def test_backfill_retries_archived_reference_missing_from_article_text(self):
        with tempfile.TemporaryDirectory() as folder:
            archive = Archive(folder)
            self.addCleanup(archive.db.close)
            scan = archive.start("handlog")
            scan.put(SCOPE, "article", "handbook article", "Раздел", URL)
            with patch(
                "cu_brief.handlog_files.download", side_effect=Problem("Redirect")
            ):
                self.assertEqual(backfill(archive)["failed"], 1)
            before = archive.db.execute(
                "SELECT id,key,version FROM records WHERE kind='attachment'"
            ).fetchone()
            scan.put(SCOPE, "article", "handbook article", "Раздел", "Imported again")
            with patch(
                "cu_brief.handlog_files.download", return_value=b"content"
            ) as get:
                self.assertEqual(backfill(archive)["saved"], 1)
                self.assertEqual(backfill(archive)["existing"], 1)
            get.assert_called_once_with(URL)
            after = archive.db.execute(
                "SELECT id,key,version FROM records WHERE kind='attachment'"
            ).fetchone()
            self.assertEqual(before, after)
            self.assertEqual(
                original_path(
                    archive, "handlog", SCOPE, after["key"], after["version"]
                ).read_bytes(),
                b"content",
            )

    def test_resumes_and_preserves_each_article_relationship(self):
        with tempfile.TemporaryDirectory() as folder, Archive(folder) as a:
            self.addCleanup(a.db.close)
            scan = a.start("handlog")
            for key, body in [("first", URL + "\n" + PDF), ("second", URL)]:
                scan.put(SCOPE, key, "handbook article", key, body, channel="Кампус")
            with patch(
                "cu_brief.handlog_files.download",
                side_effect=[Problem("Access denied"), b"document"],
            ) as get:
                first = backfill(a, limit=1)
                self.assertEqual(first["failed"], 2)
                self.assertEqual(first["pending"], 1)
                second = backfill(a, limit=1)
                self.assertEqual(second["saved"], 1)
                self.assertEqual(get.call_count, 2)
            payload = b"\x89PNG\r\n\x1a\nimage"
            with patch("cu_brief.handlog_files.download", return_value=payload) as get:
                self.assertEqual(backfill(a)["saved"], 2)
                get.assert_called_once_with(URL)
                self.assertEqual(backfill(a)["existing"], 3)
                self.assertEqual(get.call_count, 1)
            rows = list(
                a.db.execute(
                    "select * from records where url=? and kind='attachment'", (URL,)
                )
            )
            self.assertEqual({r["parent"] for r in rows}, {"first", "second"})
            for row in rows:
                self.assertEqual(row["coverage"], "original")
                self.assertTrue(row["title"].endswith(".png"))
                self.assertEqual(
                    original_path(
                        a, "handlog", SCOPE, row["key"], row["version"]
                    ).read_bytes(),
                    payload,
                )
