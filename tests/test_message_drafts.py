import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext
from unittest.mock import MagicMock, patch

from cu_brief import drafts
from cu_brief.archive import Archive
from cu_brief.common import Problem

CID = "a" * 26


class DraftTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {"CU_BRIEF_HOME": tmp.name})
        env.start()
        self.addCleanup(env.stop)
        archive = Archive(tmp.name)
        with closing(archive.db):
            s = archive.start("time")
            s.put(CID, "channel", "channel", "Study group", channel="Study group")
            s.finish()
            archive.db.execute("INSERT INTO channels VALUES (?,1)", (CID,))
            s = archive.start("lms")
            s.put("task/31", "task", "assignment", "Final project", channel="Python")
            s.finish()
            self.cid, self.task = [
                r[0] for r in archive.db.execute("SELECT id FROM records ORDER BY id")
            ]

    def test_prepare_is_local_and_destinations_are_typed(self):
        with (
            patch("requests.Session.request", side_effect=AssertionError),
            patch("subprocess.Popen", side_effect=AssertionError),
        ):
            a = drafts.prepare_time_message(self.cid, "Exact text")
            drafts.prepare_lms_comment(self.task, "Question")
            drafts.prepare_yandex_email(["a@example.org"], "Exam", "Hello")
            with self.assertRaises(Problem):
                drafts.prepare_time_message(self.task, "Oops")
            with self.assertRaises(Problem):
                drafts.prepare_yandex_email(
                    ["a@example.org\nBcc: other@example.org"], "s", "b"
                )
        self.assertEqual(len(drafts.pending()), 3)
        self.assertEqual(drafts.get(a["id"])["body"], "Exact text")

    def test_native_confirmation_is_required(self):
        key = drafts.prepare_time_message(self.cid, "Exact text")["id"]
        with (
            patch.object(
                drafts,
                "time_preview",
                return_value={
                    "sender": "me",
                    "destination": "Study group",
                    "identity": "group",
                },
            ),
            patch.object(drafts, "dialog", return_value="cancel"),
            patch.object(drafts, "post_time") as send,
        ):
            drafts.review(key)
            send.assert_not_called()
        self.assertEqual(drafts.get(key)["state"], "pending")

    def test_two_confirmations_claim_one_send_and_uncertain_delivery_is_terminal(self):
        key = drafts.prepare_time_message(self.cid, "Exact text")["id"]
        barrier = threading.Barrier(2)

        def confirm(*_):
            barrier.wait(timeout=3)
            return "send"

        with (
            patch.object(
                drafts,
                "time_preview",
                return_value={
                    "sender": "me",
                    "destination": "Study group",
                    "identity": "group",
                },
            ),
            patch.object(drafts, "dialog", side_effect=confirm),
            patch.object(drafts, "post_time", side_effect=TimeoutError) as send,
        ):

            def attempt():
                try:
                    drafts.review(key)
                except Problem:
                    pass

            with ThreadPoolExecutor(2) as pool:
                list(pool.map(lambda _: attempt(), range(2)))
            self.assertEqual(send.call_count, 1)
            self.assertEqual(drafts.get(key)["state"], "unconfirmed")
            with patch.object(drafts, "dialog", return_value="send"):
                attempt()
            self.assertEqual(send.call_count, 1)

    def test_unsupported_destinations_never_dispatch(self):
        key = drafts.prepare_lms_comment(self.task, "Question")["id"]
        with (
            patch.object(drafts, "dialog", return_value="send"),
            patch.object(drafts, "post_time") as send,
        ):
            with self.assertRaises(Problem):
                drafts.review(key)
            send.assert_not_called()
        self.assertEqual(drafts.get(key)["state"], "pending")

    def test_delivery_matches_the_review_and_requires_a_receipt(self):
        uid, tid, pid = "u" * 26, "t" * 26, "p" * 26
        api = MagicMock()
        api.http.headers = {"Cookie": "MMCSRF=fixture-value"}
        routes = {
            "/api/v4/users/me": {"id": uid, "username": "student"},
            f"/api/v4/channels/{CID}": {
                "id": CID,
                "type": "P",
                "name": "project",
                "display_name": "Project",
                "team_id": tid,
            },
            f"/api/v4/channels/{CID}/members/{uid}": {
                "user_id": uid,
                "channel_id": CID,
            },
            f"/api/v4/teams/{tid}": {"id": tid, "display_name": "Campus"},
        }
        api.json.side_effect = routes.__getitem__
        body = "Could you clarify the deadline?"
        reply = api.http.post.return_value.__enter__.return_value
        reply.status_code = 201
        reply.json.return_value = {
            "id": pid,
            "message": body,
            "channel_id": CID,
            "user_id": uid,
        }

        def confirm(preview):
            self.assertEqual(preview["sender"], "@student")
            self.assertEqual(preview["live_destination"], "Campus · Project (#project)")
            self.assertEqual(preview["target"], CID)
            self.assertEqual(preview["body"], body)
            return "send"

        with (
            patch.object(drafts, "time_account", side_effect=lambda: nullcontext(api)),
            patch.object(drafts, "dialog", side_effect=confirm),
        ):
            key = drafts.prepare_time_message(self.cid, body)["id"]
            self.assertEqual(drafts.review(key), {"status": "sent", "receipt": pid})
            api.http.post.assert_called_once_with(
                "https://time.cu.ru/api/v4/posts",
                json={"channel_id": CID, "message": body},
                headers={
                    "Origin": "https://time.cu.ru",
                    "X-Requested-With": "XMLHttpRequest",
                    "X-CSRF-Token": "fixture-value",
                },
                allow_redirects=False,
                timeout=(10, 30),
            )
            with self.assertRaises(Problem):
                drafts.review(key)
            self.assertEqual(api.http.post.call_count, 1)
            key = drafts.prepare_time_message(self.cid, body)["id"]
            reply.json.return_value["channel_id"] = "elsewhere"
            self.assertEqual(drafts.review(key)["status"], "unconfirmed")

    def test_changed_conversation_or_draft_requires_review(self):
        key = drafts.prepare_time_message(self.cid, "original")["id"]
        draft = drafts.get(key)
        with patch.object(
            drafts, "time_account", return_value=nullcontext(MagicMock())
        ) as account:
            with (
                patch.object(
                    drafts, "live_destination", return_value={"sender": "another user"}
                ),
                self.assertRaises(drafts.BeforeSend),
            ):
                drafts.post_time(draft, {"sender": "reviewed user"})
            account.return_value.enter_result.http.post.assert_not_called()

        def tamper(_):
            with drafts.database() as db:
                db.execute("UPDATE drafts SET body='replacement' WHERE id=?", (key,))
            return "send"

        with (
            patch.object(drafts, "dialog", side_effect=tamper),
            patch.object(
                drafts,
                "time_preview",
                return_value={"sender": "me", "destination": "class", "identity": "id"},
            ),
            patch.object(drafts, "post_time") as post,
        ):
            with self.assertRaises(Problem):
                drafts.review(key)
            post.assert_not_called()

    def test_discard_removes_local_draft(self):
        key = drafts.prepare_yandex_email(["a@example.org"], "Exam", "Hello")["id"]
        with patch.object(drafts, "dialog", return_value="discard"):
            self.assertEqual(drafts.review(key), {"status": "discarded"})
        self.assertEqual(drafts.pending(), [])
        with self.assertRaises(Problem):
            drafts.get(key)
