"""Time history overlaps only independent reads and preserves archive ordering."""

import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from cu_brief.archive import Archive
from cu_brief.common import Problem, SessionExpired
from cu_brief.sources import time


class TimeHistoryReadsTest(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.archive = Archive(tmp)
        self.addCleanup(self.archive.db.close)
        self.clients = []
        self.calls = []
        self.rooms = ["room"]
        self.pair = threading.Barrier(2, timeout=2)
        self.enterContext(patch.object(time, "Api", side_effect=self.client))
        self.threads = []
        self.pages = []
        self.failure = None
        self.post_counts = {"first": 1, "second": 1, "third": 1}
        self.sync_threads = False
        self.sync_rooms = False

    def client(self, *_):
        client = Mock()
        self.clients.append(client)

        def get(path, **params):
            self.calls.append((path, client))
            if path.endswith("/users/me"):
                return {"id": "me", "username": "student"}
            if path.endswith("/users/me/teams"):
                return []
            if path.endswith("/users/me/channels"):
                return [{"id": x, "name": x, "type": "P"} for x in self.rooms]
            key = path.split("/")[-2]
            if path.endswith("/posts"):
                self.pages.append((key, client, params))
                if params.get("before"):
                    return {"order": [], "posts": {}}
                if self.sync_rooms:
                    self.pair.wait()
                    if key == "b" and self.failure:
                        raise self.failure
                posts = {
                    pid: {
                        "id": pid,
                        "channel_id": key,
                        "message": pid,
                        "reply_count": n,
                    }
                    for pid, n in self.post_counts.items()
                }
                return {"order": list(posts), "posts": posts}
            if path.endswith("/thread"):
                self.threads.append((key, client))
                if self.sync_threads and key in ("first", "second"):
                    self.pair.wait()
                if key == "second" and self.failure:
                    raise self.failure
                return {
                    "posts": {
                        "answer-" + key: {
                            "id": "answer-" + key,
                            "message": "answer " + key,
                            "root_id": key,
                            "channel_id": "room",
                        }
                    }
                }
            self.fail(path)

        client.json.side_effect = get
        return client

    def refresh(self, new_only=False):
        scan = self.archive.start("time", content="text", new_only=new_only)
        time.sync(scan, {}, full=not new_only)
        return scan.finish()

    def check_clients(self):
        self.assertEqual(len(self.clients), 2)
        for client in self.clients:
            client.http.close.assert_called_once()
        self.assertFalse(self.archive.db.in_transaction)

    def test_only_two_readers_for_separate_threads_and_original_reply_order(self):
        self.sync_threads = True
        self.assertTrue(self.refresh())
        self.check_clients()
        self.assertCountEqual([x[0] for x in self.threads], self.post_counts)
        self.assertIsNot(self.threads[0][1], self.threads[1][1])
        self.assertEqual(
            [
                x[0]
                for x in self.archive.db.execute(
                    "SELECT parent FROM records WHERE kind='reply' ORDER BY id"
                )
            ],
            list(self.post_counts),
        )

    def test_failed_background_thread_preserves_previous_data_and_cursor(self):
        scan = self.archive.start("time")
        scan.put("room", "old", "reply", "Old answer", parent="second")
        scan.complete("room", "50000")
        scan.finish()
        self.sync_threads = True
        self.failure = Problem("temporary error")
        self.assertFalse(self.refresh())
        self.check_clients()
        self.assertTrue(self.archive.search("Old answer"))
        self.assertEqual(scan.checkpoint("room"), "50000")
        self.assertEqual(
            [
                x[0]
                for x in self.archive.db.execute(
                    "SELECT scope FROM issues WHERE source='time'"
                )
            ],
            ["room/thread/second"],
        )
        self.assertEqual(
            [
                x[0]
                for x in self.archive.db.execute(
                    "SELECT parent FROM records WHERE kind='reply' AND key!='old' ORDER BY id"
                )
            ],
            ["first", "third"],
        )

    def test_session_expiring_in_a_thread_stops_before_the_next_pair(self):
        self.sync_threads = True
        self.failure = SessionExpired("expired")
        with self.assertRaises(SessionExpired):
            self.refresh()
        self.check_clients()
        self.assertCountEqual([x[0] for x in self.threads], ["first", "second"])
        self.assertFalse(self.archive.db.execute("SELECT 1 FROM scans").fetchone())

    def test_first_incremental_pass_overlaps_distinct_channel_heads_only_once(self):
        self.rooms = ["a", "b"]
        self.sync_rooms = True
        self.post_counts = {"one": 0}
        self.assertTrue(self.refresh(new_only=True))
        self.check_clients()
        self.assertIsNot(self.pages[0][1], self.pages[1][1])
        self.assertCountEqual(
            [(x[0], x[2].get("before")) for x in self.pages],
            [("a", None), ("b", None), ("a", "one"), ("b", "one")],
        )
        self.assertEqual(
            [
                x[0]
                for x in self.archive.db.execute(
                    "SELECT scope FROM records WHERE kind='message' ORDER BY id"
                )
            ],
            self.rooms,
        )

    def test_failed_prefetched_head_does_not_skip_the_next_attempt(self):
        self.rooms = ["a", "b"]
        self.sync_rooms = True
        self.post_counts = {"one": 0}
        self.failure = Problem("unavailable")
        self.assertFalse(self.refresh(new_only=True))
        self.check_clients()
        self.assertEqual(
            [
                x[0]
                for x in self.archive.db.execute(
                    "SELECT scope FROM new_entry_cursors WHERE source='time'"
                )
            ],
            ["a"],
        )
        self.failure = None
        self.pages.clear()
        self.assertTrue(self.refresh(new_only=True))
        self.assertEqual(sum("since" in x[2] for x in self.pages), 1)
        self.assertEqual(
            [
                x[0]
                for x in self.archive.db.execute(
                    "SELECT scope FROM records WHERE kind='message' ORDER BY id"
                )
            ],
            self.rooms,
        )
