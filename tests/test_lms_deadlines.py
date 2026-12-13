"""A deadline check is a narrow on-demand operation, never a full LMS import."""

import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from cu_brief import cli, jobs, progress
from cu_brief.archive import Archive
from cu_brief.common import Problem, SessionExpired
from cu_brief.entry import entry_details
from cu_brief.sources import lms


class DeadlineCheckTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = Archive(tmp.name)
        self.db = self.archive.db
        self.addCleanup(self.db.close)
        self.api = Mock(base="https://my.cu.ru")
        self.tasks = {}
        self.dates = {}
        self.details = {}
        self.comments = [{"id": 23, "text": "Feedback"}]
        self.paths, self.events = [], []
        self.owner = threading.get_ident()
        self.clients = []
        self.responses = {}
        self.overlap = {}
        self.add(5)
        self.api.json.side_effect = self.get
        self.enterContext(patch.object(lms, "Api", side_effect=self.client))
        self.creds = self.enterContext(
            patch.object(jobs, "credentials", return_value={"base": self.api.base})
        )

    def client(self, base, creds):
        client = Mock(base=base)
        threads = set()
        self.clients.append((client, threads))

        def fetch(path, **params):
            threads.add(threading.get_ident())
            return self.get(path, **params)

        client.json.side_effect = fetch
        return client

    def feed(self, tasks, deadlines, detail=None):
        self.responses = {
            "/tasks/student": tasks,
            "/deadlines": deadlines,
            "/tasks/5": detail,
        }

    def add(self, i):
        self.tasks[i] = {
            "id": i,
            "state": "backlog",
            "deadline": "2031-02-02T10:00:00+03:00",
            "exercise": {"id": 110 + i, "name": f"Case {i}", "deadline": "2031-01-30"},
            "course": {"id": 3, "name": "Statistics", "isArchived": False},
            "longread": {"id": i + 10},
            "theme": {"id": 4},
        }
        self.details[i] = {**self.tasks[i], "description": f"Instructions {i}"}

    def get(self, path, **params):
        if threading.get_ident() == self.owner:
            self.assertFalse(self.db.in_transaction, "No database lock over HTTP")
        path = path.removeprefix(lms.ROOT)
        self.paths.append(path)
        if path in self.overlap:
            self.overlap[path].wait()
        if path in self.responses:
            result = self.responses[path]
            if isinstance(result, BaseException):
                raise result
            return result
        if path == "/tasks/student":
            return list(self.tasks.values())
        if path == "/deadlines":
            return list(self.dates.values())
        if path.endswith("/comments"):
            return self.comments
        return self.details[int(path.rsplit("/", 1)[1])]

    def collect(self, *, new=False):
        scan = self.archive.start("lms", new_only=new)
        lms.collect_work(
            scan,
            self.api,
            {5: (self.api.base + "/learn/exact", "Statistics")},
        )
        self.assertTrue(scan.finish())
        self.paths.clear()

    def check(self):
        with contextlib.redirect_stderr(io.StringIO()):
            return jobs.check_deadlines(self.archive, self.events.append)

    def record(self, i=5):
        return self.db.execute(
            "SELECT * FROM records WHERE scope=? AND key='task'", (f"task/{i}",)
        ).fetchone()

    def report(self):
        return self.db.execute("SELECT * FROM lms_deadlines").fetchone()

    def test_idle_uses_only_two_feeds_and_does_not_change_archive_freshness(self):
        self.collect()
        before = tuple(self.record())
        runs = list(self.db.execute("SELECT * FROM runs"))
        self.assertTrue(self.check())
        self.assertCountEqual(self.paths, ["/tasks/student", "/deadlines"])
        self.assertEqual(tuple(self.record()), before)
        self.assertEqual(list(self.db.execute("SELECT * FROM runs")), runs)
        self.assertEqual(self.events[0], {"sources": ["lms"]})
        self.assertEqual(
            self.events[-1], {"source": "lms", "stage": "done", "records": 0}
        )
        self.assertNotIn("Statistics", json.dumps(self.events))
        for client, threads in self.clients:
            client.http.close.assert_called_once()
            self.assertEqual(len(threads), 1)

    def test_feeds_and_changed_details_overlap_without_fetching_unchanged_work(self):
        self.add(6)
        self.add(7)
        self.collect()
        for i in (5, 7):
            self.tasks[i]["deadline"] = "2032-01-03"
        for paths in (("/tasks/student", "/deadlines"), ("/tasks/5", "/tasks/7")):
            gate = threading.Barrier(2, timeout=1.5)
            for path in paths:
                self.overlap[path] = gate
        self.assertTrue(self.check())
        self.assertCountEqual(self.paths, self.overlap.keys())
        self.assertEqual(len(self.clients), 2)
        self.assertEqual(len(set.union(*(threads for _, threads in self.clients))), 2)
        for client, threads in self.clients:
            self.assertEqual(len(threads), 1)
            client.http.close.assert_called_once()
        self.assertEqual(self.events[-1]["records"], 2)
        work = [e["work"] for e in self.events if "work" in e]
        self.assertIn({"unit": "tasks", "processed": 3, "total": 3}, work)
        self.assertIn({"unit": "revisions", "processed": 2, "total": 2}, work)
        self.assertEqual(self.record(5)["due"], "2032-01-03")
        self.assertEqual(self.record(7)["due"], "2032-01-03")

    def test_stop_during_last_changed_detail_preserves_deadlines_and_check_time(self):
        self.collect()
        before = tuple(self.record()), tuple(self.report())
        self.tasks[5]["deadline"] = "2032-01-03"
        stop = threading.Event()
        original = self.get

        def stop_after_detail(path, **params):
            result = original(path, **params)
            if path.endswith("/tasks/5"):
                stop.set()
            return result

        with (
            progress.stop_when(stop),
            patch.object(self, "get", side_effect=stop_after_detail),
            self.assertRaises(progress.StopRequested),
        ):
            self.check()
        self.assertEqual((tuple(self.record()), tuple(self.report())), before)
        self.assertFalse(self.db.in_transaction)
        for client, _ in self.clients:
            client.http.close.assert_called_once()

    def test_expired_second_read_aborts_all_staged_updates_and_closes_both_sessions(
        self,
    ):
        self.add(7)
        self.collect()
        before = tuple(self.record()), tuple(self.report())
        self.tasks[5]["deadline"] = self.tasks[7]["deadline"] = "2032-01-03"
        for path in ("/deadlines", "/tasks/7"):
            with self.subTest(path=path):
                self.responses = {path: SessionExpired("Expired")}
                self.assertFalse(self.check())
                self.assertTrue(self.events[-1]["sign_in_required"])
                self.assertEqual(self.events[-1]["records"], 0)
                self.assertEqual((tuple(self.record()), tuple(self.report())), before)
                self.assertFalse(self.db.in_transaction)
                for client, _ in self.clients:
                    client.http.close.assert_called_once()

    def test_edited_due_status_and_grade_preserve_links_related_rows_and_issues(self):
        self.add(6)
        self.collect()
        self.db.execute("INSERT INTO issues VALUES('lms','course/1','Earlier warning')")
        self.db.execute("UPDATE runs SET result='partial',success='2030-01-01'")
        self.db.execute("INSERT INTO scans VALUES('lms','unrelated','12','old')")
        previous = self.record()
        before = list(self.db.execute("SELECT * FROM scans"))
        original = self.db.execute(
            "SELECT id FROM records WHERE kind='comment' ORDER BY id"
        ).fetchall()
        self.tasks[5].update(state="evaluated", score=0)
        self.details[5].update(state="evaluated", score=0)
        self.dates[5] = {"id": 5, "deadline": "2031-02-03"}
        self.assertTrue(self.check())
        self.assertCountEqual(self.paths, ["/tasks/student", "/deadlines", "/tasks/5"])
        self.assertEqual(self.paths[-1], "/tasks/5")
        now = self.record()
        self.assertEqual((now["id"], now["url"]), (previous["id"], previous["url"]))
        self.assertEqual((now["due"], now["state"]), ("2031-02-03", "evaluated"))
        self.assertIn("Instructions 5", now["body"])
        self.assertIn("score: 0", now["body"])
        self.assertEqual(before, list(self.db.execute("SELECT * FROM scans")))
        self.assertEqual(
            original,
            self.db.execute(
                "SELECT id FROM records WHERE kind='comment' ORDER BY id"
            ).fetchall(),
        )
        self.assertEqual(
            tuple(self.db.execute("SELECT result,success FROM runs").fetchone()),
            ("partial", "2030-01-01"),
        )
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM issues").fetchone()[0], 1
        )
        self.assertEqual(self.events[-1]["records"], 1)
        self.assertEqual(self.report()["total"], 2)
        self.tasks[5]["score"] = self.details[5]["score"] = 9
        self.assertTrue(self.check())
        self.assertIn("score: 9", self.record()["body"])
        self.assertTrue(self.check())
        self.assertEqual(self.events[-1]["records"], 0)

    def test_personal_due_has_priority_archive_flag_and_detail_state_win(self):
        self.collect()
        self.assertEqual(self.record()["due"], self.tasks[5]["deadline"])
        self.tasks[5]["state"] = "processing"
        self.details[5]["state"] = "submitted"
        self.assertTrue(self.check())
        self.assertEqual(self.record()["state"], "submitted")
        self.tasks[5]["course"]["isArchived"] = True
        self.assertTrue(self.check())
        self.assertEqual(self.record()["state"], "archived")

    def test_preview_on_new_item_is_completed_by_an_ordinary_append(self):
        self.assertTrue(self.check())
        preview = self.record()
        self.assertEqual(preview["coverage"], "partial")
        self.assertEqual(preview["due"], self.tasks[5]["deadline"])
        self.assertCountEqual(self.paths, ["/tasks/student", "/deadlines"])
        self.assertEqual(self.report()["pending"], 1)
        self.assertTrue(
            entry_details(self.archive, preview["id"])["assignment_preview"]
        )
        self.assertFalse(list(self.db.execute("SELECT * FROM runs")))
        self.assertTrue(self.check())
        self.assertEqual(self.events[-1]["records"], 0)
        self.collect(new=True)
        self.assertEqual(self.record()["coverage"], "text")
        self.assertEqual(self.record()["id"], preview["id"])
        self.assertIn("Instructions", self.record()["body"])
        self.assertEqual(self.report()["pending"], 0)
        self.assertFalse(
            entry_details(self.archive, preview["id"])["assignment_preview"]
        )

    def test_append_reports_discrepancies_without_modifying_a_completed_task(self):
        self.collect()
        before = tuple(self.record())
        self.tasks[5]["deadline"] = "2032-04-07"
        self.collect(new=True)
        self.assertEqual(tuple(self.record()), before)
        self.assertEqual(self.report()["changed"], 1)
        self.assertTrue(self.check())
        self.assertEqual(self.report()["changed"], 0)
        self.assertEqual(self.record()["due"], "2032-04-07")

    def test_interrupted_downloads_resume_the_missing_siblings_on_the_next_append(self):
        for data, error, parent in (
            (self.details[5], progress.StopRequested(), "task"),
            (self.comments[0], SessionExpired("Expired"), "comment/23"),
        ):
            with self.subTest(parent=parent):
                data["files"] = [
                    {"filename": f"{parent}/{letter}.txt", "version": 1}
                    for letter in "abc"
                ]
                with (
                    patch.object(lms, "file_response", side_effect=[b"first", error]),
                    self.assertRaises(type(error)),
                ):
                    self.collect()
                sql = "SELECT id,coverage FROM records WHERE kind='attachment' AND parent=? ORDER BY title"
                before = list(self.db.execute(sql, (parent,)))
                self.assertEqual([r[1] for r in before], ["text", "pending", "pending"])
                with patch.object(lms, "file_response", return_value=b"more") as fetch:
                    self.collect(new=True)
                    self.collect(new=True)
                self.assertEqual(fetch.call_count, 2)
                self.assertEqual(
                    [tuple(r) for r in self.db.execute(sql, (parent,))],
                    [(r[0], "text") for r in before],
                )

    def test_only_absent_open_work_is_unconfirmed_and_never_deleted(self):
        self.add(6)
        self.tasks[6]["state"] = self.details[6]["state"] = "evaluated"
        self.collect()
        self.tasks.clear()
        self.assertFalse(self.check())
        self.assertEqual(self.report()["missing"], 1)
        self.assertEqual(self.events[-1]["stage"], "partial")
        self.assertIsNotNone(self.record())
        self.assertIsNotNone(self.record(6))

    def test_changed_task_with_new_file_remains_retryable_without_file_io(self):
        self.collect()
        self.tasks[5]["deadline"] = "2032-04-07"
        self.details[5]["attachments"] = [{"filename": "handout.pdf", "version": "2"}]
        with patch.object(lms, "store_files") as files:
            self.assertTrue(self.check())
            files.assert_not_called()
            self.assertEqual(self.record()["coverage"], "partial")
            self.collect(new=True)
            files.assert_called_once()
            self.assertEqual(self.record()["coverage"], "text")

    def test_late_failure_keeps_prior_rows_even_when_a_new_preview_is_ready(self):
        self.collect()
        self.add(1)
        previous = tuple(self.record())
        saved = tuple(self.report())
        self.tasks[5]["deadline"] = "2032-04-07"
        for error in (Problem("offline"), SessionExpired("Expired")):
            with self.subTest(error=type(error)):
                self.feed(list(self.tasks.values()), [], error)
                self.assertFalse(self.check())
                self.assertEqual(tuple(self.record()), previous)
                self.assertEqual(tuple(self.report()), saved)
                self.assertIsNone(self.record(1))
                self.assertEqual(self.events[-1]["stage"], "failed")
                self.assertEqual(
                    bool(self.events[-1].get("sign_in_required")),
                    isinstance(error, SessionExpired),
                )

    def test_rejects_bad_totals_duplicate_dates_missing_ids_and_wrong_details(self):
        self.collect()
        previous = tuple(self.record())
        task = self.tasks[5]
        for sequence in (
            [[task], [{"id": 5}, {"id": 5}]],
            [[task], [{"name": "Missing"}]],
            [[task], {"items": [], "paging": {"totalCount": 1}}],
            [[{"id": True}], []],
            [[{"id": 5}], []],
            [[dict(task, deadline="tomorrow!")], []],
            [[dict(task, deadline="2032-02-20")], [], {"id": 6}],
            [[dict(task, deadline="2032-02-20")], [], {}],
        ):
            with self.subTest(sequence=sequence):
                self.feed(*sequence)
                self.assertFalse(self.check())
                self.assertEqual(self.events[-1]["stage"], "failed")
                self.assertEqual(tuple(self.record()), previous)
                self.assertFalse(self.db.in_transaction)

    def test_archive_error_rolls_back_all_rows_and_report(self):
        self.collect()
        before = tuple(self.report())
        self.add(7)
        self.add(8)
        self.db.execute("""CREATE TRIGGER stop_writes BEFORE INSERT ON records WHEN new.scope='task/8'
          BEGIN SELECT RAISE(ABORT,'test failure'); END""")
        self.assertFalse(self.check())
        self.assertIsNone(self.record(7))
        self.assertEqual(self.events[-1]["records"], 0)
        self.assertEqual(tuple(self.report()), before)
        self.assertFalse(self.db.in_transaction)

    def test_source_lock_is_shared_and_never_starts_an_import(self):
        with jobs.maintenance(self.archive, "lms") as acquired:
            self.assertTrue(acquired)
            self.assertFalse(self.check())
        self.creds.assert_not_called()
        self.assertEqual(self.events[-1]["stage"], "busy")
        self.assertFalse(list(self.db.execute("SELECT * FROM runs")))

    def test_cli_progress_json_and_source_url_scope(self):
        with (
            patch.dict(os.environ, CU_BRIEF_HOME=str(self.archive.folder)),
            patch("sys.argv", ["cu-brief", "check-deadlines", "--progress-json"]),
            contextlib.redirect_stdout(io.StringIO()) as out,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(cli.main(), 0)
        lines = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(lines[-1], {"source": "lms", "stage": "done", "records": 1})
        self.assertTrue(any("work" in line for line in lines))
        self.creds.return_value = {"base": "https://other.invalid"}
        self.paths.clear()
        self.assertFalse(self.check())
        self.assertFalse(self.paths)

    def test_pre_upgrade_archive_does_not_fetch_unchanged_scores(self):
        for row in (self.tasks[5], self.details[5]):
            row["score"] = 0
        self.collect()
        self.db.execute("""UPDATE records SET version='',body='task: id: 5
state: backlog
score: 0
exercise: id: 73
score: 10' WHERE key='task'""")
        self.assertTrue(self.check())
        self.assertCountEqual(self.paths, ["/tasks/student", "/deadlines"])
        self.assertEqual(self.events[-1]["records"], 0)

    def test_empty_detail_or_lost_metadata_cannot_erase_a_prior_task(self):
        self.collect()
        previous = tuple(self.record())
        for detail in ({"id": 5}, {"id": 5, "state": "new", "exercise": []}):
            self.feed(
                [dict(self.tasks[5], deadline="2032-04-04")],
                [],
                detail,
            )
            self.assertFalse(self.check())
            self.assertEqual(tuple(self.record()), previous)
        self.feed(
            [{"id": 5, "state": "backlog"}],
            [],
            self.details[5],
        )
        self.assertFalse(self.check())
        self.assertEqual(tuple(self.record()), previous)

    def test_credential_error_reports_sign_in_but_not_for_a_transient_outage(self):
        from cu_brief.auth import MissingCredentials

        for error, expected in (
            (MissingCredentials("missing"), True),
            (Problem("network"), False),
        ):
            self.creds.side_effect = error
            self.assertFalse(self.check())
            self.assertEqual(self.events[-1].get("sign_in_required", False), expected)
            self.assertFalse(self.paths)
