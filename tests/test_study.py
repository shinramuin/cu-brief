import tempfile
import unittest
from contextlib import closing

from cu_brief.archive import Archive, Scan
from cu_brief import study


class StudyTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.a = Archive(folder.name)
        self.addCleanup(self.a.db.close)

    def test_promises_are_personal_and_local(self):
        s = Scan(self.a, "time")
        for key, body, who in [
            ("p", "Ок, пришлю файл вечером", "own"),
            ("q", "Когда я пришлю файл?", "own"),
            ("x", "Я пришлю завтра", ""),
            ("n", "Завтра не смогу, не пришлю файл", "own"),
            ("quote", "> Я пришлю файл\nСпасибо!", "own"),
        ]:
            s.put(
                "dm",
                key,
                "message",
                body,
                body,
                state=who,
                channel="DM",
                published="2026-12-01",
            )
        s.put(
            "dm",
            "reply",
            "reply",
            "Спасибо",
            "Спасибо",
            parent="p",
            published="2026-12-02",
        )
        s.put(
            "other",
            "other",
            "reply",
            "Вне чата",
            "Вне чата",
            parent="p",
            published="2026-12-02",
        )
        result = study.promises(self.a)
        self.assertEqual(len(result), 1)
        p = result[0]
        self.assertEqual([x["title"] for x in p["followups"]], ["Спасибо"])
        study.mark(self.a, "promise", p["id"], "", True)
        self.assertTrue(study.promises(self.a)[0]["done"])
        study.mark(self.a, "promise", p["id"], "", False)
        self.assertFalse(study.promises(self.a)[0]["done"])
        with self.assertRaises(ValueError):
            study.mark(self.a, "promise", p["id"] + 1, "", True)

    def test_local_preparation_and_official_state_are_independent(self):
        s = Scan(self.a, "lms")
        s.put(
            "task/4",
            "task",
            "assignment",
            "Кейс",
            "course: id: 8\nexercise: id: 10\nlongread: id: 1",
            state="backlog",
        )
        s.put(
            "course/8",
            "lesson/1/10",
            "material",
            "Кейс",
            "description: Загрузите презентацию в PDF.",
            channel="A",
        )
        with closing(
            self.a.db.execute("SELECT id FROM records WHERE kind='assignment'")
        ) as rows:
            rid = rows.fetchone()[0]
        check = study.checklist(self.a, rid)
        self.assertEqual(len(check["requirements"]), 1)
        req = check["requirements"][0]
        study.mark(self.a, "requirement", rid, req["key"], True)
        updated = study.checklist(self.a, rid)
        self.assertTrue(updated["requirements"][0]["done"])
        self.assertEqual(updated["state"], "backlog")
        self.assertNotEqual(req["source_id"], rid)
        with self.assertRaises(ValueError):
            study.mark(self.a, "requirement", rid, "invented", True)
