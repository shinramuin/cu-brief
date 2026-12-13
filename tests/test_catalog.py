"""LMS directory queries use the same local relationships as native search."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cu_brief.archive import Archive
from cu_brief.catalog import browse
from cu_brief.common import Problem


class CatalogTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.a = Archive(self.root)
        self.addCleanup(self.a.db.close)
        s = self.a.start("lms")
        # A file can be archived first. Two courses can have the same title and lesson number.
        s.put(
            "task/41",
            "comment/4/file/v",
            "attachment",
            "Feedback.pdf",
            "summary correction",
            parent="comment/4",
        )
        for cid in (7, 71):
            course = f"course/{cid}"
            s.put(course, course, "course", "Основы финансов", f"id: {cid}")
            for n in (2, 10):
                topic = f"theme/{n}"
                s.put(course, topic, "theme", f"Week {n}", "", parent=course)
                lesson = f"lesson/{n * 10 + 1}"
                s.put(course, lesson, "lesson", "Практика", "", parent=topic)
                s.put(
                    course,
                    lesson + "/3",
                    "material",
                    "Longread",
                    "Methods",
                    parent=lesson,
                )
                s.put(
                    course,
                    lesson + "/3/file/a",
                    "attachment",
                    "Sample.pdf",
                    "notes " * 100 + "investment summary",
                    parent=lesson + "/3",
                )
            scope = f"task/{cid + 34}"
            s.put(
                scope,
                "task",
                "assignment",
                "Case",
                "course: id: "
                + str(cid)
                + "\nlongread: id: 21\nstudent: id: private-field",
                channel="Основы финансов",
            )
            s.put(scope, "comment/4", "comment", "Comment", "summary", parent="task")
        s.put(
            "task/6",
            "task",
            "assignment",
            "Case",
            "course: id: 6\nlongread: id: 21",
            channel="Last year",
            state="archived",
        )
        s.put(
            "task/6", "task/file/v", "attachment", "Old.pdf", "summary", parent="task"
        )
        s.put(
            "task/5",
            "task",
            "assignment",
            "Case",
            "name: course: id: 7\nlongread: id: 21",
            channel="Unknown",
        )
        s.put(
            "task/42", "task", "assignment", "Other", "course: id: 7\nlongread: id: 210"
        )
        s.put(
            "task/990",
            "task/file/v",
            "attachment",
            "Unknown.pdf",
            "summary",
            parent="task",
        )
        s.finish()
        mail = self.a.start("mail")
        mail.put("course/7", "lesson/21/3/file/a", "attachment", "Other.pdf", "summary")
        mail.finish()

    def test_exact_branches_and_counts_including_missing_outlines_and_direct_comment_files(
        self,
    ):
        outline = browse(self.a)
        self.assertEqual(outline["view"], "courses")
        self.assertEqual([x["course_id"] for x in outline["items"]], [7, 71, 6])
        first, second, old = outline["items"]
        self.assertEqual((first["assignments"], first["files"]), (2, 3))
        self.assertEqual((second["assignments"], second["files"]), (1, 2))
        self.assertIsNone(old["record_id"])
        self.assertEqual(browse(self.a, 6)["view"], "records")
        topics = browse(self.a, 7)["items"]
        self.assertEqual([t["title"] for t in topics], ["Week 2", "Week 10"])
        lessons = browse(self.a, 7, 2)
        self.assertEqual(lessons["items"][0]["lesson_id"], 21)
        page = browse(self.a, 7, lesson_id=21)
        self.assertEqual(
            [p["title"] for p in page["path"]],
            ["Основы финансов", "Week 2", "Практика"],
        )
        self.assertEqual(len(page["items"]), 6)
        self.assertNotIn("private-field", json.dumps(page))
        self.assertTrue(
            all(x["lesson_id"] == 21 and x["course_id"] == 7 for x in page["items"])
        )

    def test_content_filters_and_ids_apply_before_pagination(self):
        q = {
            "course_id": 7,
            "topic_id": 2,
            "view": "files",
            "query": "summ",
            "limit": 1,
        }
        first = browse(self.a, **q)
        self.assertEqual(first["next_offset"], 1)
        last = browse(self.a, offset=1, **q)
        self.assertIsNone(last["next_offset"])
        rows = first["items"] + last["items"]
        self.assertEqual({r["title"] for r in rows}, {"Sample.pdf", "Feedback.pdf"})
        for row in rows:
            self.assertIn("summary", row["excerpt"])
            self.assertEqual(
                browse(self.a, 7, query=f"#{row['id']}")["items"][0]["id"], row["id"]
            )
            self.assertFalse(browse(self.a, 71, query=f"#{row['id']}")["items"])
        self.assertEqual(
            [r["title"] for r in browse(self.a, 7, 2, view="assignments")["items"]],
            ["Case"],
        )
        self.assertEqual(len(browse(self.a, 7, view="materials")["items"]), 2)
        self.assertFalse(
            browse(self.a, 7, 2, view="assignments", query="summary")["items"]
        )
        self.assertFalse(browse(self.a, 7, offset=90)["items"])
        ordered = dict(q, phrase=True, query="investment summary")
        self.assertEqual(browse(self.a, **ordered)["items"][0]["title"], "Sample.pdf")
        self.assertFalse(
            browse(self.a, **dict(ordered, query="summary investment"))["items"]
        )

    def test_invalid_or_unrelated_paths_and_large_inputs_never_widen_scope(self):
        for args in (
            {"course_id": -1},
            {"course_id": 9},
            {"lesson_id": 21},
            {"course_id": 7, "topic_id": 10, "lesson_id": 21},
            {"limit": 0},
            {"limit": 51},
            {"offset": -1},
            {"query": "abc " * 85},
            {"query": "word " * 33},
            {"view": "all"},
        ):
            with self.subTest(args=args), self.assertRaises(Problem):
                browse(self.a, **args)

    def test_cli_and_mcp_share_a_read_only_snapshot(self):
        from cu_brief import agent

        args = [
            "browse-lms",
            "--course",
            "7",
            "--lesson",
            "21",
            "--view",
            "files",
            "--query",
            "summ",
        ]
        with patch.dict(
            os.environ,
            {"CU_BRIEF_HOME": self.root, "PYTHONIOENCODING": "utf-8", "PYTHONPATH": ""},
        ):
            result = subprocess.run(
                [sys.executable, "-S", "-m", "cu_brief.cli", *args],
                cwd=Path(__file__).resolve().parents[1],
                capture_output=True,
                check=False,
                timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            page = agent.browse_lms(
                course_id=7, lesson_id=21, view="files", query="summ"
            )
            self.assertEqual(json.loads(result.stdout), page)
            self.assertEqual(len(page["items"]), 2)
