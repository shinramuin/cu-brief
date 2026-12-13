"""The native task view and read-only clients agree on assignment evidence."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cu_brief.archive import Archive
from cu_brief.entry import entry_details
from cu_brief.library import save_original
from cu_brief.study import checklist, mark

TASK = "task: id: 33\nexercise: id: 7\ncourse: id: 8\nlongread: id: 9"
MATERIAL = "lesson/9/7"


class AssignmentContextTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.archive = Archive(self.root)
        self.addCleanup(self.archive.db.close)
        self.scan = self.archive.start("lms")

    def record(self, scope, key, kind, body, title="Homework", **kwargs):
        self.scan.put(scope, key, kind, title, body, **kwargs)
        return self.archive.db.execute(
            "SELECT id FROM records WHERE scope=? AND key=?", (scope, key)
        ).fetchone()[0]

    def file(self, scope, parent, path, text="", version="1", saved=False):
        key = parent + "/file/" + hashlib.sha256(path.encode()).hexdigest()[:32]
        name = path.split("/")[-1]
        rid = self.record(
            scope,
            key,
            "attachment",
            text,
            name,
            parent=parent,
            version=version,
            coverage="text" if text else "unavailable",
        )
        if saved:
            save_original(self.archive, "lms", scope, key, version, name, b"%PDF")
        return rid

    def test_exact_roles_independent_of_filename_and_reference_alias(self):
        ref = "exercise/7/Homework.pdf"
        upload = "task/33/submissions/Homework.pdf"
        body = (
            TASK.replace("exercise:", "submitAt: 2026-12-01T04:30:00Z\nexercise:")
            + "\nattachments: name: Homework.pdf\nfilename: "
            + ref
            + "\nsolution: type: coding\nattachments: name: Homework.pdf\nfilename: "
            + upload
            + "\ndescription: Upload my solution again."
        )
        rid = self.record(
            "task/33", "task", "assignment", body, due="2026-12-03T08:30:00Z"
        )
        self.record(
            "course/8",
            MATERIAL,
            "material",
            "description: Read chapter 5.\ndeadline: 2026-12-02T09:00:00Z",
            parent="lesson/9",
        )
        task_ref = self.file("task/33", "task", ref, "Submit both plots.")
        material_ref = self.file("course/8", MATERIAL, ref, saved=True)
        solution = self.file("task/33", "task", upload, "Attach my private draft.")
        extra = self.file(
            "task/33", "task", "unknown/Homework.pdf", "Include unrelated files."
        )
        self.record(
            "task/33", "comment/2", "comment", "content: Check units", parent="task"
        )
        comment = self.file("task/33", "comment/2", "response/Homework.pdf")
        d = entry_details(self.archive, rid)
        self.assertEqual(
            {f["id"]: f["role"] for f in d["files"]},
            {
                task_ref: "reference",
                solution: "submission",
                extra: "other",
                comment: "comment",
            },
        )
        self.assertEqual(d["files"][0]["original_id"], material_ref)
        self.assertEqual(d["submission"]["submitted_at"], "2026-12-01T04:30:00Z")
        self.assertEqual(d["submission"]["material_due"], "2026-12-02T09:00:00Z")
        self.assertTrue(d["submission"]["recorded"])
        c = checklist(self.archive, rid)
        official = c["official"]
        self.assertEqual(
            [x["record_id"] for x in official["reference_files"]], [task_ref]
        )
        self.assertTrue(official["reference_files"][0]["saved"])
        self.assertEqual(official["uploaded_files"][0]["record_id"], solution)
        self.assertEqual(official["other_files"][0]["record_id"], extra)
        self.assertEqual([r["source_id"] for r in c["requirements"]], [task_ref])
        self.assertEqual(c["instructions"], "Read chapter 5.")
        self.assertNotIn("private draft", json.dumps(c))

    def test_task_copy_and_lesson_copy_with_different_versions_stay_separate(self):
        filename = "uploads/source.pdf"
        task = self.record(
            "task/33", "task", "assignment", TASK + "\nfilename: " + filename
        )
        self.record(
            "course/8",
            MATERIAL,
            "material",
            "description: Instructions",
            parent="lesson/9",
        )
        one = self.file("course/8", MATERIAL, filename, version="1")
        two = self.file("task/33", "task", filename, version="2")
        official = checklist(self.archive, task)["official"]
        self.assertEqual(
            {x["record_id"] for x in official["reference_files"]}, {one, two}
        )
        self.assertFalse(entry_details(self.archive, task)["submission"]["recorded"])

    def test_an_unavailable_solution_does_not_imply_a_readable_upload(self):
        rid = self.record(
            "task/33",
            "task",
            "assignment",
            TASK + "\nsolution: type: file\nfilename: tasks/33/solution/answer.pdf",
        )
        row = entry_details(self.archive, rid)
        self.assertEqual(row["files"], [])
        self.assertEqual(row["submission"]["missing_uploads"], 1)
        self.assertTrue(row["submission"]["recorded"])
        self.assertIsNone(
            checklist(self.archive, rid)["official"]["uploaded_files"][0]["record_id"]
        )

    def test_equal_task_copy_does_not_detach_an_existing_preparation_mark(self):
        path = "exercise/7/worksheet.pdf"
        task = self.record(
            "task/33", "task", "assignment", TASK + "\nfilename: " + path
        )
        self.record(
            "course/8",
            MATERIAL,
            "material",
            "description: Instructions",
            parent="lesson/9",
        )
        original = self.file("course/8", MATERIAL, path, "Submit both plots.")
        req = checklist(self.archive, task)["requirements"][0]
        self.assertEqual(req["source_id"], original)
        mark(self.archive, "requirement", task, req["key"], True)
        self.file("task/33", "task", path, "Submit both plots.")
        reqs = checklist(self.archive, task)["requirements"]
        self.assertEqual(len(reqs), 1)
        self.assertTrue(reqs[0]["done"])
        self.assertEqual(reqs[0]["key"], req["key"])

    def test_no_submission_claim_for_placeholder_fields_or_an_empty_solution(self):
        for field in ("", "submitAt: 0\n", "submitAt: unknown\n"):
            with self.subTest(field=field):
                task = self.record(
                    "task/33",
                    "task",
                    "assignment",
                    field + TASK + "\nsolution: type: coding\nsolutionUrl: \nscore: 8",
                )
                detail = entry_details(self.archive, task)
                self.assertFalse(detail["submission"]["recorded"])
                self.assertIsNone(detail["submission"]["submitted_at"])

    def test_adjacent_lessons_are_context_not_instructions(self):
        rid = self.record("task/33", "task", "assignment", TASK)
        for lid, theme in ((10, 3), (9, 3), (11, 4)):
            key = "lesson/" + str(lid)
            self.record(
                "course/8",
                key,
                "lesson",
                "",
                title="Lesson " + str(lid),
                parent=f"theme/{theme}",
            )
            self.record(
                "course/8",
                key + "/1",
                "material",
                "discriminator: markdown\nviewContent: value: Submit a different exercise.",
                parent=key,
            )
            self.file(
                "course/8",
                key + "/1",
                "handout/" + str(lid) + ".pdf",
                "Upload another exercise.",
            )
        c = checklist(self.archive, rid)
        self.assertEqual(c["requirements"], [])
        groups = c["lesson_materials"]
        self.assertEqual([g["title"] for g in groups], ["Lesson 9", "Lesson 10"])
        self.assertEqual([g["current"] for g in groups], [True, False])
        self.assertEqual(groups[0]["files"][0]["title"], "9.pdf")
        self.assertGreater(groups[1]["notes"][0]["id"], 0)
        self.assertEqual(c["instructions"], "")
        self.assertEqual(c["more_lessons"], 0)

    def test_agent_and_cli_get_a_bounded_preview_with_ids_for_full_text(self):
        from cu_brief import agent

        rid = self.record(
            "task/33",
            "task",
            "assignment",
            TASK + "\ndescription: " + "Read the instructions. " * 1000,
        )
        self.record("course/8", "lesson/9", "lesson", "", parent="theme/3")
        for i in range(10):
            self.record(
                "course/8",
                f"lesson/9/{20 + i}",
                "material",
                "discriminator: markdown\nviewContent: value: Extra notes",
                parent="lesson/9",
            )
        with patch.dict(
            os.environ,
            {
                "CU_BRIEF_HOME": self.root,
                "CU_COURSEWORK_HOME": "",
                "PYTHONIOENCODING": "utf-8",
                "PYTHONPATH": "",
            },
        ):
            output = subprocess.run(
                [sys.executable, "-S", "-m", "cu_brief.cli", "checklist", str(rid)],
                cwd=Path(__file__).resolve().parents[1],
                capture_output=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(output.returncode, 0, output.stderr)
            page = agent.submission_checklist(rid)
            self.assertEqual(json.loads(output.stdout), page)
            self.assertLessEqual(len(page["instructions"]), 3500)
            self.assertTrue(page["instructions_truncated"])
            self.assertEqual(page["id"], rid)
            current = page["lesson_materials"][0]
            self.assertEqual(len(current["notes"]), 4)
            self.assertEqual(current["more_notes"], 6)
            self.assertNotIn(self.root, json.dumps(page))
