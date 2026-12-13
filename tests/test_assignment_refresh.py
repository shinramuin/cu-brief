"""One student task can be completed in place without importing a whole course."""

import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from cu_brief import cli, jobs
from cu_brief.archive import Archive, Scan
from cu_brief.common import Problem, SessionExpired, render
from cu_brief.entry import entry_details
from cu_brief.progress import StopRequested, stop_when
from cu_brief.sources import lms


class AssignmentRefreshTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = Archive(tmp.name)
        self.db = self.archive.db
        self.addCleanup(self.db.close)
        self.api = Mock(base="https://my.cu.ru")
        self.get_file = self.enterContext(
            patch.object(lms, "file_response", return_value=b"rubric")
        )
        self.creds = self.enterContext(
            patch.object(jobs, "credentials", return_value={"base": self.api.base})
        )
        self.clients = []
        self.enterContext(patch.object(lms, "Api", side_effect=self.client))
        self.events = []
        self.paths = []
        self.f = {
            "filename": "class/handout.txt",
            "version": "v1",
            "name": "Directions.txt",
        }
        self.task = {
            "id": 123,
            "state": "backlog",
            "course": {"id": 7, "name": "English"},
            "longread": {"id": 9},
            "theme": {"id": 3},
            "exercise": {"id": 8, "name": "Workshop", "deadline": "2030-01-02"},
            "deadline": "2030-01-03",
            "description": "Personal task",
            "attachments": [self.f],
        }
        self.comments = [
            {
                "id": 11,
                "taskId": 123,
                "text": "Check the rubric",
                "attachments": [{"filename": "feedback.txt", "version": "v1"}],
            }
        ]
        self.materials = [
            {
                "id": 3,
                "name": "Unrelated",
                "taskId": 789,
                "attachments": [{"filename": "private.txt", "version": "1"}],
            },
            {
                "id": 8,
                "name": "Workshop",
                "taskId": 123,
                "description": "Turn in your report",
                "attachments": [self.f],
            },
        ]
        self.responses = {
            "/tasks/123": self.task,
            "/tasks/123/comments": self.comments,
            "/longreads/9/materials": self.materials,
        }
        self.api.json.side_effect = self.get
        scan = Scan(self.archive, "lms")
        scan.put(
            "task/123",
            "task",
            "assignment",
            "Preview",
            render({"task": self.task}),
            self.api.base + "/learn/longreads/9",
            due="2030-01-01",
            channel="English",
            coverage="partial",
        )
        scan.put(
            "task/123",
            "comment/7",
            "comment",
            "Earlier comment",
            "Hello",
            parent="task",
        )
        scan.put("task/99", "task", "assignment", "Other", "Do not change")
        self.db.execute("INSERT INTO lms_deadlines VALUES (1,'old',2,1,1,1)")
        self.db.execute(
            "INSERT INTO runs VALUES ('lms','old','partial','earlier','problem')"
        )
        self.db.execute("INSERT INTO scans VALUES ('lms','task/123','old','time')")
        self.db.execute("INSERT INTO issues VALUES ('lms','course/2','Old issue')")
        self.id = self.task_row()["id"]

    def task_row(self):
        return self.db.execute(
            "SELECT * FROM records WHERE scope='task/123' AND key='task'"
        ).fetchone()

    def client(self, base, credentials):
        client = self.api if not self.clients else Mock(base=base)
        client.json.side_effect = self.get
        self.clients.append(client)
        return client

    def get(self, path, **params):
        if threading.current_thread() is threading.main_thread():
            self.assertFalse(self.db.in_transaction)
        path = path.removeprefix(lms.ROOT)
        self.paths.append(path)
        res = self.responses[path]
        if isinstance(res, Exception):
            raise res
        return res

    def refresh(self, i=None, content="text"):
        with contextlib.redirect_stderr(io.StringIO()):
            return jobs.refresh_assignment(
                self.archive, self.id if i is None else i, content, self.events.append
            )

    def test_targeted_refresh_overlaps_task_and_comments_then_checks_materials(self):
        owner = threading.get_ident()
        barrier = threading.Barrier(2, timeout=1.5)
        workers = {}
        original = self.get

        def paired(path, **params):
            route = path.removeprefix(lms.ROOT)
            workers[route] = threading.get_ident()
            if route.startswith("/tasks/"):
                barrier.wait()
            return original(path, **params)

        with patch.object(self, "get", side_effect=paired):
            self.assertTrue(self.refresh())
        self.assertEqual(len(self.clients), 2)
        for client in self.clients:
            client.http.close.assert_called_once()
        self.assertEqual(workers["/tasks/123"], owner)
        self.assertNotEqual(workers["/tasks/123/comments"], owner)
        self.assertEqual(workers["/longreads/9/materials"], owner)
        self.assertEqual(self.paths[-1], "/longreads/9/materials")

    def test_stop_after_last_read_preserves_previous_task_and_pending_files(self):
        prior = tuple(self.task_row())
        stop = threading.Event()
        original = self.get

        def read(path, **params):
            result = original(path, **params)
            if path.endswith("/materials"):
                stop.set()
            return result

        with (
            patch.object(self, "get", side_effect=read),
            stop_when(stop),
            self.assertRaises(StopRequested),
        ):
            self.refresh()
        self.assertEqual(prior, tuple(self.task_row()))
        self.assertFalse(self.archive.search("Turn in your report"))
        self.get_file.assert_not_called()
        for client in self.clients:
            client.http.close.assert_called_once()

    def test_fetches_only_one_task_matching_exercise_and_comments(self):
        history = [
            list(self.db.execute("SELECT * FROM " + t))
            for t in ("runs", "scans", "issues")
        ]
        self.assertTrue(self.refresh())
        self.assertCountEqual(self.paths, self.responses.keys())
        self.api.http.close.assert_called_once()
        r = self.task_row()
        self.assertEqual(
            (r["id"], r["state"], r["due"], r["title"], r["coverage"]),
            (self.id, "backlog", "2030-01-03", "Workshop", "text"),
        )
        self.assertIn("/courses/view/actual/7/themes/3/longreads/9", r["url"])
        detail = entry_details(self.archive, self.id)
        self.assertFalse(detail["assignment_preview"])
        self.assertIn("Turn in your report", detail["description"])
        self.assertIn("Personal task", detail["description"])
        self.assertEqual(len(detail["comments"]), 2)
        self.assertEqual(len(detail["files"]), 2)
        self.assertTrue(all(f["saved"] for f in detail["files"]))
        self.assertEqual(self.get_file.call_count, 2)
        self.assertFalse(self.archive.search("Unrelated"))
        self.assertTrue(self.archive.search("Do not change"))
        self.assertEqual(
            history,
            [
                list(self.db.execute("SELECT * FROM " + t))
                for t in ("runs", "scans", "issues")
            ],
        )
        self.assertEqual(
            tuple(self.db.execute("SELECT * FROM lms_deadlines").fetchone()),
            (1, "old", 2, 1, 1, 0),
        )
        self.assertEqual(self.events[-1]["stage"], "done")
        self.assertNotIn("Workshop", json.dumps(self.events))
        self.assertIn("files", [e.get("stage") for e in self.events])
        self.assertEqual(detail["assignment_header"]["due"], "2030-01-03")
        self.assertEqual(detail["assignment_header"]["title"], "Workshop")

    def test_repeated_refresh_updates_status_and_preserves_every_local_id(self):
        self.assertTrue(self.refresh())
        old = list(self.db.execute("SELECT id,scope,key FROM records ORDER BY id"))
        self.task.update(state="evaluated", score=9)
        self.comments[0]["text"] = "Graded"
        self.assertTrue(self.refresh())
        self.assertEqual(self.get_file.call_count, 2)
        self.assertEqual(
            old, list(self.db.execute("SELECT id,scope,key FROM records ORDER BY id"))
        )
        self.assertEqual(self.task_row()["state"], "evaluated")
        self.assertEqual(self.archive.search("Graded")[0]["kind"], "comment")
        self.assertNotIn("listing:", self.task_row()["body"])

    def test_does_not_fetch_arbitrary_ids_or_non_assignment_records(self):
        for i in [0, -5, 2, 123, 734562]:
            self.assertFalse(self.refresh(i))
            self.assertEqual(self.events[-1]["stage"], "failed")
        self.assertEqual(self.paths, [])
        self.creds.assert_not_called()

    def test_busy_or_unexpected_identity_never_overwrites_previous_content(self):
        initial = tuple(self.task_row())
        with jobs.maintenance(self.archive, "lms"):
            self.assertFalse(self.refresh())
            self.assertEqual(self.events[-1]["stage"], "busy")
            self.creds.assert_not_called()
        for key, value in (
            ("id", 124),
            ("exercise", {"id": 9, "name": "Other"}),
            ("course", {"id": 555}),
            ("longread", {"id": 444}),
        ):
            self.responses["/tasks/123"] = {**self.task, key: value}
            self.assertFalse(self.refresh())
            self.assertEqual(self.events[-1]["stage"], "failed")
            self.assertEqual(initial, tuple(self.task_row()))
        self.get_file.assert_not_called()

    def test_comment_or_material_of_another_task_is_never_imported(self):
        for row in (self.comments[0], self.materials[1]):
            with patch.dict(row, taskId=888):
                self.assertFalse(self.refresh())
                self.assertEqual(self.task_row()["coverage"], "partial")
                self.assertFalse(self.archive.search("Turn in your report"))
        self.get_file.assert_not_called()

    def test_transient_or_auth_failure_leaves_the_previous_details(self):
        self.assertTrue(self.refresh())
        initial = tuple(self.task_row())
        self.task["state"] = "done"
        for error, required in (
            (Problem("down"), False),
            (SessionExpired("reauth"), True),
        ):
            self.responses["/tasks/123/comments"] = error
            self.assertFalse(self.refresh())
            self.assertEqual(self.events[-1].get("sign_in_required", False), required)
            self.assertEqual(initial, tuple(self.task_row()))

    def test_unavailable_file_is_a_partial_result_and_can_be_repaired(self):
        self.get_file.side_effect = Problem("unavailable")
        self.assertFalse(self.refresh())
        self.assertEqual(self.events[-1]["stage"], "partial")
        self.assertIn("Personal task", self.task_row()["body"])
        self.assertEqual(self.task_row()["coverage"], "partial")
        self.get_file.side_effect = None
        self.assertTrue(self.refresh())
        self.assertEqual(self.task_row()["coverage"], "text")
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM issues").fetchone()[0], 1
        )

    def test_cli_uses_selected_content_and_streams_one_scoped_operation(self):
        with (
            patch.dict(os.environ, CU_BRIEF_HOME=str(self.archive.folder)),
            patch(
                "sys.argv",
                [
                    "cu-brief",
                    "refresh-assignment",
                    str(self.id),
                    "--progress-json",
                    "--content",
                    "ocr",
                ],
            ),
            contextlib.redirect_stdout(io.StringIO()) as out,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(cli.main(), 0)
        events = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(events[0], {"sources": ["lms"]})
        self.assertEqual(events[-1]["stage"], "done")
        self.assertTrue(
            all(
                s[0].startswith("parse:ocr")
                for s in self.db.execute(
                    "SELECT state FROM records WHERE kind='attachment'"
                )
            )
        )

    def test_uuid_comment_identity_and_interrupted_file_work_survive_append(self):
        uid = "0f5a078a-c3a5-4db4-b459-ef688b8824b4"
        self.comments[0]["id"] = uid
        self.get_file.side_effect = SessionExpired("reauth")
        self.assertFalse(self.refresh())
        self.assertTrue(self.events[-1]["sign_in_required"])
        self.assertEqual(self.task_row()["coverage"], "partial")
        comment_key = "comment/" + uid
        attachment = self.db.execute(
            "SELECT id,coverage FROM records WHERE scope='task/123' AND parent=?",
            (comment_key,),
        ).fetchone()
        self.assertIsNotNone(attachment)
        self.assertEqual(attachment["coverage"], "pending")
        self.get_file.side_effect = None
        self.responses["/tasks/student"] = [self.task]
        self.responses["/deadlines"] = []
        scan = self.archive.start("lms", new_only=True, content="text")
        lms.collect_work(scan, self.api, {})
        self.assertTrue(scan.finish())
        saved = self.db.execute(
            "SELECT id,coverage FROM records WHERE parent=?", (comment_key,)
        ).fetchone()
        self.assertEqual(tuple(saved), (attachment["id"], "text"))
