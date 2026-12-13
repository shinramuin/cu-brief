"""A dated, read-only view of the same occurrences as the native calendar."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from importlib.resources import files
from pathlib import Path
from unittest.mock import patch

from cu_brief.archive import Archive
from cu_brief.common import Problem

AT = datetime.fromisoformat("2026-12-30T22:00:00+03:00")


class StudyAgendaTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.a = Archive(self.root)
        self.db = self.a.db
        self.addCleanup(self.db.close)
        self.lms = self.a.start("lms")
        self.calendar = self.a.start("yandex")
        self.seq = 0

    def add(self, title, due, *, kind="event", body="", state=""):
        self.seq += 1
        scan = self.lms if kind == "assignment" else self.calendar
        scan.put(
            "s",
            str(self.seq),
            kind,
            title,
            body,
            f"https://example.org/records/{self.seq}",
            channel="Schedule",
            due=due,
            state=state,
        )
        return self.db.execute(
            "SELECT id FROM records WHERE key=?", (str(self.seq),)
        ).fetchone()[0]

    def page(self, *, at=AT, **options):
        from cu_brief.agenda import agenda

        return agenda(self.a, at=at, **options)

    def test_schedule_skips_unrelated_course_content_and_handles_a_full_page(self):
        self.db.execute("""WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<5000)
            INSERT INTO records SELECT i,'lms','course',cast(i as text),'lesson','Reading',
            '','','','','','','','','text','','' FROM n""")
        for i in range(52):
            self.add(f"Lecture {i}", "2026-12-30T12:00:00+03:00")
        self.add("Closed", "2026-12-30", kind="assignment", state="Completed")
        work = []
        self.db.set_progress_handler(lambda: work.append(1) or 0, 1000)
        try:
            page = self.page(limit=50)
        finally:
            self.db.set_progress_handler(None, 0)
        self.assertEqual((page["total"], page["next_offset"]), (52, 50))
        following = self.page(offset=page["next_offset"])
        self.assertIsNone(following["next_offset"])
        self.assertEqual(
            [x["title"] for x in following["items"]], ["Lecture 50", "Lecture 51"]
        )
        self.assertTrue(all(x["same_start"] == 52 for x in following["items"]))
        self.assertLess(
            len(work), 10, "Reading the agenda still scans unrelated lessons"
        )

    def test_calendar_keeps_simultaneous_events_across_pages_and_hides_superseded_dates(
        self,
    ):
        self.add(
            "Night seminar",
            "2026-12-29T23:00:00+03:00",
            body="end: 2026-12-30T23:00:00+03:00",
        )
        self.add(
            "Until midnight",
            "2026-12-29T19:00:00+03:00",
            body="end: 2026-12-30T00:00:00+03:00",
        )
        first = self.add(
            "Math, Зачёт",
            "2026-12-30T20:00:00Z",
            body="LOCATION: Lab\\, B304\nATTENDEE: private",
        )
        second = self.add("Project meeting", "2026-12-30T23:00:00+03:00")
        self.add("Evening, Lecture", "2026-12-30T23:00:00")
        self.add("Prior version", "2026-12-30", kind="calendar entry")
        self.add("Cancelled", "2026-12-30", state="CANCELED")
        self.add("Tomorrow", "2026-12-31T23:59:59+03:00")
        self.add("Later", "2027-01-01T00:00:00+03:00")
        page = self.page(limit=2)
        self.assertEqual((page["total"], page["next_offset"]), (5, 2))
        self.assertEqual(
            (page["timezone"], page["start_date"], page["end_date"]),
            ("Europe/Moscow", "2026-12-30", "2026-12-31"),
        )
        self.assertEqual(page["items"][0]["timing"], "current")
        event = page["items"][1]
        self.assertEqual(event["id"], first)
        self.assertEqual(event["location"], "Lab, B304")
        self.assertEqual(event["starts_at"], "2026-12-30T23:00:00+03:00")
        self.assertEqual(event["same_start"], 3)
        self.assertNotIn("private", json.dumps(page))
        more = self.page(offset=2)
        self.assertEqual(more["items"][0]["id"], second)
        self.assertEqual(more["items"][0]["same_start"], 3)
        self.assertIsNone(more["next_offset"])
        exams = self.page(view="assessments")
        self.assertEqual([x["id"] for x in exams["items"]], [first])
        self.assertEqual(exams["items"][0]["same_start"], 3)
        self.assertTrue(exams["items"][0]["assessment_candidate"])
        self.assertEqual(self.page(start_date="2026-12-31", days=1)["total"], 1)

    def test_open_lms_and_calendar_tasks_preserve_titles_and_do_not_move_overdue_work(
        self,
    ):
        title = "HW 3.3. Implementation Plan and Final Defense (Thursday)"
        item = self.add(
            title,
            "2026-12-30T18:00:00+03:00",
            kind="assignment",
            body="task: id: 8\ncourse: id: 12\nname: Business Studio\nprivate: ignored",
            state="backlog",
        )
        self.add("Submit", "2026-12-30", kind="calendar task")
        self.add(
            "Tomorrow", "2026-12-31T12:00:00+03:00", kind="assignment", state="review"
        )
        self.add("Project", "2026-12-30", kind="assignment", state="FAILED")
        self.add("Unknown", "bad", kind="assignment")
        self.add("No date", "", kind="assignment")
        self.add("Old", "2026-12-01", kind="assignment")
        self.add("Moved", "2026-12-31T09:00:00Z", kind="assignment")
        page = self.page(view="deadlines")
        self.assertEqual(page["total"], 3)
        self.assertEqual(page["overdue_total"], 2)
        self.assertEqual(page["undated_total"], 2)
        self.assertEqual(
            [x["timing"] for x in page["items"]], ["upcoming", "overdue", "upcoming"]
        )
        self.assertTrue(page["items"][0]["all_day"])
        rec = page["items"][1]
        self.assertEqual(
            (rec["id"], rec["title"], rec["course_id"], rec["course"]),
            (item, title, 12, "Business Studio"),
        )
        self.assertEqual(rec["url"], "https://example.org/records/1")
        self.assertIn("due_at", rec)
        self.assertNotIn("starts_at", rec)
        self.assertEqual(self.page(view="events")["items"], [])
        self.assertEqual(self.page(view="assessments")["total"], 1)
        self.assertEqual(self.page(start_date="2027-01-12")["overdue_total"], 2)

    def test_local_dates_and_floating_occurrences_follow_display_preferences(self):
        self.add("All day", "2026-12-31", body="DTSTART: 20261231\nDTEND: 20270102")
        self.add("Floating", "2027-01-01T01:00:00")
        self.add("Timed", "2027-01-01T01:00:00+03:00")
        self.add(
            "Wall duration",
            "2027-01-01T00:30:00Z",
            body="DTSTART: 20270101T033000\nDTEND: 20270101T044500",
        )
        prefs = self.root / "desktop-preferences.json"
        prefs.write_text(json.dumps({"version": 2, "dates": {"zone": "london"}}))
        page = self.page(start_date="2027-01-01", days=1)
        self.assertEqual(page["timezone"], "Europe/London")
        self.assertEqual(
            [x["title"] for x in page["items"]],
            ["All day", "Wall duration", "Floating"],
        )
        self.assertEqual(page["items"][0]["ends_at"], "2027-01-02")
        self.assertEqual(page["items"][1]["ends_at"], "2027-01-01T01:45:00+00:00")
        self.assertEqual(page["items"][2]["starts_at"], "2027-01-01T01:00:00+00:00")
        self.assertEqual(
            self.page(start_date="2027-01-01", days=1, zone="Europe/Moscow")["total"], 4
        )
        self.assertEqual(self.page(start_date="2027-01-02", days=1)["total"], 0)
        prefs.write_text("invalid")
        self.assertEqual(self.page()["timezone"], "Europe/Moscow")

    def test_dst_gaps_and_folds_and_local_today(self):
        self.add("Gap", "2027-03-28T01:30:00")
        self.add("First", "2027-10-31T01:45:00")
        self.add("Second", "2027-10-31T01:15:00+00:00")
        options = {"days": 1, "zone": "Europe/London"}
        gap = self.page(start_date="2027-03-28", **options)
        self.assertEqual(gap["items"][0]["starts_at"], "2027-03-28T02:30:00+01:00")
        fold = self.page(at=datetime.fromisoformat("2027-10-31T01:00:00Z"), **options)
        self.assertEqual([x["title"] for x in fold["items"]], ["First", "Second"])
        self.assertEqual([x["timing"] for x in fold["items"]], ["past", "upcoming"])
        self.assertEqual(self.page(zone="Asia/Novosibirsk")["start_date"], "2026-12-31")

    def test_empty_and_stale_are_distinct_and_checks_cannot_overstate_freshness(self):
        self.assertEqual(self.page()["sources"]["lms"]["freshness"], "unavailable")
        self.db.execute("UPDATE runs SET result='ok',success=?", (AT.isoformat(),))
        self.db.execute("UPDATE runs SET result='partial' WHERE source='yandex'")
        self.db.execute(
            "INSERT INTO lms_deadlines VALUES(1,?,10,1,1,2)", (AT.isoformat(),)
        )
        result = self.page()
        self.assertEqual(result["items"], [])
        self.assertEqual(result["sources"]["lms"]["freshness"], "fresh")
        self.assertEqual(result["sources"]["lms"]["deadline_freshness"], "stale")
        self.assertEqual(result["sources"]["yandex"]["freshness"], "stale")
        self.assertEqual(result["sources"]["yandex"]["last_success"], AT.isoformat())
        self.db.execute(
            "UPDATE runs SET result='ok',success='2026-12-29T22:00:00+03:00'"
        )
        self.assertEqual(self.page()["sources"]["yandex"]["freshness"], "stale")
        self.db.execute("DROP TABLE lms_deadlines")
        self.assertEqual(self.page()["sources"]["lms"]["deadline_freshness"], "stale")

    def test_assessment_hints_match_word_boundaries_and_keep_sessions_distinct(self):
        for title in (
            "КР2",
            "Зачёт",
            "Exam",
            "MIDTERM",
            "Project meeting",
            "Экзамену",
            "Критерии",
            "Quizlet",
        ):
            self.add(title, "2026-12-31T12:00:00+03:00")
        for title in ("Кейс 3", "Project meeting", "Тест", "projector"):
            self.add(title, "2026-12-31T15:00:00+03:00", kind="assignment")
        matches = self.page(view="assessments")
        self.assertEqual(
            [x["title"] for x in matches["items"]],
            [
                "КР2",
                "Зачёт",
                "Exam",
                "MIDTERM",
                "Экзамену",
                "Кейс 3",
                "Project meeting",
                "Тест",
            ],
        )

    def test_rooms_in_course_titles_are_preserved_without_inventing_a_location(self):
        labels = [
            "Анализ, Лекция, B202 + B204 + B206 (Дукат)",
            "English, Seminar, C330",
            "Finance, Review, D123",
            "Office hours, Онлайн",
            "Reading, Introduction, Chapter 1",
        ]
        for i, label in enumerate(labels):
            self.add(label, "2026-12-30", body="LOCATION: E110" if i == 2 else "")
        rows = self.page()["items"]
        self.assertEqual([x["title"] for x in rows], labels)
        self.assertEqual(
            [x["location"] for x in rows],
            ["B202 + B204 + B206 (Дукат)", "C330", "E110", "Онлайн", ""],
        )
        self.assertEqual(rows[0]["location_from"], "title")
        self.assertEqual(rows[2]["location_from"], "calendar")
        self.assertNotIn("location_from", rows[-1])

    def test_bad_arguments_are_rejected_before_results(self):
        for args in (
            {"days": True},
            {"days": 0},
            {"days": 92},
            {"zone": "unknown"},
            {"view": "private"},
            {"limit": 51},
            {"offset": -1},
            {"start_date": "2026-02-31"},
            {"start_date": "20261212"},
            {"start_date": "9999-12-31"},
        ):
            with self.subTest(args=args), self.assertRaises(Problem):
                self.page(**args)

    def test_agent_and_cli_read_the_same_selected_date_without_syncing(self):
        from cu_brief import agent

        self.add("Exam", "2026-12-30T20:00:00+00:00")
        self.calendar.finish()
        with patch.dict(
            os.environ,
            {
                "CU_BRIEF_HOME": str(self.root),
                "PYTHONIOENCODING": "utf-8",
                "PYTHONPATH": "",
                # -S hides the tzdata package. Supply just its IANA database
                # to the isolated process, including on hosts with no system copy.
                "PYTHONTZPATH": str(files("tzdata").joinpath("zoneinfo")),
            },
        ):
            before = self.db.total_changes
            via_agent = agent.study_agenda(
                start_date="2026-12-30", days=1, view="assessments"
            )
            proc = subprocess.run(
                [
                    sys.executable,
                    "-S",
                    "-m",
                    "cu_brief.cli",
                    "agenda",
                    "--start",
                    "2026-12-30",
                    "--days",
                    "1",
                    "--view",
                    "assessments",
                ],
                cwd=Path(__file__).resolve().parents[1],
                capture_output=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(proc.stdout), via_agent)
            self.assertEqual(via_agent["total"], 1)
            self.assertEqual(self.db.total_changes, before)
