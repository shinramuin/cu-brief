import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from cu_brief import cli, standing
from cu_brief.archive import Archive


class ScorebookTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = Archive(tmp.name)
        self.addCleanup(self.archive.db.close)
        self.db = self.archive.db
        self.scan = self.archive.start("lms")

    def add(self, course_id, detail, settings="", *, checked=""):
        scope = f"course/{course_id}"
        write = self.scan.put
        write(scope, scope, "course", f"Course {course_id}")
        if detail:
            write(
                scope,
                "details/student-performance",
                "course information",
                "Grades",
                detail,
                version=checked,
            )
        if settings:
            write(
                scope,
                "details/activities",
                "course information",
                "Rules",
                settings,
                version=checked,
            )

    def test_read_only_pre_upgrade_archive_does_not_need_a_schema_write(self):
        self.add(12, "tasks: \nblockers: \ntotal: 1")
        self.db.execute("DROP TABLE IF EXISTS lms_score_gaps")
        old = Archive(self.archive.folder, readonly=True)
        self.addCleanup(old.db.close)
        (row,) = standing.scorebook(old)["courses"]
        self.assertEqual(row["total"], 1)
        self.assertIsNone(row["check_issue"])

    def test_old_overview_scope_is_used_until_a_canonical_overview_arrives(self):
        self.add(12, "")

        def overview(scope, total):
            self.scan.put(
                scope,
                "/performance/student",
                "student information",
                "",
                f"courses: id: 12\ntotal: {total}",
            )

        overview("old", 4)
        self.assertEqual(standing.course(self.archive, 12)["total"], 4)
        overview("/performance/student", 5)
        self.assertEqual(standing.course(self.archive, 12)["total"], 5)

    def test_explicit_flags_and_zero_are_distinct_from_unknown(self):
        self.scan.put(
            "student",
            "/performance/student",
            "student information",
            "",
            "courses: id: 11\ntotal: 1\ncourseStudentsStatus: listener\nactivitiesBlockerTriggered: True",
        )
        self.add(
            11,
            "tasks: \nblockers: \ntotal: 0\nactivitiesBlockerTriggered: False\ncourseBlockerTriggered: True\nblockerEnabled: True\nblockerScore: 4",
            checked="scores:2026-03-19T13:00:00+00:00",
        )
        self.add(12, "")
        marked, empty = standing.scorebook(self.archive)["courses"]
        self.assertEqual(marked["total"], 0)
        self.assertIs(marked["activities_blocked"], False)
        self.assertIs(marked["course_blocked"], True)
        self.assertEqual(marked["enrollment"], "listener")
        self.assertEqual(marked["checked_at"], "2026-03-19T13:00:00+00:00")
        self.assertEqual(
            marked["summary_sources"]["total"], marked["sources"]["performance"]
        )
        self.assertEqual(
            marked["total"], standing.courses(self.archive)["courses"][0]["total"]
        )
        for field in (
            "total",
            "activities_blocked",
            "course_blocked",
            "checked_at",
            "official_blockers",
        ):
            self.assertIsNone(empty[field], field)

    def test_personal_scores_survive_missing_activity_settings_and_duplicate_rows(self):
        body = "id: 300\nactivity: id: 7\nstate: evaluated\nscore: 2\nmaxScore: 5\nnormalizedScore: 4"
        self.add(
            42,
            "tasks: "
            + body
            + "\n"
            + body
            + "\nid: 301\nstate: backlog\nblockers: activityId: 7\nactivityName: Семинары\naverageScoreThreshold: 5\nactivitiesBlockerTriggered: True",
        )
        self.scan.put("task/300", "task", "assignment", "Final essay")
        item = standing.scorebook(self.archive)["courses"][0]
        self.assertEqual(item["official_blockers"][0]["average_threshold"], 5)
        self.assertEqual([x["task_id"] for x in item["other_assessments"]], [300, 301])
        a, b = item["other_assessments"]
        self.assertEqual(
            (a["title"], a["score"], a["max_score"]), ("Final essay", 2, 5)
        )
        self.assertEqual(a["normalized_score"], 4)
        self.assertIsNone(b["score"])
        self.assertIsNone(b["record_id"])
        self.assertEqual(b["source_id"], item["sources"]["performance"])

    def test_one_snapshot_uses_bounded_selects_and_retains_sources(self):
        rules = "exercisesCount: 8\nid: 7\nname: Семинары\nweight: 0.25\nmaxExercisesCount: 8\natLeastScoreBlocker: count: 2\nthreshold: 3.5"
        hand = self.archive.start("handlog")
        for i in range(1, 21):
            url = f"/space/s/article/a-{i}"
            hand.put(
                "handbook",
                url,
                "handbook article",
                "",
                "Блокеры\nЧтобы сдать курс, нужно набрать не менее 3,5 баллов.\nФормат пересдач и дорешек",
            )
            self.scan.put(
                f"course/{i}",
                "details",
                "course information",
                "",
                "syllabusUrl: https://note.cu.ru" + url,
            )
            tasks = []
            for j in range(8):
                tid = i * 100 + j
                self.scan.put(f"task/{tid}", "task", "assignment", f"Задание {tid}")
                tasks.append(
                    f"id: {tid}\nactivity: id: 7\nstate: evaluated\nscore: 1\nmaxScore: 2\nnormalizedScore: 5"
                )
            self.add(
                i, "tasks: " + "\n".join(tasks) + "\nblockers: \ntotal: 3.5", rules
            )
        traced = []
        self.db.set_trace_callback(lambda s: traced.append(s.lstrip().split()[0]))
        try:
            book = standing.scorebook(self.archive)
        finally:
            self.db.set_trace_callback(None)
        self.assertLessEqual(len(traced), 8, traced[:10])
        self.assertEqual(len(book["courses"]), 20)
        for row in book["courses"]:
            self.assertEqual(row["pass_threshold"], 3.5)
            self.assertIsInstance(row["sources"]["syllabus"], int)
            self.assertEqual(row["syllabus_path"], f"/space/s/article/a-{row['id']}")
            (seminars,) = row["activities"]
            self.assertEqual(len(seminars["assessments"]), 8)
            self.assertEqual(seminars["requirements"][0]["achieved"], 8)
            self.assertEqual(row["other_assessments"], [])
            self.assertTrue(all(x["record_id"] for x in seminars["assessments"]))
        self.assertNotIn("syllabus_rules", book["courses"][0])
        self.assertIn("syllabus_rules", standing.course(self.archive, 1))

    def test_scores_cli_is_read_only_and_returns_only_requested_course(self):
        self.add(1, "tasks: \nblockers: \ntotal: 1")
        self.add(2, "tasks: \nblockers: \ntotal: 3,5")
        before = self.db.total_changes
        out = io.StringIO()
        with (
            patch.dict(os.environ, CU_BRIEF_HOME=str(self.archive.folder)),
            patch("sys.argv", ["cu-brief", "scores", "--course", "2"]),
            redirect_stdout(out),
        ):
            self.assertEqual(cli.main(), 0)
        (row,) = json.loads(out.getvalue())["courses"]
        self.assertEqual((row["id"], row["total"]), (2, 3.5))
        self.assertEqual(before, self.db.total_changes)
        self.assertEqual(standing.scorebook(self.archive, 999)["courses"], [])

    def test_damaged_fields_cannot_break_all_courses_or_emit_invalid_json(self):
        self.add(
            1,
            "tasks: id: ²\nstate: failed\nactivity: id: 1\nblockers: \ntotal: "
            + "7" * 800,
        )
        self.add(2, "tasks: \nblockers: \ntotal: 0")
        self.scan.put(
            "course/1", "details", "course information", "", "syllabusUrl: http://["
        )
        book = standing.scorebook(self.archive)
        self.assertIsNone(book["courses"][0]["total"])
        self.assertEqual(book["courses"][1]["total"], 0)
        json.dumps(book, allow_nan=False)
