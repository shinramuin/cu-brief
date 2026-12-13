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

    def test_attachment_entry_offers_own_original_and_bounded_text(self):
        text = "Учебник\n" * 8000
        record_id = self.record(
            "course/8",
            "lesson/1/file/a",
            "attachment",
            "Lecture.pdf",
            text,
            version="v1",
            parent="lesson/1",
        )
        save_original(
            self.archive,
            "lms",
            "course/8",
            "lesson/1/file/a",
            "v1",
            "Lecture.pdf",
            b"%PDF",
        )
        detail = entry_details(self.archive, record_id)
        self.assertEqual(detail["file"]["original_id"], record_id)
        self.assertTrue(detail["file"]["viewable"])
        self.assertTrue(detail["truncated"])
        self.assertLessEqual(len(detail["description"]), 3500)
        self.assertTrue(text.startswith(detail["description"]))
        self.assertEqual(detail["files"], [])
        self.assertEqual(self.archive.read(record_id)["total_chars"], len(text))

    def test_browsing_a_message_preserves_its_files_and_hides_unknown_originals(self):
        self.scan = self.archive.start("time")
        message = self.record("joined", "msg", "message", "Channel", "Read the slides")
        file = self.record(
            "joined",
            "msg/file/abc",
            "linked attachment",
            "Seminar.pdf",
            "Slides",
            parent="msg",
            version="v1",
        )
        parent = entry_details(self.archive, message)
        self.assertIsNone(parent["file"])
        self.assertFalse(parent["truncated"])
        self.assertEqual(parent["files"][0]["id"], file)
        attachment = entry_details(self.archive, file)
        self.assertFalse(attachment["file"]["saved"])
        self.assertIsNone(attachment["file"]["original_id"])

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

    def test_open_lesson_shows_its_own_notes_and_files_without_form_fields(self):
        scope = "course/8"
        course = self.record(
            scope, scope, "course", "Статистика", "id: 8\nisArchived: False"
        )
        topic = self.record(scope, "theme/2", "theme", "Week 2", "order: 2")
        lesson = self.record(
            scope,
            "lesson/3",
            "lesson",
            "Lesson 3",
            "id: 3\npublishedAt: 2026\nexercises: id: 8\nmaxScore: 10",
            parent="theme/2",
        )
        self.record(
            scope, "lesson/31", "lesson", "Lesson 31", "id: 31", parent="theme/2"
        )
        note = self.record(
            scope,
            "lesson/3/8",
            "material",
            "Concepts",
            "id: 8\ndiscriminator: markdown\nviewContent: value: Read this.\nNote: Two parts.\nstate: published",
            parent="lesson/3",
        )
        self.record(
            scope,
            "lesson/3/9",
            "material",
            "Handout",
            "discriminator: file",
            parent="lesson/3",
        )
        file = self.record(
            scope,
            "lesson/3/9/file/one",
            "attachment",
            "Notes.pdf",
            "Proof",
            parent="lesson/3/9",
        )
        self.record(
            scope,
            "lesson/3/10",
            "material",
            "Exercise",
            "discriminator: exercise",
            parent="lesson/3",
        )
        self.record(
            scope,
            "lesson/3/10/file/v",
            "attachment",
            "Other task.pdf",
            "",
            parent="lesson/3/10",
        )
        self.record(
            scope,
            "lesson/31/1",
            "material",
            "More notes",
            "discriminator: markdown\ntext: Unrelated.",
            parent="lesson/31",
        )
        self.record(
            scope,
            "lesson/31/1/file/u",
            "attachment",
            "Other lesson.pdf",
            "",
            parent="lesson/31/1",
        )
        page = entry_details(self.archive, lesson)
        self.assertEqual(page["description"], "")
        self.assertEqual(
            page["notes"], [{"id": note, "preview": "Read this.\nNote: Two parts."}]
        )
        self.assertEqual([f["id"] for f in page["files"]], [file])
        self.assertEqual(
            entry_details(self.archive, note)["description"],
            "Read this.\nNote: Two parts.",
        )
        self.assertEqual(
            entry_details(self.archive, course)["lms_path"], {"course_id": 8}
        )
        self.assertEqual(
            entry_details(self.archive, topic)["lms_path"],
            {"course_id": 8, "topic_id": 2},
        )
        for rid in (lesson, note, file):
            with self.subTest(id=rid):
                self.assertEqual(
                    entry_details(self.archive, rid)["lms_path"],
                    {"course_id": 8, "topic_id": 2, "lesson_id": 3},
                )

    def test_comments_files_and_tasks_use_the_submission_owner_and_a_valid_outline(
        self,
    ):
        task = self.record(
            "task/9", "task", "assignment", "Lab", "course: id: 8\nlongread: id: 33"
        )
        comment = self.record(
            "task/9",
            "comment/1",
            "comment",
            "Discussion",
            "sender: id: hidden\nemail: sender@example.org\ncontent: Recheck part two.\nstate: sent",
            parent="task",
        )
        file = self.record(
            "task/9",
            "comment/1/file/s",
            "attachment",
            "Review.pdf",
            "",
            parent="comment/1",
        )
        self.record("course/9", "lesson/33", "lesson", "Lab", "", parent="theme/1")
        self.assertEqual(
            entry_details(self.archive, comment)["description"], "Recheck part two."
        )
        for rid in (task, comment, file):
            self.assertEqual(
                entry_details(self.archive, rid)["lms_path"], {"course_id": 8}
            )
        orphan = self.record(
            "task/91", "comment/1", "comment", "Other", "content: orphan", parent="task"
        )
        self.assertIsNone(entry_details(self.archive, orphan)["lms_path"])
        self.record("course/8", "course/8", "course", "Course", "")
        self.record("course/8", "theme/11", "theme", "Chapter", "")
        self.record("course/8", "lesson/33", "lesson", "Lab", "", parent="theme/11")
        self.assertEqual(
            entry_details(self.archive, file)["lms_path"],
            {"course_id": 8, "topic_id": 11, "lesson_id": 33},
        )

    def test_material_uses_bounded_preview_with_a_raw_text_fallback(self):
        rid = self.record(
            "course/7",
            "lesson/4/1",
            "material",
            "Longread",
            "discriminator: markdown\nviewContent: value: "
            + "я" * 3800
            + "\nstate: active",
            parent="lesson/4",
        )
        detail = entry_details(self.archive, rid)
        self.assertTrue(detail["truncated"])
        self.assertTrue(detail["description"].startswith("я"))
        self.assertLessEqual(len(detail["description"]), 3500)
        plain = self.record(
            "course/7", "lesson/4/3", "material", "Plain", "Plain content.\nMore."
        )
        self.assertEqual(
            entry_details(self.archive, plain)["description"], "Plain content.\nMore."
        )
        empty = self.record(
            "course/7",
            "lesson/4/4",
            "material",
            "Metadata",
            "id: 4\ncontent: name: Intro\nstate: published",
        )
        self.assertEqual(entry_details(self.archive, empty)["description"], "")

    def test_lesson_file_queries_are_bounded_by_section_not_attachment_count(self):
        scope = "course/1"
        rid = self.record(
            scope, "lesson/4", "lesson", "Lesson", "id: 4", parent="theme/9"
        )
        for i in range(60):
            key = f"lesson/4/{i}"
            self.record(
                scope,
                key,
                "material",
                "Handout",
                "discriminator: file",
                parent="lesson/4",
            )
            self.record(
                scope, key + "/file/one", "attachment", f"Notes-{i}.pdf", "", parent=key
            )
        save_original(
            self.archive,
            "lms",
            scope,
            "lesson/4/0/file/one",
            "",
            "Notes-0.pdf",
            b"fixture",
        )
        queries = []
        self.archive.db.set_trace_callback(
            lambda q: queries.append(q) if "SELECT" in q.upper() else None
        )
        page = entry_details(self.archive, rid)
        self.archive.db.set_trace_callback(None)
        self.assertEqual(len(page["files"]), 60)
        self.assertTrue(page["files"][0]["saved"])
        self.assertLessEqual(len(queries), 8)
        self.archive.db.execute("DROP TABLE file_originals")
        old = entry_details(self.archive, rid)
        self.assertEqual(len(old["files"]), 60)
        self.assertFalse(any(f["saved"] for f in old["files"]))
