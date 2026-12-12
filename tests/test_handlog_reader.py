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
