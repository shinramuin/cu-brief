import tempfile
import unittest
from datetime import datetime, timedelta
from email.message import EmailMessage
from unittest.mock import patch

from cu_brief.archive import Archive
from cu_brief.attention import ZONE, attention
from cu_brief.sources.mail import folder_list, import_message, messages


class MailTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = Archive(tmp.name)
        self.addCleanup(self.archive.db.close)

    def test_original_mime_body_attachment_and_source(self):
        m = EmailMessage()
        m["From"] = "lecturer@example.org"
        m["To"] = "student@example.org"
        m["Subject"] = "Please submit the essay"
        m.set_content("Send the essay before class.")
        m.add_attachment(
            b"Include the reference list.",
            maintype="text",
            subtype="plain",
            filename="rubric.txt",
        )
        scan = self.archive.start("mail")
        item = {
            "mid": "123",
            "tid": "456",
            "size": 300,
            "date": {"iso": datetime.now(ZONE).isoformat()},
        }
        import_message(scan, "folder/1", "Inbox", item, m.as_bytes())
        scan.complete("folder/1")
        scan.finish()
        result = self.archive.search("reference")[0]
        self.assertEqual(self.archive.related(result["id"])[0]["kind"], "email")
        self.assertEqual(result["url"], "https://mail.yandex.ru/#message/123")
        self.assertEqual(len(attention(self.archive)["messages to check"]), 1)

    def test_folders_with_child_ids_and_rows(self):
        found = folder_list(
            [
                {"fid": "1", "subfolder": [2, {"fid": "3", "name": "Nested"}]},
                {"fid": "2", "name": "Other"},
            ]
        )
        self.assertEqual({str(f["fid"]) for f in found}, {"1", "2", "3"})
        self.assertEqual(
            next(f for f in found if str(f["fid"]) == "2")["name"], "Other"
        )

    def test_pagination_uses_first(self):
        def fake(api, config, name, params):
            first = params["first"]
            return {
                "message": [{"mid": str(first + 1)}],
                "details": {"has-more": first == 0},
            }

        with patch("cu_brief.sources.mail.model", fake):
            self.assertEqual([x["mid"] for x in messages(None, {}, "1")], ["1", "2"])

    def test_redact_sign_in_mail(self):
        m = EmailMessage()
        m["Subject"] = "Код подтверждения 123456"
        m.set_content("123456")
        scan = self.archive.start("mail")
        import_message(scan, "folder/1", "Inbox", {"mid": "1"}, m.as_bytes())
        scan.finish()
        self.assertFalse(self.archive.search("123456"))
        self.assertTrue(self.archive.search("redacted"))

    def test_failed_assignment_is_separate(self):
        scan = self.archive.start("lms")
        scan.put(
            "c",
            "task",
            "assignment",
            "Lab",
            due=datetime.now(ZONE) - timedelta(days=2),
            state="failed",
        )
        scan.finish()
        groups = attention(self.archive)
        self.assertFalse(groups["assignments"])
        self.assertEqual(groups["recently marked failed"][0]["title"], "Lab")
