import hashlib
import tempfile
import unittest

from cu_brief.archive import Archive
from cu_brief.submission_evidence import submission_evidence


class SubmissionEvidenceTest(unittest.TestCase):
    def setUp(self):
        path = tempfile.TemporaryDirectory()
        self.addCleanup(path.cleanup)
        self.archive = Archive(path.name)
        self.addCleanup(self.archive.db.close)
        self.lms = self.archive.start("lms")
        self.url = "https://my.centraluniversity.ru/learn/courses/view/actual/3/themes/5/longreads/4"
        self.header = "task: id: 8\nexercise: id: 6\ncourse: id: 3\nlongread: id: 4\n"
        self.lms.put(
            "course/3",
            "lesson/4/6",
            "material",
            "Case",
            "type: coding\ndeadline: 2026-12-14T07:00:00+00:00\ntaskId: 8",
            self.url,
            parent="lesson/4",
        )

    def get(self, body):
        self.lms.put(
            "task/8",
            "task",
            "assignment",
            "Case",
            body,
            self.url,
            due="2026-12-13T07:00:00+00:00",
        )
        row = self.archive.db.execute(
            "select * from records where kind='assignment'"
        ).fetchone()
        return submission_evidence(self.archive, row)

    def test_file_roles_and_deadlines(self):
        for parent, path in [
            ("task", "exercise/6/case.pdf"),
            ("task", "tasks/8/solutions/case.pdf"),
            ("comment/abc", "comments/screenshot.pdf"),
        ]:
            key = parent + "/file/" + hashlib.sha256(path.encode()).hexdigest()[:32]
            self.lms.put(
                "task/8", key, "attachment", path.split("/")[-1], parent=parent
            )
        body = (
            self.header
            + "attachments: name: case.pdf\nfilename: exercise/6/case.pdf\nsolution: type: coding\nattachments: name: case.pdf\nfilename: tasks/8/solutions/case.pdf\nlisting: id: 8"
        )
        data = self.get(body)
        self.assertEqual(data["submission_status"], "recorded")
        self.assertEqual(len(data["uploaded_files"]), 1)
        self.assertNotEqual(
            data["uploaded_files"][0]["record_id"],
            data["reference_files"][0]["record_id"],
        )
        self.assertEqual(len(data["comment_files"]), 1)
        self.assertTrue(data["deadline_conflict"])

    def test_related_messages_require_explicit_link_and_unambiguous_exercise(self):
        scan = self.archive.start("time")
        for key, text in [
            ("1", self.url),
            ("2", "https://evil.example/learn/tasks/8"),
            ("3", self.url + "0"),
            ("4", "https://my.centraluniversity.ru/learn/tasks/8"),
            ("5", "Here\nmetadata: " + self.url),
        ]:
            scan.put("chat", key, "message", key, text)
        result = self.get(self.header)
        self.assertEqual(result["submission_status"], "unconfirmed")
        self.assertEqual({r["title"] for r in result["linked_messages"]}, {"1", "4"})
        self.lms.put(
            "course/3",
            "lesson/4/7",
            "material",
            "Other",
            "type: coding\ntaskId: 9",
            self.url,
            parent="lesson/4",
        )
        self.assertEqual(
            [r["title"] for r in self.get(self.header)["linked_messages"]], ["4"]
        )

    def test_equal_deadline_instants_and_duplicate_reference_file(self):
        path = "exercise/6/case.pdf"
        digest = hashlib.sha256(path.encode()).hexdigest()[:32]
        for scope, parent in [("task/8", "task"), ("course/3", "lesson/4/6")]:
            self.lms.put(
                scope,
                parent + "/file/" + digest,
                "attachment",
                "case.pdf",
                parent=parent,
            )
        self.lms.put(
            "course/3",
            "lesson/4/6",
            "material",
            "Case",
            "deadline: 2026-12-13T10:00:00+03:00",
            self.url,
            parent="lesson/4",
        )
        result = self.get(
            self.header + "attachments: name: case.pdf\nfilename: " + path
        )
        self.assertFalse(result["deadline_conflict"])
        self.assertEqual(len(result["reference_files"]), 1)
