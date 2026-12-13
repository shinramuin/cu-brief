import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch

from cu_brief.archive import Archive
from cu_brief.common import Problem
from cu_brief.library import original_path
from cu_brief.sources import time

ROOT = "r" * 26
REPLY = "p" * 26
CID = "c" * 26
FID = "f" * 26


class TimeThreadTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = Archive(tmp.name)
        self.addCleanup(self.archive.db.close)
        self.scan = self.archive.start("time")
        self.scan.put(CID, "channel", "channel", "Channel")
        self.scan.put(CID, ROOT, "message", "old")
        self.scan.put(CID, "untouched", "message", "evidence")
        self.scan.complete(CID, cursor="123")
        self.scan.issue("other", "existing issue")
        self.api = Mock()
        self.posts = {
            ROOT: {
                "id": ROOT,
                "channel_id": CID,
                "message": "Task",
                "user_id": "me",
                "create_at": 123,
            },
            REPLY: {
                "id": REPLY,
                "channel_id": CID,
                "root_id": ROOT,
                "message": "Here",
                "user_id": "me",
                "file_ids": [FID],
            },
        }
        self.routes = {
            "/posts/" + REPLY: self.posts[REPLY],
            "/posts/" + ROOT + "/thread": {"posts": self.posts},
            "/channels/" + CID: {
                "id": CID,
                "name": "course",
                "display_name": "Class",
                "team_id": "team",
            },
            "/teams/team": {"name": "university"},
            "/users/me": {"id": "me", "username": "student"},
            "/files/" + FID + "/info": {
                "id": FID,
                "name": "prompt.txt",
                "update_at": "1",
            },
        }
        self.api.json.side_effect = lambda path, **params: self.routes[
            path.removeprefix(time.ROOT)
        ]
        resp = MagicMock(headers={}, status_code=200)
        resp.__enter__.return_value = resp
        resp.iter_content.return_value = [b"original rubric"]
        self.api.request.return_value = resp

    def test_import_saves_original_and_preserves_sync_state_and_seen(self):
        before = [
            list(map(tuple, self.archive.db.execute("SELECT * FROM " + table)))
            for table in ("issues", "runs", "scans")
        ]
        with patch.object(time, "Api", return_value=self.api):
            result = time.refresh_thread(self.archive, {}, REPLY)
            time.refresh_thread(self.archive, {}, REPLY)
        self.assertEqual(self.api.request.call_count, 1)
        self.assertEqual(result["posts"], 2)
        path = original_path(self.archive, "time", CID, REPLY + "/file/" + FID, "1")
        self.assertEqual(path.read_bytes(), b"original rubric")
        self.assertEqual(self.archive.search("rubric")[0]["kind"], "attachment")
        after = [
            list(map(tuple, self.archive.db.execute("SELECT * FROM " + table)))
            for table in ("issues", "runs", "scans")
        ]
        self.assertEqual(before, after)
        self.scan.complete(CID, "124")
        self.assertEqual(
            self.archive.db.execute("SELECT COUNT(*) FROM records").fetchone()[0], 5
        )

    def test_rejects_mismatched_response_before_any_writes(self):
        self.posts[REPLY]["channel_id"] = "other"
        with (
            patch.object(time, "Api", return_value=self.api),
            self.assertRaises(Problem),
        ):
            time.refresh_thread(self.archive, {}, REPLY)
        self.assertEqual(
            self.archive.db.execute("SELECT COUNT(*) FROM records").fetchone()[0], 3
        )

    def test_missing_post_in_thread_order_rejects_targeted_refresh_before_download(
        self,
    ):
        thread = self.routes["/posts/" + ROOT + "/thread"]
        thread["order"] = [ROOT, REPLY, "m" * 26]
        with (
            patch.object(time, "Api", return_value=self.api),
            self.assertRaises(Problem),
        ):
            time.refresh_thread(self.archive, {}, REPLY)
        self.api.request.assert_not_called()

    def test_targeted_reader_stops_on_a_partial_or_inconsistent_thread(self):
        thread = self.routes["/posts/" + ROOT + "/thread"]
        for field in ("next_post_id", "missing_reply", "wrong_chat"):
            with (
                self.subTest(field=field),
                patch.object(time, "Api", return_value=self.api),
            ):
                thread["next_post_id"] = "next" if field == "next_post_id" else ""
                self.posts[ROOT]["reply_count"] = 2 if field == "missing_reply" else 1
                self.routes["/channels/" + CID]["id"] = (
                    "elsewhere" if field == "wrong_chat" else CID
                )
                with self.assertRaises(Problem):
                    time.refresh_thread(self.archive, {}, REPLY)
                self.assertEqual(
                    self.archive.db.execute("SELECT count(*) FROM records").fetchone()[
                        0
                    ],
                    3,
                )
                self.api.request.assert_not_called()
