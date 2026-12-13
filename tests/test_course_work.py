"""The course overview must not infer academic status from deadlines."""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from unittest.mock import patch

from cu_brief import agenda, cli, standing
from cu_brief.archive import Archive
from cu_brief.common import Problem

AT = datetime.fromisoformat("2026-12-30T21:15:00+00:00")


class CourseWorkTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.a = Archive(tmp.name)
        self.addCleanup(self.a.db.close)
        self.lms = self.a.start("lms")
        for i in [11, 22]:
            scope = f"course/{i}"
            self.lms.put(scope, scope, "course", "Same name")
        self.lms.put(
            "course/11",
            "details/student-performance",
            "course information",
            "Scores",
            "tasks: \nblockers: \ntotal: 0\ncourseBlockerTriggered: False",
        )

    def task(self, i, course, due, state="Backlog"):
        self.lms.put(
            f"task/{i}",
            "task",
            "assignment",
            f"Task {i}",
            f"task: id: {i}\ncourse: id: {course}\nname: Same name",
            f"https://example.org/{i}",
            due=due,
            state=state,
            channel="Same name",
        )

    def query(self, **kw):
        return agenda.with_open_work(self.a, standing.courses(self.a), at=AT, **kw)

    def test_only_linked_open_lms_assignments_count_and_unknown_dates_stay_separate(
        self,
    ):
        self.task(1, 11, "2026-12-31T00:15:00+03:00")
        self.task(2, 11, "2026-12-30")
        self.task(3, 22, "bad")
        self.task(4, 77, "2026-12-30")
        self.task(5, "", "2027-01-03")
        for i, state in enumerate(
            ["Submitted", "evaluated", "FAILED", "review", "cancelled", "archived"], 6
        ):
            self.task(i, 11, "2026-12-30", state)
        calendar = self.a.start("yandex")
        calendar.put(
            "cal", "task", "calendar task", "Task", "course: id: 11", due="2026-12-30"
        )
        self.lms.finish()
        self.a.db.execute(
            "UPDATE runs SET success='2026-12-20T14:00:00+00:00' WHERE source='lms'"
        )
        before = self.a.db.total_changes
        out = self.query()
        self.assertEqual(self.a.db.total_changes, before)
        self.assertEqual(out["work_status"]["today"], "2026-12-31")
        unlinked = out["work_status"]["unlinked"]
        self.assertEqual(unlinked["upcoming"]["total"], 1)
        self.assertEqual(unlinked["overdue"]["total"], 1)
        a, b = sorted(out["courses"], key=lambda c: c["id"])
        self.assertEqual(a["total"], 0)
        self.assertIs(a["course_blocked"], False)
        self.assertEqual(a["open_work"]["upcoming"]["total"], 1)
        self.assertEqual(a["open_work"]["overdue"]["total"], 1)
        self.assertEqual(a["open_work"]["undated"]["total"], 0)
        self.assertEqual(b["open_work"]["overdue"]["total"], 0)
        self.assertEqual(b["open_work"]["undated"]["items"][0]["title"], "Task 3")
        item = a["open_work"]["overdue"]["items"][0]
        self.assertEqual(item["url"], "https://example.org/2")
        self.assertEqual(item["due_at"], "2026-12-30")
        self.assertTrue(item["all_day"])
        self.assertGreater(item["id"], 0)
        self.assertNotIn("body", item)
        self.assertEqual(out["work_status"]["lms"]["deadline_freshness"], "stale")

    def test_native_zone_all_day_and_floating_boundaries_are_shared_with_agenda(self):
        self.task(1, 11, "2026-12-30")
        self.task(2, 11, "2026-12-30T23:59:00")
        self.task(3, 11, "2026-12-30T21:14:00+00:00")
        self.lms.finish()
        (self.a.folder / "desktop-preferences.json").write_text(
            json.dumps({"version": 2, "dates": {"zone": "utc"}})
        )
        for zone, late in [("desktop", 1), ("Europe/Moscow", 3)]:
            out = self.query(zone=zone)
            row = next(c for c in out["courses"] if c["id"] == 11)
            self.assertEqual(row["open_work"]["overdue"]["total"], late)
            self.assertEqual(
                row["open_work"]["overdue"]["total"],
                agenda.agenda(self.a, zone=zone, at=AT)["overdue_total"],
            )
            self.assertEqual(row["open_work"]["overdue"]["items"][0]["title"], "Task 3")
        for args in ({"zone": "invalid"}, {"offset": -1}, {"offset": True}):
            with self.assertRaises(Problem):
                self.query(**args)

    def test_course_only_pages_do_not_mix_other_courses_and_default_interface_is_stable(
        self,
    ):
        from cu_brief import agent

        for i in range(1, 13):
            self.task(i, 11, f"2050-01-{i:02}")
        self.task(15, 22, "2050-01-01")
        self.task(16, 91, "2050-01-01")
        self.lms.finish()
        with patch.dict(os.environ, CU_BRIEF_HOME=str(self.a.folder)):
            base = agent.course_standing(11)
            self.assertNotIn("work_status", base)
            self.assertNotIn("open_work", base)
            self.assertIsNone(agent.course_standing(999, include_work=True))
            quick = agent.course_standing(include_work=True)
            a = next(c for c in quick["courses"] if c["id"] == 11)
            self.assertEqual(a["open_work"]["upcoming"]["total"], 12)
            self.assertEqual(len(a["open_work"]["upcoming"]["items"]), 1)
            first = agent.course_standing(11, include_work=True, zone="UTC")
            self.assertNotIn("unlinked", first["work_status"])
            self.assertEqual(first["open_work"]["next_offset"], 10)
            second = agent.course_standing(
                11, include_work=True, zone="UTC", work_offset=10
            )
            self.assertEqual(
                [x["title"] for x in second["open_work"]["upcoming"]["items"]],
                ["Task 11", "Task 12"],
            )
            self.assertIsNone(second["open_work"]["next_offset"])
            self.assertEqual({k: v for k, v in second.items() if k in base}, base)
            out = io.StringIO()
            args = [
                "cu-brief",
                "scores",
                "--course",
                "11",
                "--with-work",
                "--zone",
                "UTC",
                "--work-offset",
                "10",
            ]
            with patch("sys.argv", args), redirect_stdout(out):
                self.assertEqual(cli.main(), 0)
            result = json.loads(out.getvalue())
            self.assertEqual(result["courses"][0]["open_work"], second["open_work"])
            self.assertEqual(result["work_status"], second["work_status"])
