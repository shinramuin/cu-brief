import tempfile
import unittest
from unittest.mock import patch

from cu_brief.archive import Archive
from cu_brief.common import Problem
from cu_brief.linked_files import LINK_KIND, PREFIX, download, links, sync_links

DOC = PREFIX + "docs/plan(1).pdf"


class LinkedFilesTest(unittest.TestCase):
    def test_discovery_uses_the_body_index_and_preserves_url_validation(self):
        with tempfile.TemporaryDirectory() as folder:
            a = Archive(folder)
            self.addCleanup(a.db.close)
            scan = a.start("time")
            scan.put("chat", "match", "reply", "File", "📎" + DOC.upper())
            scan.put("chat", "decoy", "message", DOC, "static centraluniversity ru")
            scan.put("chat", "elsewhere", "channel", "Chat", DOC)
            statements = []
            a.db.set_trace_callback(statements.append)
            self.assertEqual(sync_links(a, "time", limit=0)["pending"], 1)
            self.assertTrue(any(" MATCH " in query for query in statements))

    def test_strict_host_and_resource_matching(self):
        for url in (
            "http://static.centraluniversity.ru/r.pdf",
            "https://static.centraluniversity.ru.example/r.pdf",
            PREFIX + "file.pdf?token=test",
            PREFIX + "portal",
            PREFIX + "a/%2e%2e/b.pdf",
            "https://static.centraluniversity.ru@other.example/a.pdf",
            PREFIX + "file.php",
        ):
            self.assertEqual(links("x " + url), {})
            with self.assertRaises(Problem):
                download(url)
        self.assertEqual(links("Ссылка [PDF](" + DOC + ")."), {DOC: "plan(1).pdf"})

    def test_backfill_reconciles_source_relationships_and_resumes(self):
        with tempfile.TemporaryDirectory() as folder:
            a = Archive(folder)
            self.addCleanup(a.db.close)
            scan = a.start("time")
            url = PREFIX + "z.txt"
            for scope in ("a", "b"):
                scan.put(
                    scope, "post", "message", "Post", DOC + " " + url, channel=scope
                )
            scan.put(
                "a",
                "native",
                "attachment",
                "Native",
                PREFIX + "native.pdf",
                parent="post",
            )
            with patch(
                "cu_brief.linked_files.download",
                side_effect=[Problem("blocked"), b"notes", b"recovered"],
            ) as get:
                once = sync_links(a, "time", limit=1)
                self.assertEqual((once["failed"], once["pending"]), (2, 2))
                self.assertEqual(sync_links(a, "time", limit=1)["saved"], 2)
                self.assertEqual(sync_links(a, "time")["saved"], 2)
                self.assertEqual(sync_links(a, "time")["existing"], 4)
                self.assertEqual(get.call_count, 3)
            rid = a.db.execute(
                "SELECT id FROM records WHERE scope='a' AND key='post'"
            ).fetchone()[0]
            self.assertEqual(
                len([r for r in a.related(rid) if r["kind"] == LINK_KIND]), 2
            )
            scan.put("a", "post", "message", "Post", "Edited", channel="a")
            self.assertEqual(sync_links(a, "time")["existing"], 2)
            self.assertEqual([r["kind"] for r in a.related(rid)], ["attachment"])
