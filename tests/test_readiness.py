import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cu_brief import study
from cu_brief.archive import Archive, Scan


class ReadinessTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.archive = Archive(self.root / "archive")
        self.addCleanup(self.archive.db.close)
        self.lms = Scan(self.archive, "lms")
        self.lms.put(
            "task/12",
            "task",
            "assignment",
            "Кейс 3. Проходной порог",
            "course: id: 8\nexercise: id: 9\nlongread: id: 2",
            state="backlog",
        )
        self.rid = self.archive.db.execute("SELECT id FROM records").fetchone()[0]

    def test_course_thread_brief_drives_preparation(self):
        self.lms.put(
            "course/8",
            "details",
            "course information",
            "Курс",
            "timeChannelUrl: https://time.cu.ru/cu/channels/red-stat",
        )
        t = Scan(self.archive, "time")
        for scope, channel, title in [
            ("a", "Other", "Проходной порог"),
            ("b", "Red-Stat", "Проходной порог"),
            ("b", "Red-Stat", "Введение"),
        ]:
            t.put(
                scope,
                scope + title,
                "attachment",
                "Неделя_12_Кейс.pdf",
                "«"
                + title
                + "»\nЧто сдавать\nПрезентацию вформате .pdf.\nСсылку сдоступом начтение документа\nвGoogleColab срасчётами.\nФайл вформате .ipynbскопией документа\nGoogle Colab.\nКогда сдавать\nСроки смотри в LMS.",
                channel=channel,
            )
        files = self.root / "coursework"
        files.mkdir()
        (files / "Проходной порог.ipynb").write_text("{}")
        with patch.dict(os.environ, CU_COURSEWORK_HOME=str(files)):
            r = study.checklist(self.archive, self.rid)
        self.assertEqual(len(r["requirements"]), 3)
        self.assertEqual(len({x["source_id"] for x in r["requirements"]}), 1)
        self.assertEqual(r["official"]["submission_status"], "unconfirmed")
        self.assertEqual(
            [x["format"] for x in r["requirements"]], ["pdf", "readable_link", "ipynb"]
        )
        self.assertEqual(r["requirements"][2]["candidates"], ["Проходной порог.ipynb"])
        self.assertFalse(any(x["done"] for x in r["requirements"]))
        self.assertEqual(
            self.archive.read(r["requirements"][0]["source_id"])["channel"], "Red-Stat"
        )

    def test_alternatives_and_feedback(self):
        self.lms.put(
            "course/8",
            "lesson/2/9",
            "material",
            "Работа",
            "description: Как загрузить работу:\nВариант 1: Напиши решение от руки и загрузи PDF.\nВариант 2: Напиши в TeX и загрузи PDF.",
        )
        self.lms.put(
            "task/12",
            "comment/1",
            "comment",
            "Отзыв",
            "content: Проверила твоё дз, разбалловку прикрепила.",
        )
        req = study.checklist(self.archive, self.rid)["requirements"]
        self.assertEqual(len(req), 1)
        self.assertIn("Вариант 2", req[0]["text"])
