import tempfile
import unittest

from cu_brief.archive import Archive, Scan
from cu_brief.promises import promise_evidence, promise_text, promises


class PromiseTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.archive = Archive(d.name)
        self.addCleanup(self.archive.db.close)
        self.scan = Scan(self.archive, "time")

    def record(
        self,
        key,
        text,
        *,
        scope="convo",
        parent="",
        kind="message",
        channel="DM · Студент",
        own=False,
        day=10,
    ):
        self.scan.put(
            scope,
            key,
            kind,
            text,
            text,
            parent=parent,
            channel=channel,
            state="own" if own else "",
            published=f"2026-10-{day:02d}T12:00:00+00:00" if day else "",
        )
        return self.archive.db.execute(
            "SELECT id FROM records WHERE scope=? AND key=?", (scope, key)
        ).fetchone()[0]

    def test_explicit_cues_and_exclusions(self):
        for text in [
            "Хорошо, спасибо, донесу сегодня.",
            "Вечером прикреплю документ.",
            "I'll bring the form.",
            "Хорошо. Завтра подойду.",
        ]:
            self.assertIsNotNone(promise_text({"body": text}))
        for text in [
            "Он написал: «донесу завтра».",
            "Когда я донесу файл?",
            "> Я донесу файл",
            "Если получится, зайду.",
            "Я не донесу.",
            "Я думал, что отправлю файл.",
            "Может быть, схожу.",
            "Проверил письмо.\nmetadata: завтра отправлю",
            "```\nпришлю файл\n```",
        ]:
            self.assertIsNone(promise_text({"body": text}))

    def test_nearby_dm_context_includes_files_with_no_timestamp(self):
        prior = self.record("question", "Документ нужен")
        pledge = self.record("pledge", "Донесу сегодня.", own=True)
        later = self.record("later", "Прикрепил справку")
        file_id = self.record(
            "later/file", "Справка.pdf", kind="attachment", parent="later", day=None
        )
        self.record("muchlater", "С наступающим", day=20)
        self.record("unrelated_reply", "Другая ветка", kind="reply", parent="earlier")
        self.record("other", "Лишнее", scope="other")
        self.record("notmine", "Вышлю файл")
        items = promises(self.archive, lambda a, r: set())
        self.assertEqual([x["id"] for x in items], [pledge])
        self.assertFalse(items[0]["done"])
        self.assertEqual(items[0]["context_type"], "nearby_dm")
        ids = [x["id"] for x in items[0]["followups"]]
        self.assertEqual(ids[:3], [prior, later, file_id])
        self.assertEqual(items[0]["followups"][2]["post_id"], later)
        self.assertEqual(items[0]["followups_total"], 4)

    def test_thread_pages_all_replies_and_their_attachments(self):
        root = self.record("p", "Обсудим", channel="Курс")
        pledge = self.record(
            "pledge",
            "Пришлю ссылку.",
            parent="p",
            kind="reply",
            channel="Курс",
            own=True,
        )
        replies = [
            self.record(str(i), f"Ответ {i}", kind="reply", parent="p", channel="Курс")
            for i in range(13)
        ]
        f = self.record("f", "файл", kind="attachment", parent="12", day=None)
        self.record("unrelated", "Соседняя тема", channel="Курс")
        items = promises(self.archive, lambda a, r: {"promise"})
        self.assertTrue(items[0]["done"])
        self.assertEqual(items[0]["context_type"], "thread")
        self.assertEqual(len(items[0]["followups"]), 8)
        self.assertEqual(items[0]["followups_total"], 15)
        all_ids = [
            x["id"]
            for offset in range(0, 15, 4)
            for x in promise_evidence(self.archive, pledge, offset=offset, limit=4)[
                "items"
            ]
        ]
        self.assertEqual(all_ids, [root, *replies, f])
        with self.assertRaises(ValueError):
            promise_evidence(self.archive, root)
