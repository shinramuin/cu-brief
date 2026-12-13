"""The desktop, terminal and agent search saved files by name and format."""

import contextlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

from cu_brief.archive import Archive
from cu_brief.catalog import browse
from cu_brief.common import Problem
from cu_brief.time_chats import browse_time


class FileSearchTest(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, CU_BRIEF_HOME=tmp))
        self.a = Archive(tmp)
        self.addCleanup(self.a.db.close)
        self.db = self.a.db
        s = self.a.start("lms")
        s.put("course/9", "course/9", "course", "Матан", "")
        s.put("course/9", "lesson/5", "lesson", "Неделя 13.PDF", "")
        s.put(
            "course/9",
            "lesson/5/file",
            "attachment",
            "Неделя_13.PDF",
            "Check the syllabus",
        )
        s.put("course/9", "lesson/6/file", "attachment", "Неделя_130.pdf", "")
        s.put(
            "course/9", "lesson/7/file", "linked attachment", "Ответы.pdf", "Неделя 13"
        )
        s.put(
            "course/9", "lesson/8/file", "attachment", "Неделя_13.pdf.zip", "Slides.pdf"
        )
        s.put("course/9", "lesson/9/file", "attachment", "Tasks.ipynb", "case 3")
        s.finish()
        s = self.a.start("time")
        s.put("room", "here", "channel", "Class", "type: P")
        s.put("room", "root", "message", "Неделя 13.pdf", "")
        s.put("room", "root/file", "attachment", "Неделя 13.PdF", "", parent="root")
        s.put(
            "room",
            "root/other",
            "attachment",
            "No extension",
            "Неделя 13",
            parent="root",
        )
        s.put("left", "old", "attachment", "Неделя 13.pdf", "Hidden")
        s.finish()
        self.db.execute("INSERT INTO channels VALUES('left',0)")
        self.ids = dict(self.db.execute("SELECT key,id FROM records"))

    def test_exact_suffix_name_search_and_all_original_filters_work_together(self):
        search = self.a.search

        def keys(*args, **kw):
            return {r["key"] for r in search(*args, **kw)}

        self.assertEqual(
            keys(file_type="pdf"),
            {"lesson/5/file", "lesson/6/file", "lesson/7/file", "root/file"},
        )
        self.assertEqual(keys(file_type="archives"), {"lesson/8/file"})
        self.assertEqual(keys(file_type="code"), {"lesson/9/file"})
        self.assertEqual(
            keys("нед 13", file_type="pdf", source="lms", whole_numbers=True),
            {"lesson/5/file", "lesson/7/file"},
        )
        self.assertEqual(
            keys("нед 13", file_type="pdf", name_only=True, whole_numbers=True),
            {"lesson/5/file", "root/file"},
        )
        self.assertEqual(
            keys("Неделя 13", name_only=True, phrase=True),
            {"lesson/5/file", "lesson/8/file", "root/file"},
        )
        self.assertEqual(keys("extension", name_only=True), {"root/other"})
        self.assertFalse(keys("syllabus", name_only=True))
        self.assertFalse(keys("#" + str(self.ids["root"]), name_only=True))
        self.assertFalse(keys("#" + str(self.ids["old"]), file_type="pdf"))
        self.assertEqual(
            keys("#" + str(self.ids["lesson/5/file"]), file_type="pdf"),
            {"lesson/5/file"},
        )
        self.assertFalse(keys("#" + str(self.ids["lesson/8/file"]), file_type="pdf"))

    def test_types_are_disjoint_and_legacy_links_keep_their_kind(self):
        s = self.a.start("handlog")
        examples = {
            "slides": "demo.PPTX",
            "tables": "data.Csv",
            "documents": "doc.odt",
            "media": "audio.ogg",
            "images": "Обложка.jpeg",
            "calendars": "пара.ICS",
        }
        for k, title in examples.items():
            s.put("book", k, "archived attachment", title, "Research")
        s.put("book", "other", "attachment", "not.pdf1", "")
        s.finish()
        for k, title in examples.items():
            rows = self.a.search(source="handlog", file_type=k)
            self.assertEqual(
                [(r["title"], r["kind"]) for r in rows],
                [(title, "archived attachment")],
            )
        self.assertFalse(self.a.search(source="handlog", file_type="pdf"))

    def test_course_and_room_filters_keep_counts_and_pages_accurate(self):
        def files(**kwargs):
            return browse(self.a, 9, file_type="pdf", **kwargs)

        page = files(limit=1)
        self.assertEqual(
            (page["view"], page["total"], page["next_offset"]), ("files", 3, 1)
        )
        self.assertNotEqual(
            files(limit=1, offset=1)["items"][0]["id"], page["items"][0]["id"]
        )
        self.assertEqual(
            files(query="Неделя 13", name_only=True, phrase=True)["items"][0]["id"],
            self.ids["lesson/5/file"],
        )
        self.assertEqual(files(query="#" + str(self.ids["lesson/8/file"]))["total"], 0)
        self.assertEqual(
            browse_time(self.a, chat_record=self.ids["root"], file_type="pdf")["items"][
                0
            ]["key"],
            "root/file",
        )
        self.assertEqual(
            browse_time(
                self.a, chat_record=self.ids["root"], name_only=True, query="extension"
            )["items"][0]["key"],
            "root/other",
        )
        self.assertFalse(
            browse_time(self.a, chat_record=self.ids["root"], file_type="code")["items"]
        )

    def test_invalid_or_conflicting_filters_do_not_broaden_a_search(self):
        for kwargs in [
            {"file_type": "*.pdf"},
            {"file_type": []},
            {"name_only": 1},
            {"files_only": "0"},
        ]:
            with self.assertRaises(Problem):
                self.a.search(**kwargs)
        with self.assertRaises(Problem):
            browse_time(self.a, file_type="pdf")
        with self.assertRaises(Problem):
            browse_time(self.a, name_only=True)
        with self.assertRaises(Problem):
            browse(self.a, view="assignments", file_type="pdf")
        with self.assertRaises(Problem):
            browse(self.a, view="materials", name_only=True)
        with self.assertRaises(Problem):
            browse(self.a, file_type="unsupported")

    def test_cli_and_mcp_agree_on_name_and_group_in_each_scope(self):
        from cu_brief import agent, cli

        def run(*args):
            out = io.StringIO()
            with (
                patch.object(sys, "argv", ["cu-brief", *args]),
                contextlib.redirect_stdout(out),
            ):
                self.assertEqual(cli.main(), 0)
                return json.loads(out.getvalue())

        cmd = ["--name-only", "--file-type", "pdf", "--phrase"]
        kw = {"name_only": True, "file_type": "pdf", "phrase": True}
        term = "Неделя 13"
        self.assertEqual(run("search", term, *cmd), agent.search_archive(term, **kw))
        self.assertEqual(
            run("search", "--files-only"), agent.search_archive(files_only=True)
        )
        self.assertEqual(
            run("browse-lms", "--query", term, *cmd), agent.browse_lms(query=term, **kw)
        )
        room = self.ids["root"]
        self.assertEqual(
            run("browse-time", "--chat-record", str(room), "--query", term, *cmd),
            agent.browse_time(chat_record=room, query=term, **kw),
        )
        self.assertEqual(
            run("search", term, "--added-first", *cmd),
            agent.search_archive(term, added_first=True, **kw),
        )
        self.assertEqual(
            run("browse-lms", "--query", term, "--added-first", *cmd),
            agent.browse_lms(query=term, added_first=True, **kw),
        )
        self.assertEqual(
            run(
                "browse-time",
                "--chat-record",
                str(room),
                "--query",
                term,
                "--added-first",
            ),
            agent.browse_time(chat_record=room, query=term, added_first=True),
        )

    def test_recently_added_sort_keeps_visibility_names_and_paging(self):
        opts = {"added_first": True, "file_type": "pdf", "name_only": True}
        first = self.a.search("нед", limit=1, **opts)
        rest = self.a.search("нед", offset=1, **opts)
        self.assertEqual(
            [row["key"] for row in first + rest],
            ["root/file", "lesson/6/file", "lesson/5/file"],
        )
        self.assertEqual(self.a.search("#" + str(self.ids["old"]), **opts), [])
        self.assertEqual(
            [row["key"] for row in self.a.search("нед", time_scope="room", **opts)],
            ["root/file"],
        )
        for value in (1, "false", None):
            with self.assertRaises(Problem):
                self.a.search("нед", added_first=value)
            with self.assertRaises(Problem):
                browse_time(self.a, query="нед", added_first=value)
            with self.assertRaises(Problem):
                browse(self.a, query="нед", added_first=value)
        with self.assertRaises(Problem):
            browse_time(self.a, query="нед", added_first=True)

    def test_an_uncommon_format_does_not_scan_unrelated_history(self):
        self.db.execute("""WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<4000)
              INSERT INTO records SELECT i+1000,'time','room',cast(i as text),'attachment','data.png',
                '', '', '', '', '', '', '', '', 'text','','' FROM n""")
        work = []
        self.db.set_progress_handler(lambda: work.append(1) or 0, 1000)
        try:
            page = self.a.search(file_type="pdf")
        finally:
            self.db.set_progress_handler(None, 0)
        self.assertEqual(len(page), 4)
        self.assertLess(len(work), 12)

    def test_file_name_index_tracks_renames_retirement_and_deletion(self):
        def find(term):
            return [r["key"] for r in self.a.search(term, name_only=True)]

        key = "lesson/9/file"
        self.assertEqual(find("tas"), [key])
        self.db.execute(
            "UPDATE records SET title='Quiz.ipynb',kind='archived attachment' WHERE key=?",
            (key,),
        )
        self.assertEqual(find("tas"), [])
        self.assertEqual(find("qui"), [key])
        self.db.execute("UPDATE records SET kind='material' WHERE key=?", (key,))
        self.assertEqual(find("qui"), [])
        self.db.execute("UPDATE records SET kind='attachment' WHERE key=?", (key,))
        self.assertEqual(find("qui"), [key])
        self.db.execute("DELETE FROM records WHERE key=?", (key,))
        self.assertEqual(find("qui"), [])
        self.db.execute(
            "INSERT INTO file_names(file_names,rank) VALUES('integrity-check',1)"
        )

    def test_legacy_read_uses_the_main_index_until_a_writer_upgrades_once(self):
        from cu_brief.file_filters import has_name_index

        records = [
            tuple(r) for r in self.db.execute("SELECT * FROM records ORDER BY id")
        ]
        before = self.a.search("нед", name_only=True, file_type="pdf")
        for obj in self.db.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger' AND sql LIKE '%file_names%'"
        ).fetchall():
            self.db.execute(f'DROP TRIGGER "{obj[0]}"')
        self.db.execute("DROP TABLE file_names")
        self.db.execute("DROP VIEW file_titles")
        legacy = Archive(readonly=True)
        self.addCleanup(legacy.db.close)
        self.assertFalse(has_name_index(legacy.db))
        writer = Archive()
        self.addCleanup(writer.db.close)
        self.assertTrue(has_name_index(writer.db))
        self.assertFalse(has_name_index(legacy.db))

        def ids(rows):
            return sorted(row["id"] for row in rows)

        for a in (legacy, writer):
            self.assertEqual(
                ids(a.search("нед", name_only=True, file_type="pdf")), ids(before)
            )
        self.assertEqual(
            [tuple(r) for r in writer.db.execute("SELECT * FROM records ORDER BY id")],
            records,
        )
        real = sqlite3.connect

        def connect(*args, **kwargs):
            return real(*args, **{**kwargs, "timeout": 0.1})

        writer.db.execute("BEGIN IMMEDIATE")
        try:
            with patch("cu_brief.archive.sqlite3.connect", connect):
                # Reopening an upgraded archive must not wait behind an importer.
                other = Archive()
                self.addCleanup(other.db.close)
                self.assertEqual(
                    ids(other.search("нед", name_only=True, file_type="pdf")),
                    ids(before),
                )
        finally:
            writer.db.rollback()

    def test_file_name_search_avoids_the_document_dictionary_and_keeps_scope(self):
        self.db.execute("DROP TABLE idx")
        rows = self.a.search("н", file_type="pdf", name_only=True, time_scope="room")
        self.assertEqual([r["key"] for r in rows], ["root/file"])
        self.assertEqual(len(self.a.search(file_type="pdf")), 4)
        rows = self.a.search(
            "Неделя 13",
            record_ids=list(self.ids.values()),
            name_only=True,
            phrase=True,
            file_type="pdf",
        )
        self.assertEqual({r["key"] for r in rows}, {"lesson/5/file", "root/file"})

    def test_interrupted_index_install_rolls_back_and_can_retry(self):
        from cu_brief.file_filters import ensure_name_index, has_name_index

        with contextlib.closing(
            sqlite3.connect(":memory:", isolation_level=None)
        ) as db:
            db.executescript("""
                CREATE TABLE records(id INTEGER PRIMARY KEY, title TEXT, kind TEXT);
                INSERT INTO records VALUES (1,'Рубеж.pdf','attachment');
                INSERT INTO records VALUES (2,'Рубеж.pdf','message');
                """)

            def interrupt(action, *_):
                if action == sqlite3.SQLITE_CREATE_TRIGGER:
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            db.set_authorizer(interrupt)
            with self.assertRaises(sqlite3.DatabaseError):
                ensure_name_index(db)
            db.set_authorizer(None)
            self.assertFalse(has_name_index(db))
            self.assertFalse(db.in_transaction)
            ensure_name_index(db)
            self.assertEqual(
                db.execute(
                    "SELECT rowid FROM file_names WHERE file_names MATCH 'руб*'"
                ).fetchall(),
                [(1,)],
            )
