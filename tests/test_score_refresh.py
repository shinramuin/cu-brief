"""A narrow check may refresh course scores without touching the rest of LMS."""

import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from cu_brief import cli, jobs, standing
from cu_brief.archive import Archive
from cu_brief.common import Problem, SessionExpired
from cu_brief.sources import lms


class ScoreRefreshTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.archive = Archive(temp.name)
        self.addCleanup(self.archive.db.close)
        self.db = self.archive.db
        self.paths = []
        self.events = []
        self.clients = []
        self.threads = {}
        self.overlap = None
        self.during_read = []
        self.feed = {"/performance/student": {"courses": []}}
        seed = self.archive.start("lms")
        for i in [3, 5]:
            scope = f"course/{i}"
            seed.put(scope, scope, "course", f"Course {i}")
            seed.put(
                scope,
                "details/student-performance",
                "course information",
                "Scores",
                "tasks: id: 90\nstate: failed\nactivity: id: 2\nblockers: \ntotal: 1",
            )
            seed.put(
                scope,
                "details/activities",
                "course information",
                "Activities",
                "exercisesCount: 1\nname: Old\nid: 2",
            )
            self.feed["/performance/student"]["courses"].append(
                {"id": i, "total": 4, "courseStudentsStatus": "required"}
            )
            self.feed[f"/courses/{i}/student-performance"] = {
                "tasks": [
                    {
                        "id": i + 90,
                        "state": "evaluated",
                        "score": 0,
                        "maxScore": 5,
                        "normalizedScore": 0,
                        "activity": {"id": 2},
                    }
                ],
                "blockers": [
                    {
                        "activityId": 2,
                        "activityName": "Test",
                        "averageScoreThreshold": 4,
                    }
                ],
                "total": 4,
                "courseBlockerTriggered": False,
                "activitiesBlockerTriggered": True,
            }
            self.feed[f"/courses/{i}/activities"] = [
                {
                    "exercisesCount": 1,
                    "id": 2,
                    "name": "Test",
                    "weight": 0.2,
                    "maxExercisesCount": 1,
                }
            ]
        seed.put(
            "task/93", "task", "assignment", "Important", "state: evaluated\nscore: 2"
        )
        seed.put("course/3", "attachment/1", "attachment", "Owned", "Original")
        seed.finish()
        self.db.execute("INSERT INTO issues VALUES('lms','other','unrelated')")
        self.enterContext(patch.object(lms, "Api", side_effect=self.client))
        self.creds = self.enterContext(
            patch.object(jobs, "credentials", return_value={"base": "https://my.cu.ru"})
        )

    def client(self, base, credentials):
        api = Mock(base=base)
        self.clients.append(api)

        def get(path):
            path = path.removeprefix(lms.ROOT)
            self.paths.append(path)
            self.threads.setdefault(api, set()).add(threading.get_ident())
            if threading.current_thread() is threading.main_thread():
                self.during_read.append(self.db.in_transaction)
            if self.overlap and path.startswith("/courses/"):
                self.overlap.wait(timeout=3)
            response = self.feed[path]
            if isinstance(response, Exception):
                raise response
            return response

        api.json.side_effect = get
        return api

    def snapshot(self):
        return [
            tuple(row)
            for row in self.db.execute(
                "SELECT id,scope,key,title,body,seen,version FROM records ORDER BY id"
            )
        ]

    def check(self):
        self.events.clear()
        with contextlib.redirect_stderr(io.StringIO()):
            return jobs.check_scores(self.archive, self.events.append)

    def test_only_reads_scores_and_keeps_job_history_and_task_rows(self):
        self.overlap = threading.Barrier(2)
        old = self.snapshot()
        runs = list(self.db.execute("SELECT * FROM runs"))
        self.assertTrue(self.check())
        self.assertCountEqual(self.paths, self.feed)
        self.assertEqual(len(self.clients), 2)
        self.assertEqual(len(set.union(*self.threads.values())), 2)
        self.assertFalse(any(self.during_read))
        for c in self.clients:
            self.assertEqual(len(self.threads[c]), 1)
            c.http.close.assert_called_once()
        self.assertEqual(runs, list(self.db.execute("SELECT * FROM runs")))
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM issues").fetchone()[0], 1
        )
        new = self.snapshot()
        self.assertEqual([x[:3] for x in old], [x[:3] for x in new[: len(old)]])
        self.assertTrue(all(x in new for x in old if not x[2].startswith("details/")))
        a, b = standing.scorebook(self.archive)["courses"]
        self.assertEqual(a["total"], 4)
        self.assertEqual(a["activities"][0]["assessments"][0]["score"], 0)
        self.assertTrue(a["activities_blocked"])
        self.assertTrue(a["checked_at"])
        self.assertIsNotNone(b["checked_at"])
        self.assertEqual(self.events[-1]["stage"], "done")
        self.assertEqual(self.events[-1]["records"], 2)
        self.assertIn(
            {"unit": "courses", "processed": 2, "total": 2},
            [x.get("work") for x in self.events],
        )
        self.assertNotIn("Important", json.dumps(self.events))
        self.assertTrue(self.check())
        self.assertEqual(len(new), len(self.snapshot()))

    def test_incomplete_pairs_preserve_old_course_while_other_courses_update(self):
        for endpoint, payload in [
            ("student-performance", {"tasks": [], "blockers": [], "total": 2}),
            ("student-performance", {"tasks": [{"id": 1}], "blockers": [], "total": 2}),
            (
                "student-performance",
                {
                    "tasks": [{"id": 91, "state": "failed"}],
                    "blockers": [],
                    "total": float("inf"),
                },
            ),
            (
                "student-performance",
                {
                    "courseId": 4,
                    "tasks": [{"id": 1, "state": "evaluated"}],
                    "blockers": [],
                    "total": 4,
                },
            ),
            ("activities", []),
            ("activities", [None]),
            ("activities", Problem("temporary")),
        ]:
            with self.subTest(path=endpoint, payload=payload):
                key = f"/courses/5/{endpoint}"
                save = self.feed[key]
                self.feed[key] = payload
                old = self.snapshot()
                self.assertFalse(self.check())
                self.assertEqual(self.events[-1]["stage"], "partial")
                self.assertEqual(self.events[-1]["records"], 1)
                new = self.snapshot()
                self.assertTrue(all(x in new for x in old if x[1] == "course/5"))
                self.assertFalse(any(x[1] == "/performance/student" for x in new))
                a, b = standing.scorebook(self.archive)["courses"]
                self.assertEqual((a["total"], b["total"]), (4, 1))
                self.assertIsNone(b["checked_at"])
                self.assertIsNone(a["check_issue"])
                self.assertEqual(b["check_issue"], "unavailable")
                self.feed[key] = save
        self.assertTrue(self.check())
        self.assertIsNone(standing.course(self.archive, 5)["check_issue"])

    def test_expired_session_even_on_background_client_aborts_before_publishing(self):
        old = self.snapshot()
        self.feed["/courses/5/activities"] = SessionExpired("reauthenticate")
        self.assertFalse(self.check())
        self.assertEqual(self.events[-1]["stage"], "failed")
        self.assertTrue(self.events[-1]["sign_in_required"])
        self.assertEqual(self.snapshot(), old)

    def test_unknown_overview_never_invents_or_deletes_courses(self):
        old = self.snapshot()
        self.feed["/performance/student"] = {"courses": [{"id": 99, "total": 1}]}
        self.assertFalse(self.check())
        self.assertEqual(self.paths, ["/performance/student"])
        self.assertEqual(self.snapshot(), old)
        self.assertFalse(self.events[-1].get("sign_in_required"))

    def test_corrupt_or_duplicate_overview_causes_no_writes(self):
        old = self.snapshot()
        for overview in (
            None,
            {},
            {"courses": []},
            {"courses": [{"id": 3}, {"id": 3}]},
            {"courses": [{"id": "../5"}]},
        ):
            self.feed["/performance/student"] = overview
            self.assertFalse(self.check())
            self.assertEqual(self.events[-1]["stage"], "failed")
            self.assertEqual(self.snapshot(), old)

    def test_source_busy_no_web_requests_or_retry(self):
        with jobs.maintenance(self.archive, "lms") as ok:
            self.assertTrue(ok)
            self.assertFalse(self.check())
        self.creds.assert_not_called()
        self.assertEqual(self.events[-1]["stage"], "busy")
        self.assertEqual(self.paths, [])

    def collect(self, *, new_only):
        self.feed.update(
            {
                "/courses/3": {"id": 3},
                "/courses/3/overview": {"themes": []},
                "/courses/3/exercises": [],
            }
        )
        self.paths.clear()
        scan = self.archive.start("lms", new_only=new_only)
        api = self.client("https://my.cu.ru", {})
        try:
            lms.collect_course(scan, api, {"id": 3, "name": "Course 3"}, {})
        finally:
            api.http.close()
        return scan.finish()

    def test_full_import_cannot_publish_half_of_a_course_gradebook(self):
        old = self.snapshot()
        self.feed["/courses/3/activities"] = {}
        self.assertFalse(self.collect(new_only=False))
        after = self.snapshot()
        for row in old:
            if row[1] == "course/3" and row[2].startswith("details/"):
                self.assertIn(row, after)

    def test_full_then_append_keeps_true_check_time_and_all_source_fields(self):
        self.assertTrue(self.collect(new_only=False))
        before = standing.course(self.archive, 3)
        self.assertEqual(before["total"], 4)
        self.assertTrue(before["checked_at"])
        self.feed["/courses/3/student-performance"]["total"] = 9
        self.assertTrue(self.collect(new_only=True))
        self.assertEqual(self.paths, ["/courses/3/overview"])
        after = standing.course(self.archive, 3)
        self.assertEqual(before, after)

    def test_sparse_archive_keeps_old_overview_when_current_course_set_changes(self):
        self.feed["/performance/student"]["courses"].pop()
        self.assertFalse(self.check())
        self.assertEqual(self.events[-1]["stage"], "partial")
        self.assertNotIn("/courses/5/activities", self.paths)
        active, past = standing.scorebook(self.archive)["courses"]
        self.assertEqual(active["total"], 4)
        self.assertEqual(past["total"], 1)
        self.assertIsNone(past["checked_at"])
        self.assertEqual(past["check_issue"], "not_listed")

    def test_subsequent_full_course_check_clears_an_earlier_targeted_gap(self):
        self.feed["/performance/student"]["courses"].pop(0)
        self.assertFalse(self.check())
        self.assertEqual(standing.course(self.archive, 3)["check_issue"], "not_listed")
        self.assertTrue(self.collect(new_only=True))
        self.assertEqual(standing.course(self.archive, 3)["check_issue"], "not_listed")
        self.assertTrue(self.collect(new_only=False))
        self.assertIsNone(standing.course(self.archive, 3)["check_issue"])

    def test_order_of_source_fields_does_not_change_ids_or_result_ownership(self):
        self.feed["/courses/3/student-performance"] = {
            "total": 0,
            "blockers": [],
            "tasks": [
                {
                    "state": "evaluated",
                    "score": 0,
                    "activity": {"name": "Test", "id": 2},
                    "id": 93,
                }
            ],
        }
        self.feed["/courses/3/activities"] = [
            {"name": "C", "id": 2, "exercisesCount": 1}
        ]
        self.assertTrue(self.check())
        item = standing.course(self.archive, 3)
        self.assertEqual(item["total"], 0)
        self.assertEqual(item["activities"][0]["assessments"][0]["task_id"], 93)
        self.assertEqual(item["activities"][0]["name"], "C")

    def test_cli_and_database_rollback(self):
        old = self.snapshot()
        self.db.execute("""CREATE TRIGGER broken BEFORE UPDATE ON records WHEN new.scope='course/5'
                           BEGIN SELECT raise(ABORT,'write failure'); END""")
        out = io.StringIO()
        with (
            patch.dict(os.environ, CU_BRIEF_HOME=str(self.archive.folder)),
            patch("sys.argv", ["cu-brief", "check-scores", "--progress-json"]),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(cli.main(), 2)
        self.assertEqual(
            [json.loads(s) for s in out.getvalue().splitlines()][-1]["stage"], "failed"
        )
        self.assertEqual(old, self.snapshot())
