"""Possible requests are local evidence, never automatic obligations."""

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
from cu_brief.common import Problem
from cu_brief.message_review import review_messages


class ReviewMessagesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.env = patch.dict(os.environ, {"CU_BRIEF_HOME": tmp.name})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.a = Archive(tmp.name)
        self.addCleanup(self.a.db.close)
        self.at = datetime(2026, 12, 12, 22, 30, tzinfo=UTC)
        self.a.db.execute("INSERT INTO channels VALUES ('left',0)")

    def page(self, **args):
        return review_messages(self.a, at=self.at, **args)

    def test_limit_to_recent_visible_requests_and_order_by_actual_instant(self):
        s = self.a.start("time")
        for key, scope, stamp, state in [
            ("new", "chat", "2026-12-12T22:15:00Z", ""),
            ("older", "chat", "2026-12-13T00:00:00+03:00", ""),
            ("edge", "chat", self.at - timedelta(hours=24), ""),
            ("too_old", "chat", self.at - timedelta(hours=24, seconds=1), ""),
            ("hidden", "left", self.at, ""),
            ("mine", "chat", self.at, "own"),
            ("done", "chat", self.at, "completed"),
            ("failed", "chat", self.at, "failed"),
            ("future", "chat", self.at + timedelta(seconds=1), ""),
            ("no_date", "chat", "", ""),
        ]:
            s.put(
                scope, key, "reply", key, "Сдайте работу", state=state, published=stamp
            )
        s.put(
            "chat",
            "file",
            "attachment",
            "Notes.pdf",
            "Please submit",
            published=self.at,
        )
        s.put("chat", "hi", "message", "Hi", "Good morning", published=self.at)
        s.finish()
        page = self.page(hours=24, limit=2)
        self.assertEqual(page["total"], 3)
        self.assertEqual(page["next_offset"], 2)
        self.assertEqual([r["title"] for r in page["items"]], ["new", "older"])
        self.assertEqual(self.page(hours=24, offset=2)["items"][0]["title"], "edge")
        self.assertEqual(self.page(hours=72)["total"], 4)

    def test_cues_return_original_words_in_a_bounded_excerpt_and_source_health(self):
        s = self.a.start("mail")
        s.put(
            "folder",
            "a",
            "email",
            "Exam",
            "🌿 " * 390 + "Зарегистрируйтесь до пятницы. " + "tail " * 300,
            published=self.at,
        )
        s.put(
            "folder",
            "b",
            "email",
            "Please send the file",
            "See instructions",
            published=self.at,
        )
        s.finish()
        self.a.db.execute(
            "UPDATE runs SET success=? WHERE source='mail'", (self.at.isoformat(),)
        )
        s = self.a.start("lms")
        s.put("course", "c", "comment", "Comment", "Complete this", published=self.at)
        s.finish("interrupted")
        page = self.page(source="mail")
        self.assertEqual(page["total"], 2)
        self.assertEqual(page["sources"]["mail"]["freshness"], "fresh")
        self.assertEqual(page["sources"]["lms"]["result"], "failed")
        self.assertEqual(page["source_counts"]["lms"], 1)
        title, body = page["items"]
        self.assertEqual(title["match_field"], "title")
        self.assertEqual(title["cue"], "Please send")
        self.assertEqual(body["match_field"], "excerpt")
        self.assertEqual(body["cue"], "Зарегистрируйтесь")
        self.assertIn(body["cue"], body["excerpt"])
        self.assertLessEqual(len(body["excerpt"]), 320)
        self.assertNotIn("body", body)
        self.assertNotIn("scope", body)
        self.assertEqual(
            self.page(source="time")["sources"]["time"]["freshness"], "unavailable"
        )

    def test_cli_mcp_and_private_pipe_agree_and_invalid_filters_fail_closed(self):
        from cu_brief import agent, cli, local_reader

        s = self.a.start("time")
        s.put(
            "room",
            "a",
            "message",
            "Class",
            "Please send the form",
            published=datetime.now(UTC) - timedelta(minutes=30),
        )
        s.finish()
        args = [
            "review-messages",
            "--hours",
            "24",
            "--source",
            "time",
            "--offset",
            "0",
            "--limit",
            "15",
        ]
        output = io.StringIO()
        with (
            patch.object(sys, "argv", ["cu-brief", *args]),
            contextlib.redirect_stdout(output),
        ):
            self.assertEqual(cli.main(), 0)
        cli_page = json.loads(output.getvalue())
        self.assertEqual(cli_page["total"], 1)
        for actual in [
            local_reader._read(args),
            agent.review_messages(hours=24, source="time", limit=15),
        ]:
            for field in ("items", "next_offset", "total", "source_counts", "sources"):
                self.assertEqual(cli_page[field], actual[field])
        for bad in [
            {"hours": 0},
            {"hours": 337},
            {"hours": True},
            {"offset": -1},
            {"limit": 51},
            {"source": "handlog"},
            {"source": None},
        ]:
            with self.subTest(bad=bad), self.assertRaises(Problem):
                self.page(**bad)
        self.assertEqual(
            local_reader._reply(json.dumps([*args, "--other"]).encode()), b"!"
        )
        self.assertEqual(
            local_reader._reply(json.dumps([*args[:4], "../", *args[5:]]).encode()),
            b"!",
        )

    def test_legacy_dates_and_bounded_work_on_an_old_archive(self):
        self.a.db.execute("""WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<6000)
            INSERT INTO records SELECT i,'time','chat',cast(i as text),'message','Please register',
            '','', '', '', '', '2019-01-01T10:00:00Z','','','text','','' FROM n""")
        s = self.a.start("telegram")
        s.put(
            "course",
            "one",
            "message",
            "Lecture",
            "Please register",
            published="20261212T100000",
        )
        s.finish()
        ticks = []
        self.a.db.set_progress_handler(lambda: ticks.append(1) or 0, 1000)
        try:
            page = self.page()
        finally:
            self.a.db.set_progress_handler(None, 0)
        self.assertEqual(page["total"], 1)
        self.assertLess(len(ticks), 12)
        self.a.db.execute("DROP INDEX by_attention_exception")
        self.assertEqual(self.page(), page)

    def test_skip_envelope_metadata_and_calendar_noise_and_do_not_join_fields(self):
        s = self.a.start("mail")
        s.put(
            "folder",
            "a",
            "email",
            "Exam",
            "From: Submit Office\nDate: Tue\nMessage-ID: 1\nHello",
            published=self.at,
        )
        s.put("folder", "b", "email", "Please", "send it over", published=self.at)
        s.put(
            "folder",
            "c",
            "email",
            "Exam",
            "From: Doe\nDate: Tue\nMessage-ID: 1\nPlease send a file.\nBEGIN:VCALENDAR\nSUMMARY: Private",
            published=self.at,
        )
        s.put(
            "folder",
            "d",
            "email",
            "Exam",
            "Hello\nBEGIN:VCALENDAR\nDESCRIPTION: register",
            published=self.at,
        )
        s.finish()
        s = self.a.start("time")
        s.put(
            "chat",
            "e",
            "message",
            "Exam",
            "hey\nmetadata: files: name: submit.doc",
            published=self.at,
        )
        s.finish()
        page = self.page()
        self.assertEqual(page["total"], 1)
        self.assertEqual(page["items"][0]["excerpt"], "Please send a file.")

    def test_next_change_accounts_for_earliest_match_even_on_another_page(self):
        s = self.a.start("time")
        for i in [3, 20, 5]:
            s.put(
                "course",
                str(i),
                "message",
                str(i),
                "Please send",
                published=self.at - timedelta(hours=i),
            )
        s.finish()
        self.a.db.execute(
            "UPDATE runs SET success=? WHERE source='time'", (self.at.isoformat(),)
        )
        page = self.page(hours=24, limit=1)
        self.assertEqual(page["items"][0]["title"], "3")
        self.assertEqual(
            datetime.fromisoformat(page["next_change_at"]), self.at + timedelta(hours=4)
        )
        self.assertEqual(
            self.page(hours=24, source="mail")["next_change_at"], page["next_change_at"]
        )

    def test_timetable_ranges_are_not_due_dates_and_a_later_request_still_counts(self):
        from cu_brief.attention import attention

        s = self.a.start("mail")
        cases = [
            ("Лекция с 10:00 до 11:30", "Начнётся через 20 минут", None),
            ("Урок С 9:00 до 12:00", "Встреча с 10:00 (МСК) до 11:00", None),
            (
                "Семинар с 10:00 до 11:30",
                "Встреча с 10:00 до 11:30. Сдайте работу до 21:00.",
                "Сдайте",
            ),
            ("Оценки", "За задание можно получить до 10 баллов", None),
            ("Скидки", "До 80% на весь ассортимент", None),
            ("Срок", "Ответ жду до 09:30 завтра", "до 09:30"),
            ("Форма", "Пройдите опрос до конца недели", "Пройдите"),
            ("Кейс 3", "Прикрепите ссылку на ноутбук", "Прикрепите"),
            ("Study plan", "The assignment has been submitted and uploaded.", None),
            (
                "Встреча с 10:00 до 11:30",
                "Please confirm your participation.",
                "Please confirm",
            ),
            ("Защита", "Запишитесь на защиту до 14 декабря.", "Запишитесь"),
            ("Workshop", "Please hand in a printed copy.", "hand in"),
        ]
        for i, (title, body, cue) in enumerate(cases):
            s.put("in", str(i), "email", title, body, published=self.at)
        s.finish()
        page = self.page()
        self.assertCountEqual(
            [row["cue"] for row in page["items"]], [c for _, _, c in cases if c]
        )
        self.assertCountEqual(
            [x["id"] for x in attention(self.a, at=self.at)["messages to check"]],
            [x["id"] for x in page["items"]],
        )
