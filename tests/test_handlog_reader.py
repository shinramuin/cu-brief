import json
import unittest
from unittest.mock import MagicMock, patch

from cu_brief.common import Problem
from cu_brief.handlog_files import download, resources
from cu_brief.sources import handlog

SITE = "https://note.cuhandlog.ru"
ROOT = handlog.SEED
SPACE, ID = ROOT.split("/")[2::2]
CHILD = ID[:-1] + "a"
OLD_FILE = handlog.BASE + "/attachments/" + CHILD
NEW_FILE = SITE + "/attachments/" + CHILD


def record(ident, title, crumbs):
    return {
        "id": ident,
        "space_id": SPACE,
        "title": title,
        "breadcrumbs": [
            {"sourceId": key, "spaceId": SPACE, "title": label} for key, label in crumbs
        ],
    }


def page(rows, current=1, total=2):
    return {
        "articles": {
            "data": rows,
            "paginate": {"current_page": current, "last_page": 2, "total": total},
        }
    }


class ReaderMigration(unittest.TestCase):
    def test_paged_directory_preserves_archived_keys_and_parent(self):
        from cu_brief.sources import handlog_reader as reader

        root = record(ID, "Корень", [(ID, "Корень")])
        child = record(CHILD, "Семинары", [(ID, "Корень"), (CHILD, "Семинары")])
        with patch.object(
            reader, "search_page", side_effect=[page([root]), page([child], 2)]
        ):
            entries = reader.directory()
        self.assertEqual([e.path for e in entries], [ROOT, ROOT[:-1] + "a"])
        self.assertEqual((entries[1].parent, entries[1].section), (ROOT, "Корень"))
        with (
            patch.object(
                reader, "search_page", side_effect=[page([root]), page([root], 2)]
            ),
            self.assertRaises(Problem),
        ):
            reader.directory()

    def test_structured_article_preserves_text_table_links_and_media(self):
        from cu_brief.sources import handlog_reader as reader

        raw = {
            "type": "doc",
            "content": [
                {
                    "type": "paragraph",
                    "content": [
                        {"type": "text", "text": "См. "},
                        {
                            "type": "text",
                            "text": "курс",
                            "marks": [
                                {
                                    "type": "link",
                                    "attrs": {"link": {"url": SITE + ROOT}},
                                }
                            ],
                        },
                    ],
                },
                {
                    "type": "table_row",
                    "content": [
                        {
                            "type": "table_cell",
                            "content": [{"type": "text", "text": "Курс"}],
                        },
                        {
                            "type": "table_cell",
                            "content": [{"type": "text", "text": "Срок"}],
                        },
                    ],
                },
                {
                    "type": "media",
                    "attrs": {"src": NEW_FILE, "_meta": {"title": "exam.pdf"}},
                },
            ],
        }
        payload = {
            "id": ID,
            "spaceId": SPACE,
            "title": {"text": "Правила"},
            "editorContentObject": {"content": json.dumps(raw)},
        }
        with patch.object(reader, "article_data", return_value=payload):
            title, text, coverage = reader.read(ROOT)
        self.assertEqual((title, coverage), ("Правила", "text"))
        self.assertIn("См. курс", text)
        self.assertIn("Курс | Срок", text)
        self.assertIn(ROOT, text)
        self.assertEqual(resources(text), {OLD_FILE: "exam.pdf"})
        with (
            patch.object(reader, "article_data", return_value={**payload, "id": CHILD}),
            self.assertRaises(Problem),
        ):
            reader.read(ROOT)

    def test_reader_migration_keeps_attachment_identity_and_uses_current_host(self):
        self.assertEqual(
            resources("📎 exam.pdf (" + NEW_FILE + ")"), {OLD_FILE: "exam.pdf"}
        )
        with patch("cu_brief.file_io.session") as factory:
            get = factory.return_value.__enter__.return_value.get
            response = MagicMock(
                status_code=200, ok=True, headers={"Content-Type": "application/pdf"}
            )
            response.iter_content.return_value = [b"%PDF-1"]
            get.return_value.__enter__.return_value = response
            self.assertEqual(download(OLD_FILE), b"%PDF-1")
            self.assertEqual(get.call_args.args[0], NEW_FILE)

    def test_title_only_articles_are_valid_empty_docs_not_parser_failures(self):
        from cu_brief.sources import handlog_reader as reader

        def read(document):
            payload = {
                "id": ID,
                "spaceId": SPACE,
                "title": {"text": "Chapter"},
                "editorContentObject": {"content": json.dumps(document)},
            }
            with patch.object(reader, "article_data", return_value=payload):
                return reader.read(ROOT)

        self.assertEqual(read({"type": "doc"}), ("Chapter", "", "empty"))
        self.assertEqual(read({"type": "doc", "content": []}), ("Chapter", "", "empty"))
        for malformed in (
            None,
            [],
            {},
            {"type": "doc", "content": None},
            {"type": "doc", "otherContent": "Not empty"},
            {"type": "unknown", "content": []},
        ):
            with self.subTest(malformed=malformed), self.assertRaises(Problem):
                read(malformed)

    def test_new_only_rechecks_failed_empty_pages_and_preserves_known_articles(self):
        import tempfile

        from cu_brief.archive import Archive

        with tempfile.TemporaryDirectory() as path:
            a = Archive(path)
            try:
                child = ROOT[:-1] + "a"
                old = a.start("handlog")
                old.put(
                    "handbook", ROOT, "handbook article", "Folder", coverage="empty"
                )
                old.put("handbook", child, "handbook article", "Child", "Text")
                old.issue(ROOT, "Unrecognized Handlog article format")
                old.issue("unrelated", "Unrelated issue")
                old.finish()
                entries = [
                    handlog.Entry(ROOT, "Folder", "", "Handbook", False),
                    handlog.Entry(child, "Child", ROOT, "Folder", False),
                ]
                with (
                    patch.object(handlog, "fetch", return_value=None),
                    patch(
                        "cu_brief.sources.handlog_reader.directory",
                        return_value=entries,
                    ),
                    patch(
                        "cu_brief.sources.handlog_reader.read",
                        return_value=("Folder", "", "empty"),
                    ) as read,
                ):
                    for _ in range(2):
                        scan = a.start("handlog", new_only=True)
                        handlog.sync(scan, {})
                        self.assertTrue(scan.finish())
                read.assert_called_once()
                self.assertEqual(read.call_args.args[0], ROOT)
                self.assertEqual(a.read(1)["coverage"], "directory")
                self.assertIn("Child", a.read(1)["text"])
                self.assertEqual(a.read(2)["text"], "Text")
                self.assertEqual(
                    a.status()["handlog"]["issues"],
                    [{"scope": "unrelated", "detail": "Unrelated issue"}],
                )
            finally:
                a.db.close()
