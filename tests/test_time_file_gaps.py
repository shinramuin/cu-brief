"""Deleted Time files should not keep replaying entire channel histories."""

import tempfile
import unittest
from unittest.mock import Mock, patch

from cu_brief import common
from cu_brief.archive import Archive
from cu_brief.library import original_path
from cu_brief.sources import time

CID = "c" * 26
PID = "p" * 26
FID = "f" * 26
KEY = PID + "/file/" + FID
INFO = {"id": FID, "post_id": PID, "name": "worksheet.txt", "update_at": 23}
POST = {"id": PID, "channel_id": CID, "message": "Homework", "file_ids": [FID]}


def fault(code):
    return common.HttpProblem(code, f"Source returned HTTP {code}")


class TimeFileGapsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.archive = Archive(folder.name)
        self.addCleanup(self.archive.db.close)
        self.db = self.archive.db
        self.api = Mock()
        self.enterContext(patch.object(time, "Api", return_value=self.api))
        self.api.json.side_effect = self.read
        self.api.request.return_value = b"worksheet evidence"
        self.member = True
        self.posts = {PID: POST}
        self.file_info = fault(404)
        self.file_calls = 0
        self.since = []

    def read(self, path, **params):
        if path.endswith("/users/me"):
            return {"id": "me", "username": "student"}
        if path.endswith("/users/me/teams"):
            return []
        if path.endswith("/users/me/channels"):
            return [{"id": CID, "type": "P", "name": "lectures"}] if self.member else []
        if path.endswith("/posts"):
            self.since.append(params.get("since"))
            posts = {} if params.get("before") else self.posts
            return {"posts": posts, "order": list(posts)}
        if path == f"/api/v4/files/{FID}/info":
            self.file_calls += 1
            if isinstance(self.file_info, Exception):
                raise self.file_info
            return self.file_info
        raise AssertionError("Unexpected endpoint")

    def refresh(self, *, new_only=True):
        scan = self.archive.start("time", content="text", new_only=new_only)
        time.sync(scan, {}, full=not new_only)
        return scan.finish()

    def due(self):
        self.db.execute("UPDATE time_file_retries SET retry_after=0")

    def rows(self):
        return list(
            self.db.execute(
                "SELECT id,coverage,title FROM records WHERE kind='attachment'"
            )
        )

    def test_file_404_preserves_message_checkpoint_and_honors_cooldown(self):
        self.assertTrue(self.refresh(new_only=False))
        status = self.archive.status()["time"]
        self.assertEqual(status["completed_scopes"], 1)
        self.assertEqual(status["unavailable_files"], 1)
        self.assertEqual(status["issues"], [])
        self.assertEqual(self.file_calls, 1)
        rid = self.rows()[0]["id"]
        self.assertEqual(self.rows()[0]["coverage"], "unavailable")
        self.assertTrue(self.refresh())
        self.assertIsNotNone(self.since[-1])
        self.assertEqual(self.file_calls, 1)
        self.assertTrue(self.refresh(new_only=False))
        self.assertEqual(self.file_calls, 2)
        self.assertEqual(self.rows()[0]["id"], rid)
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(self.archive.search("Homework")[0]["kind"], "message")

    def test_retry_repairs_file_even_if_parent_no_longer_in_delta(self):
        self.refresh(new_only=False)
        rid = self.rows()[0]["id"]
        self.posts = {}
        self.file_info = INFO
        self.due()
        self.assertTrue(self.refresh())
        self.assertEqual(self.file_calls, 2)
        self.assertEqual(tuple(self.rows()[0]), (rid, "text", "worksheet.txt"))
        self.assertEqual(self.archive.search("evidence")[0]["id"], rid)
        self.assertTrue(original_path(self.archive, "time", CID, KEY, 23))
        self.assertEqual(self.archive.status()["time"]["unavailable_files"], 0)
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM time_file_retries").fetchone()[0], 0
        )
        self.assertTrue(self.refresh())
        self.assertEqual(self.file_calls, 2)

    def test_missing_bytes_410_are_deferred_once_and_not_retried_after_leaving(self):
        self.posts = {PID: dict(POST, metadata={"files": [INFO]})}
        self.api.request.side_effect = fault(410)
        self.assertTrue(self.refresh(new_only=False))
        self.assertEqual(self.rows()[0]["title"], "worksheet.txt")
        self.assertTrue(self.refresh())
        self.assertEqual(self.api.request.call_count, 1)
        self.due()
        self.member = False
        self.assertTrue(self.refresh())
        self.assertEqual(self.file_calls, 0)
        self.assertEqual(self.api.request.call_count, 1)
        self.assertEqual(self.archive.status()["time"]["unavailable_files"], 0)

    def test_only_confirmed_missing_files_can_advance_the_cursor(self):
        for code in [403, 429, 503]:
            with self.subTest(code=code):
                self.file_info = fault(code)
                self.assertFalse(self.refresh(new_only=False))
                self.assertFalse(self.db.execute("SELECT 1 FROM scans").fetchone())
                self.assertEqual(self.archive.status()["time"]["result"], "partial")
        self.file_info = common.SessionExpired("Account expired")
        with self.assertRaises(common.SessionExpired):
            self.refresh(new_only=False)

    def test_a_recovered_old_gap_is_verified_and_retains_its_archive_id(self):
        scan = self.archive.start("time")
        scan.put(CID, PID, "message", "Homework")
        detail = "/api/v4/files/{id}/info: Source returned HTTP 404"
        scan.put(
            CID,
            KEY,
            "attachment",
            "Time attachment",
            detail,
            parent=PID,
            coverage="unavailable",
        )
        scan.complete(CID, "20000")
        scan.issue(CID + "/file/" + KEY, detail)
        scan.finish()
        rid = self.rows()[0]["id"]
        self.posts = {}
        self.file_info = dict(INFO, post_id="m" * 26)
        self.assertFalse(self.refresh())
        self.api.request.assert_not_called()
        self.file_info = INFO
        self.assertTrue(self.refresh())
        self.assertEqual(tuple(self.rows()[0]), (rid, "text", "worksheet.txt"))
        self.assertFalse(self.archive.status()["time"]["issues"])

    def test_saved_copy_is_not_replaced_by_a_missing_file(
        self,
    ):
        self.file_info = INFO
        self.assertTrue(self.refresh(new_only=False))
        self.file_info = fault(404)
        self.assertFalse(self.refresh(new_only=False))
        self.assertEqual(self.rows()[0]["coverage"], "text")
        self.assertTrue(original_path(self.archive, "time", CID, KEY, 23))

    def test_removed_post_never_resurrects_from_retry_queue(self):
        self.refresh(new_only=False)
        self.posts = {}
        self.due()
        self.assertTrue(self.refresh(new_only=False))
        self.assertEqual(self.rows(), [])
        self.assertTrue(self.refresh())
        self.assertEqual(self.file_calls, 1)
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM time_file_retries").fetchone()[0], 0
        )

    def test_redacted_api_error_preserves_http_status_for_the_time_reader(self):
        from requests import Response

        client = Mock()
        value = Response()
        value.status_code = 404
        value._content_consumed = True
        client.request.return_value = value
        with patch.object(common, "session", return_value=client):
            api = common.Api(common.TIME, {"agent": "test", "cookie": "test"})
            with self.assertRaises(common.HttpProblem) as issue:
                api.json(f"/api/v4/files/{FID}/info")
        self.assertEqual(issue.exception.status, 404)
        self.assertNotIn(FID, str(issue.exception))

    def test_removed_attachment_on_returned_post_is_not_replayed_as_a_missing_delta(
        self,
    ):
        self.refresh(new_only=False)
        self.due()
        self.file_info = INFO
        self.posts = {PID: dict(POST, file_ids=[])}
        self.assertTrue(self.refresh())
        self.posts = {}
        self.assertTrue(self.refresh())
        self.assertEqual(self.file_calls, 1)
        self.api.request.assert_not_called()

    def test_repeated_delta_in_the_cooldown_does_not_repeat_the_request(self):
        from cu_brief.sources.time_files import FileGaps

        self.refresh(new_only=False)
        scan = self.archive.start("time", new_only=True, content="text")
        gaps = FileGaps(scan, full=False)
        self.assertTrue(gaps.skip(CID, PID, FID))
        self.assertTrue(gaps.skip(CID, PID, FID))
        self.assertFalse(gaps.due(CID))

    def test_time_repair_queue_uses_sparse_missing_index(self):
        from cu_brief.sources.time_files import FileGaps

        statements = []
        self.db.set_trace_callback(statements.append)
        try:
            FileGaps(self.archive.start("time", new_only=True), full=False)
        finally:
            self.db.set_trace_callback(None)
        query = next(s for s in statements if "time_file_retries" in s)
        plan = list(self.db.execute("EXPLAIN QUERY PLAN " + query))
        self.assertIn("by_missing_attachment", str([r[-1] for r in plan]))

    def test_only_a_complete_link_check_clears_the_old_link_error(self):
        from cu_brief.linked_files import PREFIX, sync_links

        scan = self.archive.start("time")
        self.db.execute("INSERT INTO channels VALUES (?,1)", (CID,))
        scan.put(CID, PID, "message", "Study", PREFIX + "assignment.txt")
        scan.issue("linked files", "1 university-hosted file links unavailable")
        scan.issue(CID, "Separate thread issue")
        scan.finish()

        def scopes():
            return {r["scope"] for r in self.archive.status()["time"]["issues"]}

        self.assertEqual(
            sync_links(self.archive, "time", limit=0, new_only=True)["pending"], 1
        )
        self.assertIn("linked files", scopes())
        with patch("cu_brief.linked_files.download", side_effect=fault(503)):
            self.assertEqual(
                sync_links(self.archive, "time", new_only=True)["failed"], 1
            )
        self.assertIn("linked files", scopes())
        with patch("cu_brief.linked_files.download", return_value=b"public task"):
            self.assertEqual(
                sync_links(self.archive, "time", new_only=True)["saved"], 1
            )
        self.assertEqual(scopes(), {CID})
