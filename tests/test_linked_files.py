import tempfile
import unittest
from unittest.mock import Mock, patch

from cu_brief.archive import Archive
from cu_brief.common import Problem
from cu_brief.linked_files import LINK_KIND, PREFIX, download, links, sync_links

DOC = PREFIX + "docs/plan(1).pdf"


class LinkedFilesTest(unittest.TestCase):
    def test_link_checks_do_not_walk_the_whole_conversation_history(self):
        with tempfile.TemporaryDirectory() as folder:
            a = Archive(folder)
            try:
                a.db.execute("INSERT INTO channels VALUES ('chat',1)")
                scan = a.start("time")
                with a.db:
                    a.db.execute("BEGIN")
                    for i in range(2500):
                        scan.put("chat", str(i), "message", "Ordinary post", "Hello")
                    scan.put("chat", "doc", "reply", "Notes", DOC)
                self.assertEqual(sync_links(a, "time", limit=0)["pending"], 1)
                for new_only in (True, False):
                    with self.subTest(new_only=new_only):
                        chunks = []
                        a.db.set_progress_handler(
                            lambda steps=chunks: steps.append(1) or 0, 500
                        )
                        try:
                            result = sync_links(a, "time", limit=0, new_only=new_only)
                        finally:
                            a.db.set_progress_handler(None, 0)
                        self.assertEqual(result["pending"], 1)
                        self.assertLess(len(chunks), 6)
            finally:
                a.db.close()

    def test_discovery_uses_the_body_index_and_preserves_url_validation(self):
        with tempfile.TemporaryDirectory() as folder, Archive(folder) as a:
            self.addCleanup(a.db.close)
            scan = a.start("time")
            a.db.execute("INSERT INTO channels VALUES ('chat',1)")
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

    def test_time_files_respect_current_memberships(self):
        from cu_brief.retry_files import backfill, retry

        with tempfile.TemporaryDirectory() as folder:
            a = Archive(folder)
            try:
                a.db.executemany(
                    "INSERT INTO channels VALUES (?,?)", [("mine", 1), ("excluded", 0)]
                )
                scan = a.start("time")
                for scope in ("mine", "excluded"):
                    scan.put(
                        scope, "post", "message", "Shared file", PREFIX + scope + ".txt"
                    )
                    scan.put(
                        scope,
                        "post/file/native",
                        "attachment",
                        "Native.txt",
                        version="1",
                        coverage="unparsed",
                    )
                scan.put(
                    "excluded",
                    "old",
                    "linked attachment",
                    "Saved earlier",
                    coverage="text",
                )
                with patch(
                    "cu_brief.linked_files.download", return_value=b"file"
                ) as linked:
                    self.assertEqual(sync_links(a, "time")["saved"], 1)
                    linked.assert_called_once_with(PREFIX + "mine.txt")
                with patch("cu_brief.retry_files.loader") as loader:
                    loader.return_value = (
                        Mock(),
                        lambda row: (b"native file", "text/plain"),
                    )
                    self.assertEqual(backfill(a, ["time"])["time"]["saved"], 1)
                    self.assertEqual(retry(a, ["time"])["time"]["checked"], 1)
                    loader.assert_called_once_with("time")
                self.assertIsNotNone(
                    a.db.execute(
                        "SELECT id FROM records WHERE scope='excluded' AND key='old'"
                    ).fetchone()
                )
            finally:
                a.db.close()

    def test_backfill_reconciles_source_relationships_and_resumes(self):
        with tempfile.TemporaryDirectory() as folder, Archive(folder) as a:
            self.addCleanup(a.db.close)
            scan = a.start("time")
            a.db.executemany("INSERT INTO channels VALUES (?,1)", [("a",), ("b",)])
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
