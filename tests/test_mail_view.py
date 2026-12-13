import tempfile
import unittest

from cu_brief.archive import Archive
from cu_brief.entry import entry_details

ENVELOPE = (
    "From: Sender\nTo: Reader\nDate: Fri, 1 Jan 2027 00:00:00 +0000\nMessage-ID: <a>\n"
)
EVENT = """BEGIN:VEVENT
UID:abc
DTSTART;TZID=Europe/Moscow:20270108T120000
DURATION:PT1H30M
SUMMARY:Защита\\, этап 2
LOCATION:Аудитория
  221
RRULE:FREQ=WEEKLY
END:VEVENT"""
ALL_DAY = """BEGIN:VEVENT
UID:b
DTSTART;VALUE=DATE:20270105
DTEND;VALUE=DATE:20270107
STATUS:CANCELLED
RECURRENCE-ID;VALUE=DATE:20270105
END:VEVENT"""


def invite(*events, method="REQUEST"):
    return "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "METHOD:" + method,
            *events,
            "END:VCALENDAR",
            "",
        ]
    )


class MailView(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = Archive(tmp.name)
        self.addCleanup(self.archive.db.close)
        self.scan = self.archive.start("mail")

    def read(self, body, *, key="m", file=None, coverage="text"):
        self.scan.put(
            "folder",
            key,
            "attachment" if file else "email",
            file or "Subject",
            body,
            parent="m" if file else "thread",
            coverage=coverage,
        )
        saved = self.archive.db.execute(
            "SELECT id,body FROM records WHERE key=?", (key,)
        ).fetchone()
        details = entry_details(self.archive, saved["id"])
        self.assertEqual(saved["body"], body)
        return details

    def test_text_skips_only_a_recognized_envelope_and_keeps_forwarded_headers(self):
        letter = "From: Previous sender\nDate: Yesterday\nПроверить отчёт"
        data = self.read(ENVELOPE.replace("\n", "\r\n") + letter)
        self.assertEqual(data["description"], letter)
        self.assertIsNone(data["mail"]["notice"])
        self.assertFalse(data["mail"]["preview_only"])
        self.assertFalse(data["truncated"])
        for n, text in enumerate(
            ("From: university\nThanks!", "Date: Friday\nNotes", "Hello")
        ):
            self.assertEqual(self.read(text, key=str(n))["description"], text)

    def test_invite_preserves_dates_instances_exclusive_end_and_cancellation(self):
        text = ENVELOPE + "Bring the notes.\n" + invite(EVENT, ALL_DAY)
        result = self.read(text)
        self.assertEqual(result["description"], "Bring the notes.")
        self.assertFalse(result["truncated"])
        notice = result["mail"]["notice"]
        self.assertEqual((notice["method"], notice["total"]), ("REQUEST", 2))
        first, second = notice["events"]
        self.assertEqual(first["summary"], "Защита, этап 2")
        self.assertEqual(first["location"], "Аудитория 221")
        self.assertEqual(first["start"], "2027-01-08T12:00:00+03:00")
        self.assertEqual(first["end"], "2027-01-08T13:30:00+03:00")
        self.assertTrue(first["recurring"])
        self.assertFalse(first["cancelled"])
        self.assertTrue(second["instance"])
        self.assertTrue(second["cancelled"])
        self.assertEqual((second["start"], second["end"]), ("2027-01-05", "2027-01-07"))

    def test_cancellation_and_file_are_independent_and_preserve_original_actions(self):
        data = invite(EVENT, method="CANCEL")
        attached = self.read(data, file="invite.ICS", key="part")
        self.assertTrue(attached["mail"]["notice"]["events"][0]["cancelled"])
        self.assertEqual(attached["description"], "")
        self.assertIsNotNone(attached["file"])
        self.assertEqual(
            self.read(data, key="part2", file="notes.txt")["description"], data
        )
        result = self.read(ENVELOPE + "Notice\n" + data)
        self.assertEqual(len(result["files"]), 2)
        self.assertEqual(result["mail"]["notice"]["method"], "CANCEL")

    def test_malformed_overlarge_and_nonterminal_payloads_keep_plain_text(self):
        for n, raw in enumerate(
            (
                invite("nothing"),
                invite("BEGIN:VEVENT\nDTSTART:invalid\nEND:VEVENT"),
                invite(EVENT) + "Important postscript",
                invite(EVENT.replace("Europe/Moscow", "Missing/Zone")),
                invite(
                    EVENT.replace("UID:abc", "UID:abc\nDESCRIPTION:" + "x" * 270000)
                ),
            )
        ):
            result = self.read(ENVELOPE + raw, key=str(n))
            self.assertIsNone(result["mail"]["notice"])
            self.assertTrue(result["description"].startswith("BEGIN:VCALENDAR"))
            self.assertEqual(result["truncated"], len(raw) > 256000)

    def test_partial_mail_and_long_letters_never_pretend_to_be_complete(self):
        partial = self.read("Preview\n" + invite(EVENT), coverage="partial")
        self.assertTrue(partial["mail"]["preview_only"])
        self.assertIsNone(partial["mail"]["notice"])
        long = self.read(ENVELOPE + "Ж" * 8000, key="long")
        self.assertTrue(long["truncated"])
        self.assertLessEqual(len(long["description"]), 1800)
        self.assertTrue(long["description"].startswith("Ж"))
        empty = self.read(ENVELOPE, key="empty")
        self.assertEqual(empty["description"], "")

    def test_bulk_invitations_are_bounded_and_do_not_expand_recurrences(self):
        result = self.read(
            ENVELOPE
            + invite(*(EVENT.replace("UID:abc", f"UID:abc{i}") for i in range(10)))
        )
        notice = result["mail"]["notice"]
        self.assertEqual(notice["total"], 10)
        self.assertEqual(len(notice["events"]), 4)
