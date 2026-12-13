import tempfile
import unittest
from unittest.mock import Mock, patch

from cu_brief import locking as fcntl
from cu_brief.archive import Archive
from cu_brief.cli import sync
from cu_brief.sources import time


class TimeOverlapTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = Archive(tmp.name)
        self.addCleanup(self.archive.db.close)
        self.history = self.archive.start("time")
        self.history.put("class", "channel", "channel", "Class")
        self.history.put("class", "root", "message", "old")
        self.archive.db.execute(
            "UPDATE runs SET started='2026-12-08T15:00:00+00:00' WHERE source='time'"
        )
        self.primary = (self.archive.folder / "time.lock").open("a")
        self.addCleanup(self.primary.close)
        fcntl.flock(self.primary, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.events = []
        self.params = []
        self.failing = False

    def request(self, path, **params):
        if path.endswith("/users/me"):
            return {"id": "me", "username": "student"}
        if path.endswith("/users/me/teams"):
            return []
        if path.endswith("/users/me/channels"):
            return [{"id": "class", "name": "class", "type": "P", "last_post_at": 1}]
        if path.endswith("/channels/class/posts"):
            self.params.append(params)
            if self.failing:
                raise RuntimeError("transient read error")
            root = {"id": "root", "message": "edited root", "reply_count": 1}
            return {"posts": {"root": root}}
        if path.endswith("/posts/root/thread"):
            return {
                "posts": {
                    "reply": {
                        "id": "reply",
                        "message": "new reply",
                        "root_id": "root",
                        "user_id": "me",
                    }
                }
            }
        self.fail(path)

    def update(self):
        api = Mock()
        api.json.side_effect = self.request
        with (
            patch.object(time, "Api", return_value=api),
            patch.object(time.time, "time", return_value=1796745600),
            patch("cu_brief.jobs.credentials", return_value={}),
            patch("cu_brief.jobs.collect_links", return_value={}),
        ):
            return sync(
                self.archive,
                ["time"],
                new_only=True,
                content="text",
                progress=self.events.append,
            )

    def test_locked_history_still_indexes_recent_replies_and_preserves_history_status(
        self,
    ):
        db = self.archive.db
        before = tuple(db.execute("SELECT * FROM runs WHERE source='time'").fetchone())
        self.assertTrue(self.update())
        self.assertEqual(
            self.events[-1],
            {"source": "time", "stage": "done", "records": 1, "during_history": True},
        )
        self.assertTrue(
            all(e.get("during_history") for e in self.events if "source" in e)
        )
        self.assertEqual(self.params[0]["since"], 1796742000000 - 1000)
        self.assertEqual(
            db.execute("SELECT title FROM records WHERE key='root'").fetchone()[0],
            "old",
        )
        self.assertEqual(
            tuple(
                db.execute(
                    "SELECT title,seen FROM records WHERE key='reply'"
                ).fetchone()
            ),
            ("new reply", self.history.tag),
        )
        self.assertTrue(self.update())
        self.assertEqual(self.events[-1]["records"], 0)
        self.assertGreater(self.params[-1]["since"], self.params[0]["since"])
        self.assertEqual(
            tuple(db.execute("SELECT * FROM runs WHERE source='time'").fetchone()),
            before,
        )
        self.assertIsNone(self.history.checkpoint("class"))
        self.history.complete("class", "1000", full=True)
        self.assertTrue(
            db.execute("SELECT 1 FROM records WHERE key='reply'").fetchone()
        )

    def test_failed_live_channel_is_retried_and_preserves_active_run(self):
        self.failing = True
        self.assertFalse(self.update())
        self.assertEqual(self.events[-1]["stage"], "partial")
        self.failing = False
        self.assertTrue(self.update())
        self.assertEqual(self.params[0], self.params[1])

    def test_two_recent_clicks_do_not_run_two_readers(self):
        with (self.archive.folder / "time.new.lock").open("a") as live:
            fcntl.flock(live, fcntl.LOCK_EX)
            self.assertFalse(self.update())
            self.assertEqual(self.events[-1]["stage"], "busy")
            self.assertNotIn("during_history", self.events[-1])
            self.assertEqual(self.params, [])
