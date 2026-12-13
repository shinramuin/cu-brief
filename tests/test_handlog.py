import tempfile
import unittest
from unittest.mock import patch

from cu_brief.archive import Archive
from cu_brief.common import SOURCES, Problem


class HandlogTest(unittest.TestCase):
    def test_section_landing_page_indexes_child_links_and_labels_coverage(self):
        from cu_brief.sources.handlog import SEED, read_article

        child = SEED[:-1] + "a"
        article = f'<main><h1>Кампус</h1><article></article><section class="children"><h2>Разделы</h2><a href="{child}">Библиотека</a></section></main>'
        result = read_article(SEED, article.encode())
        self.assertIn("Библиотека", result[1])
        self.assertIn("https://cuhandlog.ru" + child, result[1])
        self.assertEqual(result[2], "directory")

    def test_imports_article_body_and_hierarchy_and_preserves_last_good_copy(self):
        self.assertIn("handlog", SOURCES)
        from cu_brief.sources import handlog

        root = handlog.SEED
        child = root[:-1] + "a"
        missing = root[:-1] + "b"
        tree = f"""<nav><ul class="tree"><li><details><summary><a href="{root}">Каталог</a></summary>
        <ul><li><a href="{child}">Пересдачи</a></li><li><a href="{missing}">Учет
        <span class="availability-badge">Недоступна</span></a></li></ul></details></li></ul></nav>"""
        pages = {
            root: tree + "<main><h1>Каталог</h1><article>Введение</article></main>",
            child: '<main><h1>Пересдачи</h1><article><table><tr><th>Курс</th><th>Срок</th></tr><tr><td>Python</td><td>Пятница</td></tr></table><a href="/files/rules.pdf">Правила</a></article></main>',
        }

        def fetch(path, client=None):
            if path not in pages:
                raise Problem("Page absent")
            return pages[path].encode()

        with (
            tempfile.TemporaryDirectory() as folder,
            Archive(folder) as a,
            patch.object(handlog, "fetch", side_effect=fetch),
        ):
            self.addCleanup(a.db.close)

            def sync():
                scan = a.start("handlog")
                handlog.sync(scan, {}, True)
                return scan.finish()

            sync()
            results = a.search("Пятница", source="handlog")
            self.assertEqual(len(results), 1)
            r = a.read(results[0]["id"])
            self.assertIn("Python", r["text"])
            self.assertIn("https://cuhandlog.ru/files/rules.pdf", r["text"])
            self.assertNotIn("Недоступна", r["text"])
            self.assertEqual(r["parent"], root)
            self.assertEqual(r["url"], "https://cuhandlog.ru" + child)
            self.assertEqual(
                a.db.execute(
                    "select coverage from records where key=?", (missing,)
                ).fetchone()[0],
                "unavailable",
            )
            del pages[child]
            self.assertFalse(sync())
            self.assertEqual(a.read(r["id"])["text"], r["text"])
