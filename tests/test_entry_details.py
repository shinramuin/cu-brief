import tempfile
import unittest
from unittest.mock import patch

from cu_brief.archive import Archive
from cu_brief.common import Problem
from cu_brief.entry import entry_details, open_original
from cu_brief.library import save_original


class EntryDetailsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = Archive(tmp.name)
        self.addCleanup(self.archive.db.close)
        self.scan = self.archive.start("lms")

    def record(self, scope, key, kind, title, body="", **fields):
        self.scan.put(scope, key, kind, title, body, **fields)
        return self.archive.db.execute(
            "SELECT id FROM records WHERE scope=? AND key=?", (scope, key)
        ).fetchone()[0]

    def test_assignment_combines_exact_material_task_and_comment_files(self):
        body = "task: id: 33\nstate: backlog\nexercise: id: 7\nmaxScore: 10\ncourse: id: 8\nlongread: id: 9"
        task = self.record("task/33", "task", "assignment", "HW", body, state="backlog")
        mat = self.record(
            "course/8",
            "lesson/9/7",
            "material",
            "HW",
            "viewContent: description: First line\nNote: Second line\nattachments: ",
        )
        fk = "lesson/9/7/file/abc"
        self.record(
            "course/8",
            fk,
            "attachment",
            "Brief.pdf",
            "Exercises",
            parent="lesson/9/7",
            version="v1",
        )
        self.record(
            "task/33",
            "task/file/abc",
            "attachment",
            "Brief.pdf",
            "Exercises",
            parent="task",
            version="v1",
        )
        save_original(self.archive, "lms", "course/8", fk, "v1", "Brief.pdf", b"%PDF")
        self.record(
            "course/8",
            "lesson/9/70/file/xyz",
            "attachment",
            "Other task.pdf",
            parent="lesson/9/70",
        )
        self.record(
            "task/33",
            "comment/2",
            "comment",
            "HW",
            "content: Check units\nsender: id: 12\nname: Tutor",
            parent="task",
        )
        self.record(
            "task/33",
            "comment/2/file/def",
            "attachment",
            "Notes.txt",
            "Good",
            parent="comment/2",
        )
        detail = entry_details(self.archive, task)
        self.assertEqual(detail["description"], "First line\nNote: Second line")
        self.assertEqual(detail["material_id"], mat)
        self.assertEqual(detail["facts"]["maxScore"], "10")
        self.assertEqual(
            [f["title"] for f in detail["files"]], ["Brief.pdf", "Notes.txt"]
        )
        self.assertTrue(detail["files"][0]["saved"])
        self.assertFalse(detail["files"][1]["saved"])
        self.assertEqual(detail["comments"][0]["text"], "Check units")

    def test_missing_attachments_and_original_are_reported(self):
        task = self.record(
            "task/1", "task", "assignment", "HW", "task: id: 1\nmaxScore: 10"
        )
        detail = entry_details(self.archive, task)
        self.assertEqual(detail["files"], [])
        self.assertEqual(detail["description"], "")
        with self.assertRaises((ValueError, Problem)):
            entry_details(self.archive, 99999)
        with patch("subprocess.run") as launch:
            with self.assertRaises(Problem):
                open_original(self.archive, task)
            launch.assert_not_called()

    def test_recurring_calendar_entry_inherits_only_its_own_files(self):
        self.scan = self.archive.start("yandex")
        base = "/VEVENT/u/"
        event = self.record(
            "layer",
            "occurrence/" + base + "2026-12-10/2026-12-10",
            "event",
            "Seminar",
            "DESCRIPTION: Bring notes\\nRead chapter 2\nLOCATION: Room 7",
        )
        self.record("layer", base, "calendar entry", "Seminar")
        self.record(
            "layer",
            base + "/attachment/0",
            "attachment",
            "Slides.pdf",
            "Slides",
            parent=base,
        )
        self.record(
            "layer", "another/file", "attachment", "Other.pdf", parent="/VEVENT/uu/"
        )
        detail = entry_details(self.archive, event)
        self.assertEqual(detail["description"], "Bring notes\nRead chapter 2")
        self.assertEqual(detail["facts"]["LOCATION"], "Room 7")
        self.assertEqual([r["title"] for r in detail["files"]], ["Slides.pdf"])

    def test_shared_calendar_uses_web_fields(self):
        self.scan = self.archive.start("yandex")
        record = self.record(
            "shared/1",
            "3/start",
            "event",
            "Lecture",
            "name: Lecture\ndescription: Read the chapter\nlocation: Room 3",
        )
        detail = entry_details(self.archive, record)
        self.assertEqual(detail["description"], "Read the chapter")
        self.assertEqual(detail["facts"]["LOCATION"], "Room 3")

    def test_open_original_resolves_manifest_and_unknown_type_opens_only_folder(self):
        import os
        import sys

        for title in ("Notes.pdf", "script.sh"):
            key = "task/file/" + title
            record = self.record(
                "task/33", key, "attachment", title, version="1", parent="task"
            )
            path = save_original(
                self.archive, "lms", "task/33", key, "1", title, b"example"
            )
            target = "os.startfile" if os.name == "nt" else "subprocess.run"
            with patch(target) as launch:
                if title.endswith(".sh"):
                    with self.assertRaises(Problem):
                        open_original(self.archive, record)
                    launch.assert_not_called()
                    open_original(self.archive, record, folder=True)
                    path = path.parent
                else:
                    open_original(self.archive, record)
                if os.name == "nt":
                    launch.assert_called_once_with(path)
                else:
                    self.assertEqual(
                        launch.call_args.args[0],
                        ["open" if sys.platform == "darwin" else "xdg-open", str(path)],
                    )

    def test_activity_and_course_resources_stay_with_their_lms_lesson_and_topic(self):
        scope = "course/8"
        base = "https://my.cu.ru/learn/courses/view/actual/8/themes/"
        task = self.record(
            "task/33",
            "task",
            "assignment",
            "HW",
            "task: id: 33\nexercise: id: 7\ntype: coding\nactivity: id: 11\nname: Домашнее задание\ncourse: id: 8\nlongread: id: 9",
        )
        self.record(scope, "lesson/9", "lesson", "Homework", url=base + "1/longreads/9")
        self.record(
            scope,
            "lesson/9/7",
            "material",
            "HW",
            "type: coding\nviewType: exerciseCoding",
            parent="lesson/9",
            url=base + "1/longreads/9",
        )
        self.record(
            scope,
            "lesson/9/10",
            "material",
            "Instructions",
            "discriminator: markdown\nviewContent: value: Bring your notes.",
            parent="lesson/9",
        )
        for lesson, theme in [(13, 1), (14, 11)]:
            k = f"lesson/{lesson}"
            self.record(
                scope, k, "lesson", "Seminar", url=base + f"{theme}/longreads/{lesson}"
            )
            self.record(
                scope,
                k + "/15",
                "material",
                "Worksheet",
                "discriminator: file",
                parent=k,
            )
            self.record(
                scope,
                k + "/15/file/1",
                "attachment",
                "Worksheet.pdf",
                "Read the motion",
                parent=k + "/15",
            )
            self.record(
                scope,
                k + "/16",
                "material",
                "Other graded task",
                "discriminator: coding\nviewContent: description: Own task only",
                parent=k,
            )
            self.record(
                scope,
                k + "/16/file/2",
                "attachment",
                "Other-task.pdf",
                parent=k + "/16",
            )
        detail = entry_details(self.archive, task)
        self.assertEqual(detail["facts"]["activity"], "Домашнее задание")
        self.assertNotIn("type", detail["facts"])
        self.assertEqual((detail["files"], detail["description"]), ([], ""))
        self.assertEqual(
            [g["title"] for g in detail["lessons"]], ["Homework", "Seminar"]
        )
        current, other = detail["lessons"]
        self.assertTrue(current["current"])
        self.assertEqual(current["notes"][0]["preview"], "Bring your notes.")
        self.assertFalse(other["current"])
        self.assertEqual([f["title"] for f in other["files"]], ["Worksheet.pdf"])

    def test_new_theme_parent_and_unlinked_lessons(self):
        scope = "course/8"
        task = self.record(
            "task/33", "task", "assignment", "HW", "course: id: 8\nlongread: id: 9"
        )
        for i, parent in [(9, "theme/1"), (19, "theme/1"), (29, "course/8"), (39, "")]:
            k = f"lesson/{i}"
            self.record(scope, k, "lesson", "Seminar", parent=parent)
            self.record(
                scope,
                k + "/15",
                "material",
                "Directions",
                "discriminator: markdown\nviewContent: value: Read the lesson.",
                parent=k,
            )
        groups = entry_details(self.archive, task)["lessons"]
        self.assertEqual(len(groups), 2)
        self.assertEqual([g["current"] for g in groups], [True, False])

    def test_unclassified_form_does_not_invent_academic_activity(self):
        task = self.record(
            "task/4",
            "task",
            "assignment",
            "Essay",
            "task: id: 4\ntype: coding\nname: Essay",
        )
        facts = entry_details(self.archive, task)["facts"]
        self.assertNotIn("type", facts)
        self.assertNotIn("activity", facts)
