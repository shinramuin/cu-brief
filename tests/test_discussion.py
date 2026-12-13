"""Time discussions use only archived posts in the same conversation."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cu_brief.archive import Archive
from cu_brief.discussion import thread_page
from cu_brief.entry import entry_details


class DiscussionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = tmp.name
        self.archive = Archive(tmp.name)
        self.db = self.archive.db
        self.addCleanup(self.db.close)
        scan = self.archive.start("time")
        scan.put("chat", "channel", "channel", "Statistics")
        scan.put(
            "chat",
            "root",
            "message",
            "Question",
            "When is the exam?\nmetadata: reactions: count: 2",
            "https://time.cu.ru/c/pl/root",
            channel="Statistics",
            author="Kate",
            published="2026-12-10T12:00:00Z",
        )
        scan.put("chat", "other", "message", "Other", "Unrelated")
        # Reverse insertion order and include equal timestamps.
        for i in reversed(range(17)):
            scan.put(
                "chat",
                f"r{i}",
                "reply",
                f"Answer {i}",
                f"Text {i}" + ("ю" * 410 if i == 12 else ""),
                channel="Statistics",
                author="Alex",
                parent="root",
                published=f"2026-12-10T12:{1 + i // 2:02}:00Z",
                state="own" if i == 12 else "",
            )
        scan.put("chat", "file", "attachment", "Schedule.pdf", "Document", parent="r12")
        scan.put(
            "chat", "linked", "linked attachment", "Rules.pdf", "Text", parent="root"
        )
        scan.put("chat", "orphan", "reply", "Unresolved", "Reply", parent="absent")
        scan.put(
            "chat", "missing", "attachment", "Gone.pdf", "Document", parent="unknown"
        )
        scan.put(
            "elsewhere",
            "bad",
            "reply",
            "Different scope",
            "Never include me",
            parent="root",
        )
        scan.put("elsewhere", "extra", "attachment", "Other.pdf", "Other", parent="r12")
        scan.finish()
        self.ids = {
            r["key"]: r["id"] for r in self.db.execute("SELECT id,key FROM records")
        }

    def test_selected_reply_and_its_file_open_on_the_same_page(self):
        page = thread_page(self.archive, self.ids["r12"], limit=6)
        self.assertEqual(
            (page["total"], page["offset"], page["anchor_offset"]), (17, 12, 12)
        )
        self.assertEqual(page["root"]["id"], self.ids["root"])
        self.assertEqual(page["channel"], "Statistics")
        self.assertFalse(page["incomplete"])
        self.assertEqual(page["root"]["preview"], "When is the exam?")
        self.assertEqual(page["root"]["files"][0]["id"], self.ids["linked"])
        reply = next(r for r in page["replies"] if r["id"] == page["anchor_id"])
        self.assertTrue(reply["own"])
        self.assertTrue(reply["truncated"])
        self.assertLessEqual(len(reply["preview"]), 200)
        self.assertEqual(reply["file_count"], 1)
        self.assertEqual(reply["files"][0]["id"], self.ids["file"])
        file_page = thread_page(self.archive, self.ids["file"], limit=6)
        self.assertEqual(file_page["replies"], page["replies"])
        self.assertEqual(file_page["anchor_id"], self.ids["r12"])
        self.assertEqual(file_page["record_id"], self.ids["file"])
        self.assertEqual(
            entry_details(self.archive, self.ids["file"])["discussion"]["anchor_id"],
            self.ids["r12"],
        )

    def test_pages_keep_chronology_omit_other_conversations_and_bound_file_lists(self):
        posts = []
        for pos in range(0, 20, 5):
            page = thread_page(self.archive, self.ids["root"], offset=pos, limit=5)
            self.assertLessEqual(len(page["replies"]), 5)
            posts.extend(p["id"] for p in page["replies"])
        expected = [
            r[0]
            for r in self.db.execute(
                "SELECT id FROM records WHERE scope='chat' AND parent='root' AND kind='reply' ORDER BY published,id"
            )
        ]
        self.assertEqual(posts, expected)
        self.assertEqual(len(set(posts)), 17)
        scan = self.archive.start("time", new_only=True)
        for n in range(60):
            scan.put("chat", f"batch{n}", "attachment", "More.pdf", "T", parent="root")
        scan.finish()
        root = thread_page(self.archive, self.ids["root"])["root"]
        self.assertEqual(root["file_count"], 61)
        self.assertEqual(len(root["files"]), 4)

    def test_missing_roots_and_unverified_coverage_are_explicit(self):
        page = thread_page(self.archive, self.ids["orphan"])
        self.assertIsNone(page["root"])
        self.assertTrue(page["incomplete"])
        self.assertEqual(page["total"], 1)
        self.db.execute(
            "INSERT INTO issues VALUES('time','chat/thread/root','Time returned an incomplete thread')"
        )
        self.assertTrue(thread_page(self.archive, self.ids["root"])["incomplete"])
        self.assertIsNone(thread_page(self.archive, self.ids["missing"]))
        self.assertIsNone(thread_page(self.archive, self.ids["channel"]))
        self.assertIsNone(thread_page(self.archive, 999))
        self.assertIsNone(entry_details(self.archive, self.ids["other"])["discussion"])

    def test_original_metadata_remains_readable_and_regular_colons_stay_in_view(self):
        detail = entry_details(self.archive, self.ids["root"])
        self.assertEqual(detail["description"], "When is the exam?")
        self.assertTrue(detail["truncated"])
        self.assertIn("metadata:", self.archive.read(self.ids["root"])["text"])
        text = "Seminar:\ntype: essay\nmetadata: in attached document\nBring a laptop."
        self.db.execute("UPDATE records SET body=? WHERE key='root'", (text,))
        self.assertEqual(
            entry_details(self.archive, self.ids["root"])["description"], text
        )

    def test_cli_and_mcp_share_offline_navigation_and_recheck_membership(self):
        from cu_brief import agent

        env = dict(
            os.environ,
            CU_BRIEF_HOME=self.folder,
            PYTHONIOENCODING="utf-8",
            PYTHONPATH="",
        )
        p = subprocess.run(
            [
                sys.executable,
                "-S",
                "-m",
                "cu_brief.cli",
                "time-thread",
                str(self.ids["file"]),
                "--offset",
                "6",
                "--limit",
                "6",
            ],
            cwd=Path(__file__).resolve().parents[1],
            check=False,
            env=env,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        with patch.dict(os.environ, {"CU_BRIEF_HOME": self.folder}):
            page = agent.time_thread(self.ids["file"], offset=6, limit=6)
            self.assertEqual(json.loads(p.stdout), page)
            self.assertEqual(page["offset"], 6)
            self.assertEqual(page["anchor_offset"], 12)
            self.db.execute("INSERT INTO channels VALUES('chat',0)")
            self.assertIsNone(agent.time_thread(self.ids["file"]))
            self.assertIsNone(agent.read_record(self.ids["root"]))
            self.assertEqual(agent.related_records(self.ids["root"]), [])

    def test_bad_pages_never_include_an_unbounded_dump(self):
        for args in ({"offset": -1}, {"offset": 2**80}, {"limit": 0}, {"limit": 1000}):
            with self.assertRaises(ValueError):
                thread_page(self.archive, self.ids["root"], **args)

    def test_thread_lookup_does_not_scan_other_posts_in_a_large_channel(self):
        self.db.executemany(
            """INSERT INTO records(source,scope,key,kind,title,body,url,channel,author,parent,published,due,state,coverage,version,seen)
                VALUES('time','chat',?,'message','Other','','','','','','','','','text','','')""",
            [(f"other-{i}",) for i in range(2000)],
        )
        checks = []
        self.db.set_progress_handler(lambda: checks.append(1) or 0, 100)
        try:
            page = thread_page(self.archive, self.ids["r12"], limit=6)
        finally:
            self.db.set_progress_handler(None, 0)
        self.assertEqual(page["total"], 17)
        self.assertLess(len(checks), 80)

    def test_nearby_centers_on_the_post_and_pages_by_time_and_id(self):
        self.db.execute("INSERT INTO channels VALUES ('chat',1)")
        self.db.execute(
            "UPDATE records SET published='2026-12-10T12:06:30Z' WHERE key='other'"
        )
        file_id = self.ids["file"]
        detail = entry_details(self.archive, self.ids["other"])
        self.assertIsNone(detail["discussion"])
        self.assertEqual(detail["nearby_anchor"], self.ids["other"])
        file = entry_details(self.archive, file_id)
        self.assertEqual(file["nearby_anchor"], self.ids["r12"])
        first = thread_page(self.archive, file_id, nearby=True, limit=5)
        self.assertEqual(first["anchor_id"], self.ids["r12"])
        self.assertEqual(first["record_id"], file_id)
        self.assertEqual(
            [r["id"] for r in first["posts"]],
            [self.ids[k] for k in ("other", "r13", "r12", "r15", "r14")],
        )
        selected = first["posts"][2]
        self.assertTrue(selected["own"] and selected["truncated"])
        self.assertTrue(selected["reply"])
        self.assertFalse(first["posts"][0]["reply"])
        self.assertEqual(selected["files"][0]["id"], file_id)
        self.assertEqual(first["earlier"], first["posts"][0]["id"])
        self.assertEqual(first["later"], first["posts"][-1]["id"])
        later = thread_page(self.archive, file_id, after=first["later"], limit=5)
        self.assertEqual([r["id"] for r in later["posts"]], [self.ids["r16"]])
        self.assertIsNone(later["later"])
        previous = thread_page(self.archive, file_id, before=later["earlier"], limit=5)
        self.assertEqual(previous, first)
        ids = [r["id"] for r in first["posts"] + later["posts"]]
        while previous["earlier"]:
            previous = thread_page(
                self.archive, file_id, before=previous["earlier"], limit=5
            )
            ids[:0] = [r["id"] for r in previous["posts"]]
        expected = self.db.execute(
            """SELECT id FROM records WHERE scope='chat' AND published!=''
               AND kind IN ('message','reply') ORDER BY published,id"""
        )
        self.assertEqual(ids, [r[0] for r in expected])
        for key in ["root", "r16"]:
            edge = thread_page(self.archive, self.ids[key], nearby=True, limit=4)
            self.assertEqual(len(edge["posts"]), 4)
            self.assertIn(self.ids[key], [r["id"] for r in edge["posts"]])

    def test_nearby_requires_a_joined_chat_and_cursors_in_the_same_chat(self):
        rid = self.ids["root"]
        self.assertIsNotNone(thread_page(self.archive, rid))
        self.assertIsNone(entry_details(self.archive, rid).get("nearby_anchor"))
        self.assertIsNone(thread_page(self.archive, rid, nearby=True))
        self.db.execute("INSERT INTO channels VALUES ('chat',1),('elsewhere',1)")
        self.db.execute(
            "UPDATE records SET published='2026-12-10T12:01:00Z' WHERE key='bad'"
        )
        for key in ("channel", "other", "missing"):
            self.assertIsNone(thread_page(self.archive, self.ids[key], nearby=True))
        for key in ("bad", "file", "other", "channel"):
            self.assertIsNone(thread_page(self.archive, rid, before=self.ids[key]))
        for options in (
            {"nearby": 1},
            {"nearby": True, "offset": 0},
            {"before": 1, "after": 2},
            {"before": False},
            {"after": -1},
            {"before": 2**63},
            {"after": 2, "offset": 1},
            {"nearby": True, "limit": 21},
        ):
            with self.assertRaises(ValueError):
                thread_page(self.archive, rid, **options)
        page = thread_page(self.archive, rid, nearby=True, limit=1)
        self.assertEqual([r["id"] for r in page["posts"]], [rid])
        self.db.execute("UPDATE channels SET joined=0 WHERE id='chat'")
        self.assertIsNone(thread_page(self.archive, rid, after=page["later"]))

    def test_nearby_cli_pipe_and_agent_share_one_offline_view(self):
        from cu_brief import agent, local_reader

        self.db.execute("INSERT INTO channels VALUES ('chat',1)")
        rid = self.ids["file"]
        with patch.dict(os.environ, {"CU_BRIEF_HOME": self.folder}):
            center = agent.time_thread(rid, nearby=True, limit=3)
            for args, expected in (
                (["--nearby"], center),
                (
                    ["--before", str(center["earlier"])],
                    agent.time_thread(rid, before=center["earlier"], limit=3),
                ),
                (
                    ["--after", str(center["later"])],
                    agent.time_thread(rid, after=center["later"], limit=3),
                ),
            ):
                command = ["time-thread", str(rid), *args, "--limit", "3"]
                self.assertEqual(local_reader._read(command), expected)
                p = subprocess.run(
                    [sys.executable, "-S", "-m", "cu_brief.cli", *command],
                    cwd=Path(__file__).resolve().parents[1],
                    check=True,
                    capture_output=True,
                    timeout=10,
                )
                self.assertEqual(json.loads(p.stdout), expected)
            self.db.execute("UPDATE channels SET joined=0")
            self.assertIsNone(agent.time_thread(rid, nearby=True))

    def test_pre_upgrade_nearby_lookup_does_not_walk_unrelated_conversations(self):
        self.db.execute("DROP INDEX by_chat_post")
        self.db.execute("INSERT INTO channels VALUES ('chat',1)")
        self.db.executemany(
            """INSERT INTO records(source,scope,key,kind,title,body,url,channel,author,parent,published,due,state,coverage,version,seen)
                VALUES('time','elsewhere',?,'message','Other','','','','','',?,'','','text','','')""",
            [(f"other-{i}", f"2026-12-{1 + i % 20:02}T08:00:00Z") for i in range(2500)],
        )
        for stage in ("partial", "legacy"):
            if stage == "legacy":
                self.db.execute("DROP INDEX by_source_recent")
                self.db.execute("DROP INDEX by_recent")
            ticks = []
            self.db.set_progress_handler(lambda batch=ticks: batch.append(1) or 0, 100)
            try:
                rid = self.ids["r12"]
                entry = entry_details(self.archive, rid)
                page = thread_page(self.archive, rid, nearby=True, limit=7)
            finally:
                self.db.set_progress_handler(None, 0)
            self.assertEqual(entry["nearby_anchor"], rid)
            self.assertEqual(page["posts"][3]["id"], rid)
            self.assertLess(len(ticks), 120, stage)

    def test_nearby_reads_a_bounded_window_in_a_large_channel(self):
        self.db.execute("INSERT INTO channels VALUES ('chat',1)")
        self.db.executemany(
            """INSERT INTO records(source,scope,key,kind,title,body,url,channel,author,parent,published,due,state,coverage,version,seen)
                VALUES('time','chat',?,'message','Other','','','','','',?,'','','text','','')""",
            [(f"old-{i}", f"2026-12-{1 + i % 20:02}T08:00:00Z") for i in range(3000)],
        )
        checks = []
        self.db.set_progress_handler(lambda: checks.append(1) or 0, 100)
        try:
            page = thread_page(self.archive, self.ids["r12"], nearby=True, limit=6)
        finally:
            self.db.set_progress_handler(None, 0)
        self.assertEqual(len(page["posts"]), 6)
        self.assertLess(len(checks), 60)
