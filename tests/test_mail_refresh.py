"""Mailbox reconciliation must require affirmative evidence of a complete listing."""

import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from cu_brief.archive import Archive
from cu_brief.common import Problem, SessionExpired
from cu_brief.library import save_original
from cu_brief.progress import SourceProgress
from cu_brief.sources import mail


class MailRefresh(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.a = Archive(tmp.name)
        self.db = self.a.db
        self.addCleanup(self.db.close)
        scan = self.a.start("mail")
        scan.put(
            "folder/1", "5", "email", "Previously saved", "Old letter", version="700"
        )
        scan.finish()
        self.api = Mock()
        self.api.request.side_effect = Problem("No mail body")
        self.folders = [{"fid": "1", "name": "Inbox"}]
        self.page = {"message": [], "details": {"has-more": False}}
        self.enterContext(patch.object(mail, "Api", return_value=self.api))
        self.enterContext(
            patch.object(
                mail,
                "bootstrap",
                return_value=({"uid": "me"}, [{"api": {"message-source": "/eml"}}]),
            )
        )
        self.enterContext(patch.object(mail, "model", side_effect=self.model))

    def model(self, _api, _config, name, params):
        if name == "folders":
            return {"folder": self.folders}
        self.assertEqual(name, "messages")
        self.assertEqual(params["current_folder"], "1")
        return self.page

    def refresh(self, **kw):
        scan = self.a.start("mail", **kw)
        try:
            mail.sync(scan, {})
        except Problem as exc:
            return scan.finish(str(exc))
        return scan.finish()

    def test_idle_sync_uses_bounded_page_lookups_and_reports_folder_messages(self):
        scan = self.a.start("mail", new_only=True)
        rows = [{"mid": str(1000 + i), "size": 500} for i in range(250)]
        for item in rows:
            scan.put(
                "folder/1",
                item["mid"],
                "email",
                "Already loaded",
                "body",
                version="500",
            )
        scan.finish()
        self.folders[0]["count"] = len(rows)
        queries, events = [], []
        self.db.set_trace_callback(
            lambda q: queries.append(1) if q.startswith("SELECT") else None
        )
        try:
            with (
                SourceProgress("mail", events.append).monitor(),
                patch.object(mail, "messages", return_value=iter(rows)),
            ):
                self.assertTrue(self.refresh(new_only=True))
        finally:
            self.db.set_trace_callback(None)
        self.api.request.assert_not_called()
        self.assertLess(len(queries), 20)
        self.assertIn(
            {"unit": "emails", "processed": 250, "total": 250},
            [e.get("work") for e in events],
        )
        self.assertNotIn("Inbox", str(events))

    def test_downloads_overlap_on_two_clients_and_store_in_listing_order(self):
        clients, calls, gates = [], [], threading.Barrier(2, timeout=1.5)

        class Fake:
            def __init__(self, *_):
                clients.append(self)
                self.http = Mock()

            def request(self, method, path, *, stream):
                mid = path.split("/")[-2]
                calls.append((mid, clients.index(self), threading.get_ident()))
                if mid in ("71", "72"):
                    gates.wait()
                return (
                    "From: student@example.org\nSubject: Letter " + mid + "\n\nExample"
                ).encode()

        self.page = {"message": [{"mid": str(i), "size": 107} for i in range(71, 76)]}
        with (
            patch.object(mail, "Api", Fake),
            patch.object(mail, "read_response", side_effect=lambda r: r),
        ):
            self.assertTrue(self.refresh(new_only=True))
        self.assertEqual(len(clients), 2)
        for c in clients:
            c.http.close.assert_called_once()
        self.assertEqual(sorted(r[0] for r in calls), ["71", "72", "73", "74", "75"])
        self.assertEqual(len({r[2] for r in calls}), 2)
        self.assertTrue(
            all(
                (client == 0) == (thread == threading.get_ident())
                for _, client, thread in calls
            )
        )
        found = [r[0] for r in self.db.execute("SELECT key FROM records ORDER BY id")]
        self.assertEqual(found, ["5", "71", "72", "73", "74", "75"])

    def test_large_and_unknown_messages_do_not_create_a_read_ahead_client(self):
        self.page = {
            "message": [
                {"mid": "70", "size": 300},
                {"mid": "71", "size": 120 * 1024 * 1024},
                {"mid": "72", "size": 14},
                {"mid": "73"},
            ]
        }
        self.api.request.side_effect = None
        with patch.object(
            mail, "read_response", return_value=b"Subject: Letter\n\nExample"
        ):
            self.assertTrue(self.refresh(new_only=True))
        self.assertEqual(mail.Api.call_count, 1)
        self.assertEqual(self.api.request.call_count, 4)

    def test_skipped_email_with_a_missing_attachment_still_gets_one_retry(self):
        scan = self.a.start("mail", new_only=True)
        scan.put(
            "folder/1",
            "5/part/1",
            "attachment",
            "lost.txt",
            "Failure",
            parent="5",
            coverage="unavailable",
        )
        scan.finish()
        self.page = {"message": [{"mid": "5", "size": 700}]}
        self.assertFalse(self.refresh(new_only=True))
        self.api.request.assert_called_once()
        self.assertTrue(self.a.search("Old letter", "mail"))

    def test_unchanged_email_with_a_deferred_attachment_reuses_the_saved_pass(self):
        scan = self.a.start("mail", new_only=True, content="text")
        scan.put(
            "folder/1",
            "5/part/1",
            "attachment",
            "diagram.png",
            "OCR deferred",
            parent="5",
            coverage="deferred",
            state="parse:text:image/png",
            version="img",
        )
        scan.finish()
        save_original(
            self.a, "mail", "folder/1", "5/part/1", "img", "diagram.png", b"fixture"
        )
        self.page = {"message": [{"mid": "5", "size": 700}]}
        before = self.db.execute("SELECT id,seen FROM records ORDER BY id").fetchall()
        self.assertTrue(self.refresh(content="text"))
        self.assertEqual(
            self.db.execute("SELECT id,seen FROM records ORDER BY id").fetchall(),
            before,
        )
        self.api.request.assert_not_called()
        self.assertTrue(self.a.search("diagram", "mail"))
        self.assertFalse(self.refresh(content="ocr"))
        self.api.request.assert_called_once()

    def test_invalid_page_after_an_accepted_page_keeps_earlier_work_and_archive(self):
        self.api.request.side_effect = None
        with (
            patch.object(
                mail,
                "model",
                side_effect=[
                    {"folder": self.folders},
                    {
                        "message": [{"mid": "71", "size": 107}],
                        "details": {"has-more": True},
                    },
                    {"message": [{"mid": "71"}]},
                ],
            ),
            patch.object(
                mail, "read_response", return_value=b"Subject: Recovered\n\nExample"
            ),
        ):
            self.assertFalse(self.refresh(new_only=True))
        self.api.request.assert_called_once()
        self.assertTrue(self.a.search("Recovered", "mail"))
        self.assertTrue(self.a.search("Old letter", "mail"))

    def test_empty_or_invalid_folder_inventory_cannot_clear_local_mail(self):
        for data in ([], {}, [None], [{"fid": ""}], [{"fid": None}], [""]):
            with self.subTest(data=data):
                self.folders = data
                self.assertFalse(self.refresh())
                self.assertTrue(self.a.search("Old letter", "mail"))

    def test_incomplete_listing_never_purges_a_previously_saved_folder(self):
        for data in (
            {},
            {"details": {}},
            {"message": None},
            {"message": {}},
            {"message": [{"mid": None}]},
            {"message": [{"mid": ""}]},
            {"message": [], "details": {"has-more": True}},
            {"message": [], "details": {"has-more": "unknown"}},
        ):
            with self.subTest(data=data):
                self.page = data
                self.assertFalse(self.refresh())
                self.assertTrue(self.a.search("Old letter", "mail"))
        self.api.request.assert_not_called()

    def test_confirmed_empty_folder_reconciles_only_in_history_mode(self):
        self.folders[0]["count"] = 0
        self.assertTrue(self.refresh(new_only=True))
        self.assertTrue(self.a.search("Old letter", "mail"))
        self.assertTrue(self.refresh())
        self.assertFalse(self.a.search("Old letter", "mail"))

    def test_missing_rows_need_both_an_explicit_zero_and_an_end_of_list(self):
        self.page = {"details": {"has-more": False}}
        self.assertFalse(self.refresh())
        self.assertTrue(self.a.search("Old letter", "mail"))
        self.folders[0]["count"] = "0"
        self.assertTrue(self.refresh())
        self.assertFalse(self.a.search("Old letter", "mail"))

    def test_expired_prefetch_stops_the_next_pair_and_preserves_completed_mail(self):
        self.page = {"message": [{"mid": str(i), "size": 300} for i in range(71, 75)]}
        worker = Mock()
        worker.request.side_effect = SessionExpired("Expired")
        self.api.request.side_effect = None
        with (
            patch.object(mail, "Api", side_effect=[self.api, worker]),
            patch.object(
                mail, "read_response", return_value=b"Subject: Recent\n\nVerified"
            ),
        ):
            self.assertFalse(self.refresh(new_only=True))
        self.api.request.assert_called_once()
        worker.request.assert_called_once()
        self.api.http.close.assert_called_once()
        worker.http.close.assert_called_once()
        self.assertTrue(self.a.search("Verified", "mail"))
        self.assertTrue(self.a.search("Old letter", "mail"))
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM records").fetchone()[0], 2
        )

    def test_a_partial_listing_keeps_the_old_content_and_reports_gaps(self):
        self.folders[0]["count"] = 2
        self.page = {
            "message": [{"mid": "7", "subject": "Project", "firstline": "New outline"}]
        }
        self.assertFalse(self.refresh())
        self.assertTrue(self.a.search("Old letter", "mail"))
        self.assertEqual(self.a.search("New outline", "mail")[0]["coverage"], "partial")

    def test_partial_sign_in_message_does_not_index_codes_or_reset_links(self):
        self.page = {
            "message": [
                {
                    "mid": "7",
                    "subject": "Код подтверждения 123456",
                    "firstline": "Подтвердите 123456",
                },
                {
                    "mid": "8",
                    "subject": "Log in",
                    "firstline": "Your verification code is 543210",
                },
                {
                    "mid": "9",
                    "subject": "Сброс пароля",
                    "firstline": "https://example.org/recovery/example",
                },
            ]
        }
        self.assertFalse(self.refresh())
        self.assertFalse(self.a.search("123456", "mail"))
        self.assertFalse(self.a.search("543210", "mail"))
        self.assertFalse(self.a.search("recovery", "mail"))
        self.assertEqual(len(self.a.search("redacted", "mail")), 3)
        self.assertEqual(
            self.db.execute(
                "SELECT count(*) FROM records WHERE coverage='partial'"
            ).fetchone()[0],
            3,
        )

    def test_expired_session_never_creates_partial_mail_from_listing(self):
        self.api.request.side_effect = SessionExpired("Expired")
        self.page = {
            "message": [{"mid": "7", "subject": "New subject", "firstline": "preview"}]
        }
        self.assertFalse(self.refresh())
        self.api.request.assert_called_once()
        self.assertEqual(self.a.status()["mail"]["result"], "failed")
        self.assertFalse(self.a.search("preview", "mail"))
        self.assertTrue(self.a.search("Old letter", "mail"))

    def test_a_cached_email_must_not_retain_a_deleted_letter_with_the_same_thread_id(
        self,
    ):
        first = self.a.start("mail", new_only=True)
        first.put("folder/1", "6", "email", "Follow up", "Withdrawn letter", parent="5")
        first.finish()
        self.page = {"message": [{"mid": "5", "size": 700}]}
        self.assertTrue(self.refresh())
        self.api.request.assert_not_called()
        self.assertTrue(self.a.search("Old letter", "mail"))
        self.assertFalse(self.a.search("Withdrawn letter", "mail"))
