"""Time profile reuse is local, scoped to the viewer and bounded."""

import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from cu_brief.archive import Archive
from cu_brief.common import Problem, SessionExpired
from cu_brief.sources import time


class TimeAuthorTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = Archive(tmp.name)
        self.db = self.archive.db
        self.addCleanup(self.db.close)
        self.clock = 1_800_000_000
        self.account = "viewer"
        self.owner = "peer"
        self.profile = {"username": "tutor", "id": self.owner, "extra": "irrelevant"}
        self.api = Mock()
        self.api.json.side_effect = self.respond
        self.enterContext(patch.object(time, "Api", return_value=self.api))
        self.enterContext(
            patch.object(time.time, "time", side_effect=lambda: self.clock)
        )
        self.calls = []
        self.post = 0

    def respond(self, path, **params):
        self.assertFalse(self.db.in_transaction)
        path = path.removeprefix(time.ROOT)
        if path == "/users/me":
            return {"id": self.account, "username": "student"}
        if path == "/users/me/teams":
            return []
        if path == "/users/" + self.account + "/channels":
            return [{"id": "room", "type": "P", "name": "course"}]
        if path == "/channels/room/posts":
            if params.get("before"):
                return {"posts": {}, "order": []}
            pid = str(self.post)
            return {
                "posts": {pid: {"message": "Homework " + pid, "user_id": self.owner}},
                "order": [pid],
            }
        if path == "/users/" + self.owner:
            self.calls.append(path)
            if isinstance(self.profile, Exception):
                raise self.profile
            return self.profile
        self.fail(path)

    def sync(self, *, new_only=True):
        self.post += 1
        scan = self.archive.start("time", content="text", new_only=new_only)
        time.sync(scan, {}, full=not new_only)
        self.assertTrue(scan.finish())
        return self.db.execute(
            "SELECT author FROM records WHERE scope='room' AND key=?", (str(self.post),)
        ).fetchone()[0]

    def test_only_new_uses_recent_verified_name_across_archive_reopens(self):
        self.assertEqual(self.sync(), "tutor")
        self.db.close()
        self.archive = Archive(self.archive.folder)
        self.db = self.archive.db
        self.addCleanup(self.db.close)
        self.profile["username"] = "new.tutor"
        self.clock += 86_399
        self.assertEqual(self.sync(), "tutor")
        self.assertEqual(len(self.calls), 1)
        self.clock += 1
        self.assertEqual(self.sync(), "new.tutor")
        self.assertEqual(len(self.calls), 2)
        self.profile["username"] = "changed"
        self.assertEqual(self.sync(new_only=False), "changed")
        self.assertEqual(self.sync(), "changed")
        self.assertEqual(len(self.calls), 3)
        row = tuple(self.db.execute("SELECT * FROM time_authors").fetchone())
        self.assertEqual(len(row), 3)
        self.assertIsInstance(row[0], bytes)
        self.assertEqual(len(row[0]), 32)
        self.assertEqual(row[1:], ("changed", self.clock))

    def test_no_reuse_across_accounts_or_after_clock_rollback(self):
        self.assertEqual(self.sync(), "tutor")
        self.account = "another"
        self.profile["username"] = "elsewhere"
        self.assertEqual(self.sync(), "elsewhere")
        self.clock -= 60
        self.profile["username"] = "latest"
        self.assertEqual(self.sync(), "latest")
        self.assertEqual(len(self.calls), 3)

    def test_no_cache_for_missing_or_wrong_identity_or_failed_profile(self):
        for profile in (
            Problem("profile unavailable"),
            {"id": "other", "username": "wrong"},
            {"id": self.owner, "username": None},
            {"id": self.owner, "username": "not\na handle"},
        ):
            self.profile = profile
            self.assertEqual(self.sync(), self.owner)
        self.profile = {"username": "unverified"}
        self.assertEqual(self.sync(), "unverified")
        self.profile = {"id": self.owner, "username": "verified"}
        self.assertEqual(self.sync(), "verified")
        self.assertEqual(len(self.calls), 6)

    def test_expired_session_is_still_fatal_for_an_uncached_profile(self):
        self.profile = SessionExpired("Sign in")
        with self.assertRaises(SessionExpired):
            self.sync()
        self.assertFalse(self.db.in_transaction)
        self.assertFalse(self.db.execute("SELECT 1 FROM scans").fetchone())
        self.assertFalse(
            self.db.execute("SELECT 1 FROM records WHERE kind='message'").fetchone()
        )

    def test_history_overlaps_only_distinct_live_profiles_and_preserves_post_order(
        self,
    ):
        wait = threading.Barrier(2, timeout=1.5)
        lookups, clients = [], []
        posts = {
            "1": {"user_id": self.account, "message": "Me"},
            "2": {"user_id": "sam", "message": "Hello"},
            "3": {"user_id": "skip", "delete_at": 1},
            "4": {"user_id": "sam", "message": "Another"},
            "5": {"user_id": "ada", "message": "Answer"},
            "6": {"user_id": "u", "message": "Last"},
        }

        def client(*args):
            instance = Mock()
            clients.append(instance)

            def request(path, **params):
                if path.endswith("/posts") and not params.get("before"):
                    return {"posts": posts, "order": list(posts)}
                uid = path.rsplit("/", 1)[-1]
                if uid in {"sam", "ada", "u"}:
                    lookups.append((uid, instance))
                    if uid != "u":
                        wait.wait()
                    return {"id": uid, "username": uid + ".user"}
                self.assertIs(threading.current_thread(), threading.main_thread())
                return self.respond(path, **params)

            instance.json.side_effect = request
            return instance

        with patch.object(time, "Api", side_effect=client):
            self.assertEqual(self.sync(new_only=False), "student")
        self.assertEqual(len(clients), 2)
        self.assertIsNot(lookups[0][1], lookups[1][1])
        self.assertCountEqual([row[0] for row in lookups], ["sam", "ada", "u"])
        for instance in clients:
            instance.http.close.assert_called_once()
        stored = self.db.execute(
            "SELECT author FROM records WHERE kind='message' ORDER BY id"
        )
        self.assertEqual(
            [row[0] for row in stored],
            ["student", "sam.user", "sam.user", "ada.user", "u.user"],
        )

    def test_session_expiring_in_parallel_keeps_earlier_posts_and_old_cursor(self):
        posts = {
            "a": {"user_id": "sam", "message": "Earlier"},
            "b": {"user_id": "ada", "message": "Later"},
        }

        def request(path, **params):
            if path.endswith("/posts"):
                return {"posts": posts, "order": list(posts)}
            if path.endswith("/sam"):
                return {"id": "sam", "username": "sam.user"}
            if path.endswith("/ada"):
                raise SessionExpired("Expired")
            return self.respond(path, **params)

        self.api.json.side_effect = request
        with self.assertRaises(SessionExpired):
            self.sync(new_only=False)
        names = self.db.execute("SELECT author FROM records WHERE kind='message'")
        self.assertEqual([r[0] for r in names], ["sam.user"])
        self.assertFalse(self.db.execute("SELECT 1 FROM scans").fetchone())
        self.assertFalse(self.db.in_transaction)

    def test_expired_names_are_pruned_and_the_number_of_records_is_bounded(self):
        from cu_brief.sources import time_authors

        with patch.object(time_authors, "MAX_NAMES", 2):
            for i in range(3):
                self.clock += 1
                self.owner = self.profile["id"] = "u" + str(i)
                self.profile["username"] = "author" + str(i)
                self.sync()

            def names():
                return [
                    r[0]
                    for r in self.db.execute(
                        "SELECT username FROM time_authors ORDER BY checked"
                    )
                ]

            self.assertEqual(names(), ["author1", "author2"])
            self.clock += 86_400
            self.owner = self.account
            self.assertEqual(self.sync(), "student")
            self.assertEqual(names(), [])
