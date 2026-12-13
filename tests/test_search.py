"""Public search contract for local tools and the desktop."""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from cu_brief.archive import Archive


class ArchiveSearchTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = Archive(tmp.name)
        self.addCleanup(self.archive.db.close)

    def test_hash_number_is_a_scoped_lookup_and_bare_digits_are_text(self):
        scan = self.archive.start("lms")
        scan.put("c", "a", "lesson", "Notes", "Lesson body", channel="Algebra")
        rid = self.archive.db.execute("SELECT id FROM records").fetchone()[0]
        scan.put("c", "b", "attachment", "Sheet", f"Assignment {rid}")
        search = self.archive.search
        self.assertEqual([r["key"] for r in search(str(rid))], ["b"])
        ref = f"  #000{rid} "
        self.assertEqual([r["key"] for r in search(ref, phrase=True)], ["a"])
        self.assertEqual(search(ref)[0]["excerpt"], "Lesson body")
        self.assertEqual(search(ref, source="time"), [])
        self.assertEqual(search(ref, channel="English"), [])
        self.assertEqual(search(ref, files_only=True), [])
        self.assertEqual(search(ref, offset=1), [])
        self.assertEqual(search(ref, record_ids=[rid + 1]), [])
        self.assertEqual([r["id"] for r in search(ref, record_ids=[rid])], [rid])
        self.assertEqual(search("#0"), [])
        self.assertEqual(search("#9223372036854775808"), [])
        self.assertEqual(search("#" + "9" * 8000), [])

    def test_desktop_reference_round_trips_in_cli_and_agent_without_hidden_time_rows(
        self,
    ):
        from cu_brief import agent, cli

        scan = self.archive.start("time")
        scan.put("here", "a", "message", "Welcome", "Reading group")
        scan.put("gone", "b", "message", "Old", "Earlier group")
        self.archive.db.execute("INSERT INTO channels VALUES ('gone',0)")
        ids = dict(self.archive.db.execute("SELECT key,id FROM records"))
        ref = f"#{ids['a']}"
        out = io.StringIO()
        with (
            patch.dict(os.environ, CU_BRIEF_HOME=str(self.archive.folder)),
            patch.object(sys, "argv", ["cu-brief", "search", ref]),
            contextlib.redirect_stdout(out),
        ):
            self.assertEqual(cli.main(), 0)
            actual = agent.search_archive(ref)
            self.assertEqual(actual, json.loads(out.getvalue()))
            self.assertEqual([r["id"] for r in actual], [ids["a"]])
            self.assertEqual(agent.search_archive(f"#{ids['b']}"), [])
        self.assertEqual(self.archive.search(ref, time_scope="gone"), [])
        self.assertEqual(
            [r["id"] for r in self.archive.search(ref, time_scope="here")], [ids["a"]]
        )

    def test_find_match_in_long_document_and_keep_excerpt_bounded(self):
        s = self.archive.start("lms")
        s.put(
            "class",
            "a",
            "attachment",
            "Notes.pdf",
            "page " * 300 + "Сроки пересдачи 18 января " + "page " * 300,
        )
        result = self.archive.search("срок пересда", source="lms")
        self.assertEqual(len(result), 1)
        self.assertIn("Сроки пересдачи", result[0]["excerpt"])
        self.assertLessEqual(len(result[0]["excerpt"]), 600)
        self.assertEqual(self.archive.search("?()[]'"), [])

    def test_large_document_excerpt_contains_the_match_after_long_pdf_separators(self):
        body = (
            "Введение 📊 " * 2600 + "·" * 900 + "\n"
            "Порядок сдачи №3. " + "Справка " * 300
        )
        scan = self.archive.start("lms")
        scan.put("c", "a", "attachment", "Week 13.pdf", body)
        for text, phrase in [
            ("поря", False),
            ("поря сдач", False),
            ("Порядок сдачи 3", True),
        ]:
            (row,) = self.archive.search(text, phrase=phrase, added_first=True)
            self.assertIn("Порядок сдачи №3", row["excerpt"])
            self.assertNotIn("········", row["excerpt"])
            self.assertLessEqual(len(row["excerpt"]), 600)
            self.assertIn(row["excerpt"].strip(" …"), body)
        (title,) = self.archive.search("week")
        self.assertTrue(title["excerpt"].startswith("Введение"))
        self.assertLessEqual(len(title["excerpt"]), 600)

    def test_phrase_is_ordered_whole_tokens_but_prefixes_remain_the_default(self):
        scan = self.archive.start("lms")
        for i, body in enumerate(("Кейс №3", "кейс 30", "Кейс новый 3", "3, кейс")):
            scan.put("c", str(i), "attachment", "Case.pdf", body)
        scan.put("c", "across", "lesson", "Кейс", "3")
        time = self.archive.start("time")
        time.put("former", "hidden", "message", "Hidden", "Кейс 3")
        self.archive.db.execute("INSERT INTO channels VALUES ('former',0)")
        self.assertEqual(len(self.archive.search("кейс 3")), 5)
        self.assertEqual(
            [r["key"] for r in self.archive.search("кейс 3", phrase=True)], ["0"]
        )
        self.assertEqual(self.archive.search('кейс" OR 3*', phrase=True), [])
        self.assertEqual(self.archive.search("*-", phrase=True), [])
        self.assertEqual(self.archive.search("кей", phrase=True), [])

    def test_whole_numbers_match_separate_digits_and_preserve_other_prefixes(self):
        from cu_brief import agent, cli
        from cu_brief.common import Problem

        scan = self.archive.start("mail")
        for i, body in enumerate(
            ("Кейс №3", "3 новый кейс", "Кейс 30", "Кейс 3B", "105S1")
        ):
            scan.put("in", str(i), "email", "Letter", body)
        search = self.archive.search
        query = "кей 3"
        self.assertEqual(len(search(query)), 4)
        self.assertEqual([r["key"] for r in search("105S", whole_numbers=True)], ["4"])
        self.assertEqual(len(search("3", whole_numbers=True)), 2)
        self.assertEqual(len(search("кейс 3", whole_numbers=True, phrase=True)), 1)
        with self.assertRaises(Problem):
            search(query, whole_numbers=1)
        output = io.StringIO()
        with (
            patch.dict(os.environ, CU_BRIEF_HOME=str(self.archive.folder)),
            patch.object(sys, "argv", ["cu-brief", "search", query, "--whole-numbers"]),
            contextlib.redirect_stdout(output),
        ):
            self.assertEqual(cli.main(), 0)
            rows = agent.search_archive(query, whole_numbers=True)
        self.assertEqual(json.loads(output.getvalue()), rows)
        self.assertEqual({r["key"] for r in rows}, {"0", "1"})

    def test_phrase_cli_and_read_only_agent_keep_the_same_scope(self):
        from cu_brief import agent, cli

        scan = self.archive.start("mail")
        scan.put("in", "a", "email", "New", "Week 13")
        scan.put("in", "b", "email", "Other", "Week 132")
        output = io.StringIO()
        with (
            patch.dict(os.environ, CU_BRIEF_HOME=str(self.archive.folder)),
            patch.object(
                sys,
                "argv",
                ["cu-brief", "search", "week 13", "--source", "mail", "--phrase"],
            ),
            contextlib.redirect_stdout(output),
        ):
            self.assertEqual(cli.main(), 0)
            rows = agent.search_archive("week 13", source="mail", phrase=True)
        self.assertEqual(json.loads(output.getvalue()), rows)
        self.assertEqual([r["key"] for r in rows], ["a"])

    def test_fulltext_pagination_excludes_left_channels_before_limiting(self):
        s = self.archive.start("time")
        self.archive.db.execute("INSERT INTO channels VALUES ('left',0)")
        for i in range(10):
            s.put(
                "left" if i < 4 else "joined",
                str(i),
                "message",
                "same",
                "abc квиз",
                channel="course",
            )
        t = self.archive.start("lms")
        t.put("course", "one", "task", "same", "abc квиз", channel="course")

        def search(offset):
            return [
                r["key"]
                for r in self.archive.search('abc "квиз"', "time", "course", offset, 3)
            ]

        self.assertEqual(search(0), ["4", "5", "6"])
        self.assertEqual(search(3), ["7", "8", "9"])
        self.assertEqual(search(6), [])

    def test_small_source_ranks_only_visible_matches_and_keeps_stable_pages(self):
        db = self.archive.db
        unrelated = self.archive.start("lms")
        for i in range(2000):
            unrelated.put("course", str(i), "lesson", "Week 13", "algebra")
        db.execute("INSERT INTO channels VALUES ('left',0)")
        chat = self.archive.start("time")
        chat.put("left", "hidden", "message", "Week 13", "algebra")
        for i in range(20):
            body = "algebra probability" if i % 2 else "algebra"
            chat.put("room", str(i), "message", "Week 13", body)

        chunks = []
        db.set_progress_handler(lambda: chunks.append(1) or 0, 500)
        try:
            page = self.archive.search("alge", source="time", limit=15)
        finally:
            db.set_progress_handler(None, 0)
        page += self.archive.search("alge", source="time", offset=15, limit=15)
        self.assertEqual(
            [int(row["key"]) for row in page],
            [*range(0, 20, 2), *range(1, 20, 2)],
        )
        self.assertTrue(all("algebra" in row["excerpt"] for row in page))
        # A rank-ordered scan of all 2,000 unrelated hits takes over 100 chunks.
        self.assertLess(len(chunks), 70)

    def test_recent_page_work_is_bounded_even_with_long_history(self):
        s = self.archive.start("time")
        self.archive.db.execute("INSERT INTO channels VALUES ('left',0)")
        start = datetime(2026, 1, 1, tzinfo=UTC)
        for i in range(1500):
            s.put(
                "joined",
                str(i),
                "message",
                "msg",
                published=(start + timedelta(minutes=i)).isoformat(),
            )
        s.put("left", "hidden", "message", "msg", published="2026-02-01")
        for source in ("", "time"):
            with self.subTest(source=source):
                chunks = []
                self.archive.db.set_progress_handler(
                    lambda ticks=chunks: ticks.append(1) or 0, 500
                )
                rows = self.archive.search(source=source, limit=3)
                self.archive.db.set_progress_handler(None, 0)
                self.assertEqual([r["key"] for r in rows], ["1499", "1498", "1497"])
                self.assertLess(len(chunks), 10)
