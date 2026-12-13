"""Excluding a conversation must apply to direct navigation as well as search."""

import tempfile
import unittest

from cu_brief.archive import Archive
from cu_brief.common import Problem
from cu_brief.entry import entry_details
from cu_brief.library import save_original
from cu_brief.promises import promise_evidence
from cu_brief.study import file_path
from cu_brief.submission_evidence import submission_evidence


class MembershipTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.a = Archive(tmp.name)
        self.db = self.a.db
        self.addCleanup(self.db.close)
        scan = self.a.start("time")
        scan.put("chat", "root", "message", "Task", "https://my.cu.ru/learn/tasks/37")
        scan.put(
            "chat",
            "reply",
            "reply",
            "Tomorrow",
            "I will send the draft.",
            parent="root",
            state="own",
        )
        scan.put(
            "chat",
            "file",
            "attachment",
            "Notes.pdf",
            "Read",
            parent="reply",
            version="a",
        )
        scan.finish()
        save_original(self.a, "time", "chat", "file", "a", "Notes.pdf", b"%PDF sample")
        self.ids = {
            r["key"]: r["id"] for r in self.db.execute("SELECT id,key FROM records")
        }
        task = self.a.start("lms")
        task.put("task/37", "task", "assignment", "Homework")
        task.finish()
        self.task = self.db.execute(
            "SELECT * FROM records WHERE source='lms'"
        ).fetchone()

    def test_record_and_related_readers_keep_individually_archived_threads_but_skip_exclusions(
        self,
    ):
        rid = self.ids["reply"]
        self.assertEqual(self.a.read(rid)["kind"], "reply")
        self.assertEqual({r["key"] for r in self.a.related(rid)}, {"root", "file"})
        self.db.execute("INSERT INTO channels VALUES('chat',0)")
        self.assertEqual(self.a.read(rid)["id"], rid)
        self.assertIsNone(self.a.read(rid, visible_only=True))
        self.assertEqual(self.a.related(rid), [])
        self.db.execute("UPDATE channels SET joined=1")
        self.assertEqual(self.a.read(rid, visible_only=True)["id"], rid)
        self.assertEqual(len(self.a.related(rid)), 2)

    def test_entry_and_saved_original_recheck_membership_on_open(self):
        msg, file = self.ids["reply"], self.ids["file"]
        self.assertEqual(entry_details(self.a, msg)["files"][0]["id"], file)
        path, _ = file_path(self.a, file)
        self.db.execute("INSERT INTO channels VALUES('chat',0)")
        with self.assertRaises(Problem):
            entry_details(self.a, msg)
        with self.assertRaises(Problem):
            file_path(self.a, file)
        self.assertTrue(path.is_file())

    def test_derived_evidence_uses_the_same_conversation_visibility(self):
        rid = self.ids["reply"]
        self.assertTrue(promise_evidence(self.a, rid)["items"])
        self.assertEqual(
            len(submission_evidence(self.a, self.task)["linked_messages"]), 1
        )
        self.db.execute("INSERT INTO channels VALUES('chat',0)")
        self.assertEqual(submission_evidence(self.a, self.task)["linked_messages"], [])
        with self.assertRaises(ValueError):
            promise_evidence(self.a, rid)
