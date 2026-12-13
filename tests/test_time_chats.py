"""Chat names are labels. A visible archive record identifies one exact conversation."""

import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cu_brief.archive import Archive
from cu_brief.common import Problem


class TimeChatsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.a = Archive(self.root)
        self.db = self.a.db
        self.addCleanup(self.db.close)
        self.scan = self.a.start("time")

        def add(scope, key, kind, title, body="", **kw):
            self.scan.put(scope, key, kind, title, body, **kw)
            return self.db.execute(
                "SELECT id FROM records WHERE scope=? AND key=?", (scope, key)
            ).fetchone()[0]

        self.add = add
        for scope, name, code in [
            ("dm", "Семён", "D"),
            ("room", "Статистика", "P"),
            ("group", "Статистика", "G"),
            ("left", "Hidden", "O"),
            ("empty", "Empty", "O"),
        ]:
            add(
                scope,
                "channel",
                "channel",
                name,
                "name: Demo\ntype: " + code + "\nmetadata: hidden",
                channel=name,
            )
            self.db.execute(
                "INSERT INTO channels VALUES(?,?)", (scope, int(scope != "left"))
            )
        self.dm = add(
            "dm",
            "p",
            "message",
            "time",
            "Срок уточнён",
            channel="Семён",
            published="2026-03-08T11:00:00+00:00",
        )
        self.reply = add(
            "room",
            "p2",
            "reply",
            "time",
            "Срок уточнён",
            parent="p",
            channel="Статистика",
            published="2026-03-10T11:00:00+00:00",
        )
        self.root_post = add(
            "room",
            "p",
            "message",
            "time",
            "Вопрос о задании",
            channel="Статистика",
            published="2026-03-09T10:00:00+00:00",
        )
        self.file = add(
            "room",
            "p/file/1",
            "attachment",
            "answer.pdf",
            "Срок указан в файле",
            parent="p",
            channel="Статистика",
        )
        self.group = add(
            "group",
            "p",
            "message",
            "time",
            "Срок уточнён",
            channel="Статистика",
            published="2026-03-09T11:00:00+00:00",
        )
        self.hidden = add(
            "left",
            "p",
            "message",
            "Hidden message",
            "hidden",
            channel="Hidden",
            published="2026-03-12T11:00:00+00:00",
        )
        self.local = add(
            "local-only",
            "p",
            "message",
            "Thread",
            "archived",
            channel="Only this thread",
            published="2026-03-05T11:00:00+00:00",
        )

    def page(self, **args):
        from cu_brief.time_chats import browse_time

        return browse_time(self.a, **args)

    def test_directory_respects_membership_and_missing_or_empty_chat_records(self):
        data = self.page(limit=2)
        self.assertEqual(data["total"], 5)
        self.assertEqual(data["next_offset"], 2)
        first, second = data["items"]
        self.assertEqual([first["name"], second["name"]], ["Статистика", "Статистика"])
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(
            (first["type"], first["messages"], first["last_message_at"]),
            ("private", 2, "2026-03-10T11:00:00+00:00"),
        )
        self.assertEqual(second["type"], "group")
        rest = self.page(offset=2)
        self.assertEqual(
            [r["name"] for r in rest["items"]], ["Семён", "Only this thread", "Empty"]
        )
        self.assertIsNone(rest["next_offset"])
        self.assertEqual(rest["items"][-1]["messages"], 0)
        self.assertEqual(rest["items"][1]["id"], self.local)
        self.assertNotIn("hidden", json.dumps(data).lower())
        self.assertEqual(self.page(query="СЕМЕН")["items"][0]["type"], "direct")
        self.assertEqual(self.page(category="channels")["total"], 2)
        self.assertEqual(self.page(category="groups")["total"], 1)
        self.assertEqual(self.page(category="direct")["total"], 1)

    def test_chat_scope_works_from_a_post_reply_channel_or_attachment(self):
        room = self.page()["items"][0]
        for anchor in (self.root_post, self.reply, self.file, room["id"]):
            page = self.page(chat_record=anchor, limit=1)
            self.assertEqual(page["conversation"], room)
            self.assertEqual([r["id"] for r in page["items"]], [self.reply])
            self.assertEqual(page["next_offset"], 1)
            older = self.page(chat_record=anchor, offset=1)
            self.assertEqual([r["id"] for r in older["items"]], [self.root_post])
        self.assertEqual(
            [
                f["id"]
                for f in self.page(chat_record=self.reply, files_only=True)["items"]
            ],
            [self.file],
        )
        result = self.page(chat_record=self.reply, query="срок")
        self.assertEqual({f["id"] for f in result["items"]}, {self.file, self.reply})
        scoped = self.page(chat_record=self.reply, query="срок", files_only=True)
        self.assertEqual([f["id"] for f in scoped["items"]], [self.file])
        self.assertEqual(
            self.page(chat_record=self.reply, query=f"#{self.group}")["items"], []
        )
        self.assertEqual(
            self.page(chat_record=self.local)["items"][0]["id"], self.local
        )

    def test_small_chat_search_does_not_visit_the_unrelated_history(self):
        self.db.executescript(
            """WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<3000)
            INSERT INTO records SELECT 100+i,'time','other','post'||i,'attachment',
                'sample','Срок','','','','','2030-01-01','','','text','','' FROM n"""
        )
        for options in ({"query": "срок"}, {"files_only": True}):
            with self.subTest(options=options):
                chunks = []
                self.db.set_progress_handler(
                    lambda ticks=chunks: ticks.append(1) or 0, 500
                )
                try:
                    hits = self.page(chat_record=self.reply, **options)["items"]
                finally:
                    self.db.set_progress_handler(None, 0)
                self.assertIn(self.file, [hit["id"] for hit in hits])
                self.assertLess(len(chunks), 16)

    def test_in_chat_phrase_matches_neither_prefix_nor_reversed_order(self):
        def find(query):
            return self.page(
                chat_record=self.reply, query=query, files_only=True, phrase=True
            )["items"]

        self.assertEqual([r["id"] for r in find("срок указан")], [self.file])
        self.assertFalse(find("указан срок"))
        self.assertFalse(find("срок указ"))
        with self.assertRaises(Problem):
            self.page(query="срок указан", phrase=True)

    def test_current_access_checked_on_every_read_including_files(self):
        room = self.page()["items"][0]
        self.db.execute("UPDATE channels SET joined=0 WHERE id='room'")
        other = self.a.start("lms")
        other.put("room", "p", "assignment", "not a chat")
        for anchor in [
            self.hidden,
            self.reply,
            self.file,
            room["id"],
            60000,
            self.db.execute("SELECT id FROM records WHERE source='lms'").fetchone()[0],
        ]:
            with self.subTest(anchor=anchor), self.assertRaises(Problem):
                self.page(chat_record=anchor)
        self.assertEqual(self.page(query="Статистика")["total"], 1)

    def test_parameters_are_bounded_and_unambiguous(self):
        for args in (
            {"limit": 0},
            {"limit": 51},
            {"offset": -1},
            {"query": "a" * 321},
            {"category": "unknown"},
            {"files_only": True},
            {"chat_record": True},
            {"chat_record": 2**63},
            {"chat_record": self.reply, "category": "groups"},
        ):
            with self.subTest(args=args), self.assertRaises(Problem):
                self.page(**args)

    def test_missing_query_file_does_not_break_other_commands(self):
        path = Path(__file__).resolve().parents[1] / "cu_brief" / "time_chats.py"
        with patch.object(Path, "read_text", side_effect=FileNotFoundError):
            module = runpy.run_path(str(path), run_name="cu_brief.missing_query_test")
            self.assertIn("Category", module)
            with self.assertRaisesRegex(Problem, "Time"):
                module["browse_time"](self.a)

    def test_read_only_cli_and_mcp_share_the_directory_and_history(self):
        from cu_brief import agent

        with patch.dict(
            os.environ,
            {"CU_BRIEF_HOME": self.root, "PYTHONIOENCODING": "utf-8", "PYTHONPATH": ""},
        ):
            for args, options in (
                (["--category", "direct"], {"category": "direct"}),
                (
                    ["--chat-record", str(self.file), "--files-only"],
                    {"chat_record": self.file, "files_only": True},
                ),
                (
                    [
                        "--chat-record",
                        str(self.file),
                        "--query",
                        "указан срок",
                        "--phrase",
                    ],
                    {"chat_record": self.file, "query": "указан срок", "phrase": True},
                ),
            ):
                result = subprocess.run(
                    [sys.executable, "-S", "-m", "cu_brief.cli", "browse-time", *args],
                    cwd=Path(__file__).resolve().parents[1],
                    capture_output=True,
                    timeout=10,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(
                    json.loads(result.stdout), agent.browse_time(**options)
                )
