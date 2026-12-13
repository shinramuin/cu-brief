import io
import sqlite3
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta

from cu_brief.archive import Archive
from cu_brief.attention import ZONE, attention, brief
from cu_brief.common import Problem, clean, render, safe_url, same_origin, session
from cu_brief.extract import attachment
from cu_brief.sources import lms, telegram, time, yandex


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.a = Archive(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.a.db.close)

    def test_query_edits_partial_and_deletion(self):
        s = self.a.start("time")
        s.put(
            "abc",
            "1",
            "message",
            "Лабораторная",
            "Лабораторную сдать",
            "https://time.cu.ru/cu/pl/1",
        )
        s.put("abc", "2", "reply", "В пятницу", "К пятнице", parent="1")
        s.complete("abc", "10")
        self.assertTrue(s.finish())
        root = self.a.search("лаборатор")[0]
        self.assertEqual(self.a.related(root["id"])[0]["key"], "2")
        s = self.a.start("time")
        self.assertEqual(s.checkpoint("abc"), "10")
        s.put("abc", "1", "message", "Исправление", "Перенесли")
        s.issue("abc", "connection lost")
        self.assertFalse(s.finish())
        self.assertEqual(len(self.a.search()), 2)
        self.assertFalse(self.a.search("лаборатор"))
        s = self.a.start("time")
        s.put("abc", "1", "message", "Исправление", "Перенесли")
        s.complete("abc", "12")
        s.finish()
        self.assertEqual(len(self.a.search()), 1)
        self.assertTrue(self.a.status()["time"]["success"])

    def test_attention(self):
        today = datetime.now(ZONE)
        s = self.a.start("lms")
        for state in ("reworking", "submitted", "evaluated"):
            s.put(
                "tasks",
                state,
                "assignment",
                state,
                due=today + timedelta(days=1),
                state=state,
            )
        s.finish()
        s = self.a.start("time")
        s.put("team", "1", "reply", "Заполните форму", published=today)
        s.put("team", "2", "message", "Сдать отчёт", published=today, state="own")
        s.put(
            "team",
            "3",
            "message",
            "Please register",
            published=today - timedelta(days=20),
        )
        s.finish()
        result = attention(self.a, at=today)
        self.assertEqual([x["title"] for x in result["assignments"]], ["reworking"])
        self.assertEqual([x["key"] for x in result["messages to check"]], ["1"])
        self.assertIn("never synced", brief(self.a))

    def test_read_only_storage(self):
        a = Archive(self.temp.name, readonly=True)
        self.addCleanup(a.db.close)
        self.assertEqual(a.search("anything"), [])
        with self.assertRaises(sqlite3.OperationalError):
            a.start("time")

    def test_attention_skips_historical_bodies_and_keeps_legacy_dates(self):
        today = datetime(2026, 12, 8, 21, tzinfo=ZONE)
        scan = self.a.start("time")
        for key, published in (
            ("old", "2019-01-01T10:00:00Z"),
            ("offset", "2026-11-24T05:30:00-13:00"),
            ("compact", "20261208T100000"),
            ("week", "2026-W50-2T10:00:00"),
        ):
            scan.put(
                "chat", key, "message", "Please register", key, published=published
            )
        scan.put(
            "chat",
            "failure",
            "reply",
            "Result",
            published="2019-01-01",
            state="FAILED",
            due=today,
        )
        excerpts = []

        def excerpt(body, start, size):
            excerpts.append(body)
            return body[start - 1 : start - 1 + size]

        self.a.db.create_function("substr", 3, excerpt)
        result = attention(self.a, at=today)
        self.assertEqual(
            {r["key"] for r in result["messages to check"]},
            {"offset", "compact", "week"},
        )
        self.assertEqual(
            [r["key"] for r in result["recently marked failed"]], ["failure"]
        )
        self.assertNotIn("old", excerpts)

    def test_coverage_counts_use_an_index_for_incomplete_files(self):
        scan = self.a.start("time")
        scan.put("chat", "file", "attachment", "File", coverage="unavailable")
        statements = []
        self.a.db.set_trace_callback(statements.append)
        self.assertEqual(self.a.status()["time"]["files_needing_extraction"], 1)
        self.a.db.set_trace_callback(None)
        query = next(q for q in statements if "'time'" in q and "coverage NOT IN" in q)
        plan = list(self.a.db.execute("EXPLAIN QUERY PLAN " + query))
        self.assertTrue(
            any("INDEX by_incomplete_source" in row[3] for row in plan), plan
        )
        scan.put("chat", "file", "attachment", "File", coverage="text")
        self.assertEqual(self.a.status()["time"]["files_needing_extraction"], 0)

    def test_attachment_readable_and_unknown(self):
        def doc():
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                z.writestr("word/document.xml", "<doc><p><t>Course essay</t></p></doc>")
            return buf.getvalue()

        s = self.a.start("lms")
        attachment(s, "course", "file", "1", "brief.docx", "", doc)
        attachment(s, "course", "odd", "1", "opaque.xyz", "", lambda: b"??")
        s.finish()
        self.assertEqual(self.a.search("essay")[0]["kind"], "attachment")
        self.assertEqual(self.a.status()["lms"]["files_needing_extraction"], 1)
        self.assertTrue(s.cached("course", "file", "1"))
        self.assertFalse(s.cached("course", "odd", "1"))

    def test_recurrence_exception_and_cancellation(self):
        day = datetime.now(ZONE).date()

        def dt(i):
            return (day + timedelta(days=i)).strftime("%Y%m%d")

        raw = f"""BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Fixture//EN
BEGIN:VEVENT
UID:seminar
SUMMARY:Алгебра
DTSTART;VALUE=DATE:{dt(1)}
DTEND;VALUE=DATE:{dt(2)}
RRULE:FREQ=DAILY;COUNT=4
EXDATE;VALUE=DATE:{dt(2)}
END:VEVENT
BEGIN:VEVENT
UID:seminar
SUMMARY:Cancelled
DTSTART;VALUE=DATE:{dt(3)}
RECURRENCE-ID;VALUE=DATE:{dt(3)}
STATUS:CANCELLED
END:VEVENT
END:VCALENDAR"""
        s = self.a.start("yandex")
        yandex.parse(s, "cal", raw, "Calendar")
        s.complete("cal")
        s.finish()
        result = attention(self.a)["events"]
        self.assertEqual(
            [i["due"] for i in result], [str(day + timedelta(days=i)) for i in (1, 4)]
        )
        self.assertEqual(len(self.a.search("FREQ")), 1)
        self.assertIn("?date=", result[0]["url"])

    def test_telegram_links_and_proxy(self):
        from types import SimpleNamespace

        entity = SimpleNamespace(id=42, megagroup=True)
        url = telegram.message_link(entity, 9)
        self.assertEqual(
            safe_url(url + "?comment=22"), "https://t.me/c/42/9?comment=22"
        )
        from unittest.mock import patch

        with patch.object(telegram, "PROXY", "socks5h://127.0.0.1:10808"):
            c = telegram.client({"api_id": 123, "api_hash": "test"})
        self.assertIsNotNone(c)

    def test_clean_signed_urls_and_api_origin(self):
        text = render(
            {
                "file": "https://storage.example/file?a=private",
                "authorization": "Bearer xyz",
                "b": "ok",
            }
        )
        self.assertNotIn("private", text)
        self.assertNotIn("xyz", text)
        self.assertEqual(safe_url("https://t.me/+example"), "")
        with self.assertRaises(Problem):
            same_origin("https://time.cu.ru", "//different.example/private")
        with session() as http:
            self.assertFalse(http.trust_env)

    def test_normalization_keeps_the_allowed_targets_and_redacts_mixed_case_links(self):
        examples = [
            ("HTTPS://example.org/a?detail=discard", "https://example.org/a"),
            ("https://@example.org/path", "[private link]"),
            ("Authorization: Basic discard", "Authorization=[redacted]"),
            ("API Bеta\nBEARER discard", "API Bеta\nBEARER [redacted]"),
            (
                "Встреча https://calendar.yandex.ru/?date=2026-03-10",
                "Встреча https://calendar.yandex.ru/?date=2026-03-10",
            ),
            (
                "https://mail.yandex.ru/#message/123",
                "https://mail.yandex.ru/#message/123",
            ),
            ("Без ссылок · Exam: Monday", "Без ссылок · Exam: Monday"),
            ("access_token = discard", "access_token=[redacted]"),
            ("Authorization: Bearer discard", "Authorization=[redacted]"),
            ("HTTP://example.org/x", "[private link]"),
        ]
        for raw, expected in examples:
            with self.subTest(raw=raw):
                self.assertEqual(clean(raw), expected)
                self.assertEqual(clean(expected), expected)


class FakeApi:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.calls = []

    def json(self, path, **params):
        self.calls.append((path, params))
        return next(self.replies)


class SourcesTest(unittest.TestCase):
    def test_time_paginates_until_empty_and_switches_from_capped_delta(self):
        api = FakeApi(
            [
                {"posts": {str(i): {} for i in range(1000)}},
                {"order": ["5"], "posts": {"5": {}}},
                {"order": ["2"], "posts": {"2": {}}},
                {"order": [], "posts": {}},
            ]
        )
        out = list(time.history(api, "cid", "2"))
        self.assertEqual([list(rows) for rows, _ in out], [["5"], ["2"], []])
        self.assertEqual(api.calls[2][1]["before"], "5")
        self.assertTrue(all(full for _, full in out))

    def test_time_membership_discovery_handles_duplicates_and_archived_channels(self):
        live = {"id": "p", "type": "O", "name": "course"}
        dm = {"id": "d", "type": "D", "name": "user__other"}
        archived = {"id": "x", "type": "P", "name": "old-course", "delete_at": 1}
        api = FakeApi([[live, dm, archived, live]])
        self.assertEqual(time.discover(api, "user"), [live, dm])
        self.assertEqual(
            api.calls, [("/api/v4/users/user/channels", {"include_deleted": "true"})]
        )

    def test_time_rejects_malformed_or_conflicting_membership_before_reconciliation(
        self,
    ):
        live = {"id": "p", "type": "O", "name": "course"}
        for update in (
            {"id": " "},
            {"name": "\n"},
            {"delete_at": "0"},
            {"delete_at": False},
            {"delete_at": -1},
            {"delete_at": 1},
            {"type": "D"},
        ):
            api = FakeApi([[live, {**live, **update}]])
            with self.subTest(update=update), self.assertRaises(Problem):
                time.discover(api, "user")

    def test_lms_course_pagination_and_reported_gap(self):
        api = FakeApi(
            [
                {"items": [{"id": 1}], "paging": {"totalCount": 2}},
                {"items": [{"id": 2}], "paging": {"totalCount": 2}},
            ]
        )
        self.assertEqual([r["id"] for r in lms.listing(api, "/courses")], [1, 2])
        self.assertEqual(api.calls[1][1]["offset"], 1)
        api = FakeApi([[{"id": 1}], [{"id": 1}]])
        with self.assertRaisesRegex(Problem, "repeated"):
            list(lms.listing(api, "/courses", 1))
