import tempfile
import unittest

from cu_brief.archive import Archive
from cu_brief.standing import course, courses


class StandingTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.archive = Archive(folder.name)
        self.addCleanup(self.archive.db.close)
        self.scan = self.archive.start("lms")
        self.scope = "course/12"
        self.scan.put(
            self.scope,
            self.scope,
            "course",
            "Statistics",
            "syllabusUrl: https://note.cu.ru/space/s/article/a",
        )
        self.scan.put("course/13", "course/13", "course", "Statistics advanced")

    def test_missing_data_is_unknown(self):
        details = course(self.archive, 13)
        self.assertIsNone(details["total"])
        self.assertIsNone(details["pass_threshold"])
        self.assertTrue(details["gaps"])
        self.assertEqual(len(courses(self.archive)["courses"]), 2)
        self.assertIsNone(course(self.archive, "course/14"))

    def test_graded_personal_tasks_match_activities_and_exact_syllabus(self):
        self.scan.put(
            "student",
            "/performance/student",
            "student information",
            "",
            "courses: id: 12\ntotal: 1\nactivitiesBlockerTriggered: True\nid: 13\ntotal: 0",
        )
        self.scan.put(
            self.scope,
            "details/activities",
            "course information",
            "",
            "exercisesCount: 6\nid: 9\nname: Cases\nweight: 0.2\nmaxExercisesCount: 3\natLeastScoreBlocker: count: 1\nthreshold: 3.5\n"
            "exercisesCount: 0\nid: 10\nname: Exam\nweight: 0.3\nmaxExercisesCount: 1\naverageScoreThreshold: 3.5",
        )
        self.scan.put(
            self.scope,
            "details/student-performance",
            "course information",
            "",
            "tasks: id: 1\nstate: evaluated\nscore: 2\nnormalizedScore: 4\nactivity: id: 9\n"
            "id: 2\nstate: backlog\nactivity: id: 9\nblockers: \ntotal: 1",
        )
        self.archive.start("handlog").put(
            "handbook",
            "/space/s/article/a",
            "article",
            "Different title",
            "Блокеры\nЧтобы сдать курс, тебе нужно набрать не менее 3,5 балла по формуле и выполнить условия:\n1 кейс на 3,5 и выше.\nФормат пересдач и дорешек",
        )
        details = course(self.archive, "course/12")
        self.assertEqual(details["total"], 1)
        self.assertTrue(details["activities_blocked"])
        self.assertEqual(details["pass_threshold"], 3.5)
        cases, exam = details["activities"]
        self.assertEqual(cases["graded"], 1)
        self.assertEqual(cases["expected"], 3)
        self.assertEqual(cases["average"], 4)
        self.assertEqual(cases["requirements"][0]["status"], "met")
        self.assertEqual(exam["requirements"][0]["status"], "unknown")
        self.assertIn("syllabus", details["sources"])

    def test_english_syllabus_and_conditional_thresholds(self):
        handbook = self.archive.start("handlog")
        key = "/space/s/article/a"
        handbook.put(
            "handbook",
            key,
            "article",
            "",
            "Completion Requirements\nTo pass the course, you must achieve a total score of at least 3.5 and pass the exam.\nResubmission Policy\nOther information",
        )
        result = course(self.archive, 12)
        self.assertEqual(result["pass_threshold"], 3.5)
        self.assertEqual(len(result["syllabus_rules"]), 1)
        handbook.put(
            "handbook",
            key,
            "article",
            "",
            "Система оценивания и блокеры\nЗависит от группы здоровья\nГруппа I\nБлокеры\nПосетить 10 тренировок.\nГруппа III\nБлокеры\nнабрать не менее 3,5 балла по формуле\nФормат пересдач и дорешек",
        )
        result = course(self.archive, 12)
        self.assertIsNone(result["pass_threshold"])
        self.assertIn("Группа I", result["syllabus_rules"])

    def test_explicit_blockers_survive_missing_tasks_and_settings(self):
        self.scan.put(
            self.scope,
            "details/student-performance",
            "course information",
            "",
            "tasks: \nblockers: activityId: 31\nactivityName: Контрольная\natLeastScoreBlocker: count: 2\nthreshold: 3.5\nactivityId: 32\nactivityName: Exam\naverageScoreThreshold: 4\ntotal: 1\nblockerEnabled: False\ncourseBlockerTriggered: False\nactivitiesBlockerTriggered: True\nblockerScore: 3.5",
        )
        result = course(self.archive, 12)
        self.assertTrue(result["activities_blocked"])
        self.assertFalse(result["course_blocked"])
        self.assertFalse(result["blocker_enabled"])
        self.assertEqual(result["blocker_score"], 3.5)
        first, second = result["official_blockers"]
        self.assertEqual(
            (first["activity_id"], first["threshold"], first["needed"]), (31, 3.5, 2)
        )
        self.assertEqual(second["average_threshold"], 4)
        self.assertEqual(second["record_id"], result["sources"]["performance"])
        self.assertIsNone(course(self.archive, 13)["official_blockers"])

    def test_pass_formula_without_pronoun_and_recovery_evidence(self):
        self.archive.start("handlog").put(
            "h",
            "/space/s/article/a",
            "article",
            "",
            "Блокеры\nЧтобы сдать курс, нужно набрать не менее 3,5 баллов по формуле и выполнить условие: экзамен на 4 и выше.\nФормат пересдач и дорешек\nПересдача — это возможность закрыть курс, если остались невыполненные блокеры.\nПолитика ИИ",
        )
        details = course(self.archive, 12)
        self.assertEqual(details["pass_threshold"], 3.5)
        self.assertEqual(
            details["recovery_guidance"][0]["record_id"], details["sources"]["syllabus"]
        )

    def test_personal_assessments_show_raw_scale_and_do_not_double_count_components(
        self,
    ):
        for task_id, name in [(100, "КР 2"), (101, "КР 2, тест")]:
            self.scan.put(f"task/{task_id}", "task", "assignment", name)
        self.scan.put(
            self.scope,
            "details/activities",
            "course information",
            "",
            "exercisesCount: 2\nid: 9\nname: Контрольная\nweight: 0.3\nmaxExercisesCount: 2\natLeastScoreBlocker: count: 2\nthreshold: 3.5\nexercisesCount: 1\nid: 10\nname: Компонент\nweight: 0\nmaxExercisesCount: 1",
        )
        task = "id: 100\nstate: failed\nscore: 0\nnormalizedScore: 0\nexerciseId: 55\nmaxScore: 10\nactivity: id: 9"
        self.scan.put(
            self.scope,
            "details/student-performance",
            "course information",
            "",
            "tasks: "
            + task
            + "\n"
            + task
            + "\nid: 101\nstate: evaluated\nscore: 0.5\nnormalizedScore: 2\nexerciseId: 56\nmaxScore: 2.5\nactivity: id: 10\nblockers: activityId: 9\nactivityName: Контрольная\natLeastScoreBlocker: count: 2\nthreshold: 3.5\nactivitiesBlockerTriggered: True",
        )
        result = course(self.archive, 12)
        weighted, component = result["activities"]
        self.assertEqual(len(weighted["assessments"]), 1)
        personal = weighted["assessments"][0]
        self.assertEqual(
            (personal["title"], personal["score"], personal["max_score"]),
            ("КР 2", 0, 10),
        )
        self.assertEqual(weighted["weight_scope"], "activity")
        self.assertEqual(component["assessments"][0]["max_score"], 2.5)
        step = result["next_steps"][0]
        self.assertEqual(step["activity_id"], 9)
        self.assertIn(personal["record_id"], step["record_ids"])
        self.assertIsNone(step["personal_eligibility"])
        self.assertIsNone(step["personal_retake_date"])
