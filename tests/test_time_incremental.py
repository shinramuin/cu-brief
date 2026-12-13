"""Small Time update fixtures, using a local archive with no live credentials."""

import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from cu_brief.archive import Archive
from cu_brief.common import clean
from cu_brief.sources import time


class TimeUpdateTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.archive = Archive(folder.name)
        self.addCleanup(self.archive.db.close)
        self.api = Mock()
        self.enterContext(patch.object(time, "Api", return_value=self.api))
        self.api.json.side_effect = self.request
        self.channels = [{"id": "dm", "name": "me__peer", "type": "D"}]
        self.posts = {}
        self.thread = {"posts": {}}
        self.requests = []

    def request(self, path, **params):
        path = path.removeprefix(time.ROOT)
        self.requests.append((path, params))
        if path == "/users/me":
            return {"id": "me", "username": "student"}
        if path == "/users/me/teams":
            return []
        if path == "/users/me/channels":
            return self.channels
        if path.startswith("/users/"):
            return {"username": "tutor"}
        if path.endswith("/thread"):
            return self.thread
        if path.endswith("/posts"):
            if params.get("before"):
                return {"posts": {}, "order": []}
            return {"posts": self.posts, "order": list(self.posts)}
        self.fail("unexpected request")

    def refresh(self, *, new_only=True):
        self.requests.clear()
        scan = self.archive.start("time", content="text", new_only=new_only)
        time.sync(scan, {}, full=not new_only)
        return scan.finish()

    def calls(self, suffix):
        return [params for path, params in self.requests if path.endswith(suffix)]

    def test_dense_append_checks_existing_keys_in_batches_and_keeps_new_files(self):
        seed = self.archive.start("time")
        for i in range(90):
            seed.put("dm", str(i), "message", "Preserved", f"Saved {i}")
        seed.put("other", "95", "message", "Foreign", "Unrelated")
        seed.complete("dm", "3000")
        seed.finish()
        self.posts = {
            str(i): {"id": str(i), "user_id": "me", "message": f"New {i}"}
            for i in range(150)
        }
        self.posts["32"]["file_ids"] = ["worksheet"]
        probes = []

        def watch(sql):
            if sql.lstrip().startswith("SELECT") and "FROM records" in sql:
                probes.append(1)

        self.archive.db.set_trace_callback(watch)
        try:
            with patch.object(time, "_store_file") as save:
                self.assertTrue(self.refresh())
                save.assert_called_once()
                self.assertEqual(save.call_args.args[5:7], ("32", "worksheet"))
        finally:
            self.archive.db.set_trace_callback(None)
        totals = self.archive.db.execute(
            """SELECT count(*),sum(title='Preserved'),sum(title='New 95') FROM records
               WHERE scope='dm' AND kind='message'"""
        ).fetchone()
        self.assertEqual(tuple(totals), (150, 90, 1))
        self.assertLess(len(probes), 12)

    def test_append_batch_cannot_replace_a_row_written_after_lookup(self):
        scan = self.archive.start("time", new_only=True)
        rows = []
        scan.put("dm", "p", "message", "Prepared", message_batch=rows)
        self.archive.start("time").put("dm", "p", "message", "Already here")
        saved = self.archive.db.execute(
            "SELECT id,seen FROM records WHERE key='p'"
        ).fetchone()
        scan.on_record = Mock()
        scan.write_messages(rows)
        scan.on_record.assert_not_called()
        actual = self.archive.db.execute(
            "SELECT id,seen,title FROM records WHERE key='p'"
        ).fetchone()
        self.assertEqual(tuple(actual), (*saved, "Already here"))

    def test_dense_history_uses_short_transactions_without_issuing_requests_under_lock(
        self,
    ):
        db = self.archive.db
        self.posts = {
            str(i): {"id": str(i), "user_id": f"user{i % 9}", "message": f"Post {i}"}
            for i in range(160)
        }
        self.posts["91"]["file_ids"] = ["file"]
        self.posts["91"]["metadata"] = {"files": [{"id": "file", "name": "file.txt"}]}
        transactions = []
        requests = []

        def watch(sql):
            if sql.startswith("BEGIN"):
                transactions.append([])
            if sql.startswith("INSERT INTO records AS r(") and ",'message'," in sql:
                # FTS triggers can cause the trace hook to repeat the same SQL.
                transactions[-1].append((db.in_transaction, sql))

        def remote(path, **params):
            requests.append(db.in_transaction)
            return self.request(path, **params)

        def save(*args, **kwargs):
            requests.append(db.in_transaction)

        cleanup_locks = []

        def cleanup(value):
            cleanup_locks.append(db.in_transaction)
            return clean(value)

        self.api.json.side_effect = remote
        db.set_trace_callback(watch)
        try:
            with (
                patch.object(time, "attachment", side_effect=save) as download,
                patch("cu_brief.archive.clean", cleanup),
            ):
                self.assertTrue(self.refresh(new_only=False))
        finally:
            db.set_trace_callback(None)
        download.assert_called_once()
        self.assertFalse(any(requests))
        self.assertTrue(cleanup_locks)
        self.assertFalse(any(cleanup_locks))
        batches = [set(writes) for writes in transactions if writes]
        self.assertTrue(all(active for batch in batches for active, _ in batch))
        self.assertLessEqual(max(map(len, batches)), 64)
        self.assertLess(len(batches), 8)
        keys = [
            r[0]
            for r in db.execute(
                "SELECT key FROM records WHERE kind='message' ORDER BY id"
            )
        ]
        self.assertEqual(keys, list(self.posts))

    def test_database_failure_rolls_back_its_batch_and_leaves_channel_cursor_unchanged(
        self,
    ):
        self.posts = {"old": {"id": "old", "message": "Original"}}
        self.assertTrue(self.refresh(new_only=False))
        db = self.archive.db
        cursor = db.execute("SELECT cursor FROM scans WHERE scope='dm'").fetchone()[0]
        db.execute("""CREATE TRIGGER broken BEFORE INSERT ON records
            WHEN new.key='b' BEGIN SELECT raise(ABORT,'test failure'); END""")
        self.posts = {
            key: {"id": key, "message": "New content"} for key in ("a", "b", "c")
        }
        with self.assertRaises(sqlite3.IntegrityError):
            self.refresh(new_only=False)
        self.assertFalse(db.in_transaction)
        self.assertFalse(self.archive.search("content"))
        self.assertTrue(self.archive.search("Original"))
        self.assertEqual(
            db.execute("SELECT cursor FROM scans WHERE scope='dm'").fetchone()[0],
            cursor,
        )

    def test_full_history_keeps_identical_text_and_updates_edits_renames_and_removed_posts(
        self,
    ):
        self.posts = {
            k: {"id": k, "user_id": "me", "message": text}
            for k, text in [
                ("a", "Unchanged"),
                ("b", "Edited"),
                ("c", "Deleted"),
                ("d", "Same"),
            ]
        }
        self.assertTrue(self.refresh(new_only=False))
        db = self.archive.db

        def rows():
            return {
                r["key"]: r
                for r in db.execute(
                    "SELECT id,key,title,author,state,seen FROM records WHERE kind='message'"
                )
            }

        saved = rows()
        del self.posts["c"]
        self.posts["b"]["message"] = "Revised"
        self.posts["d"]["user_id"] = "other"
        self.assertTrue(self.refresh(new_only=False))
        latest = rows()
        self.assertEqual(latest["a"], saved["a"])
        self.assertEqual(latest["b"]["id"], saved["b"]["id"])
        self.assertEqual(latest["b"]["title"], "Revised")
        self.assertEqual((latest["d"]["author"], latest["d"]["state"]), ("tutor", ""))
        self.assertNotIn("c", latest)
        self.assertFalse(self.archive.search("Deleted"))
        self.assertFalse(self.archive.search("Edited"))
        self.assertTrue(self.archive.search("Unchanged"))

    def test_idle_dm_keeps_checking_history_without_refetching_a_known_name(self):
        self.assertTrue(self.refresh())
        self.assertEqual(len(self.calls("/users/peer")), 1)
        self.assertTrue(self.refresh())
        self.assertEqual(len(self.calls("/posts")), 1)
        self.assertIn("since", self.calls("/posts")[0])
        self.assertEqual(self.calls("/users/peer"), [])
        self.posts = {"post": {"id": "post", "message": "updated", "user_id": "me"}}
        self.assertTrue(self.refresh())
        self.assertEqual(self.calls("/users/peer"), [])
        self.assertEqual(self.archive.search("updated")[0]["channel"], "DM · tutor")
        self.posts = {"other": {"id": "other", "message": "hello", "user_id": "peer"}}
        self.assertTrue(self.refresh())
        self.assertEqual(self.archive.search("hello")[0]["author"], "tutor")
        self.assertEqual(len(self.calls("/users/peer")), 1)
        self.assertTrue(self.refresh(new_only=False))
        self.assertEqual(len(self.calls("/users/peer")), 1)

    def test_complete_replies_in_batch_skip_thread_and_keep_attachments(self):
        self.posts = {
            "p": {"id": "p", "channel_id": "dm", "message": "quiz", "reply_count": 1},
            "r": {
                "id": "r",
                "channel_id": "dm",
                "root_id": "p",
                "message": "worksheet",
                "file_ids": ["f"],
                "metadata": {"files": [{"id": "f", "name": "worksheet.txt"}]},
            },
        }
        with patch.object(time, "attachment") as save:
            self.assertTrue(self.refresh())
        self.assertEqual(self.calls("/thread"), [])
        save.assert_called_once()
        found = self.archive.search("worksheet")[0]
        self.assertEqual((found["kind"], found["parent"]), ("reply", "p"))

    def test_incomplete_or_deleted_replies_still_expand_the_thread(self):
        root = {"id": "p", "channel_id": "dm", "message": "quiz", "reply_count": 1}
        reply = {"id": "r", "channel_id": "dm", "root_id": "p", "message": "worksheet"}
        self.posts = {"p": root, "gone": dict(reply, id="gone", delete_at=123)}
        self.thread = {"posts": {"p": root, "r": reply}}
        self.assertTrue(self.refresh())
        self.assertEqual(len(self.calls("/thread")), 1)
        self.assertEqual(self.archive.search("worksheet")[0]["parent"], "p")
        self.posts = {"p": root}
        self.assertTrue(self.refresh())
        self.assertEqual(len(self.calls("/thread")), 1)
        self.assertEqual(len(self.archive.search("worksheet")), 1)

    def test_truncated_thread_does_not_authorize_reconciliation_or_cursor_advance(self):
        old = self.archive.start("time")
        old.put("dm", "prev", "reply", "older", "old reply", parent="p")
        old.complete("dm", "3000")
        old.finish()
        self.posts = {"p": {"id": "p", "channel_id": "dm", "reply_count": 3}}
        self.thread = {"has_next": True, "posts": {"p": self.posts["p"]}}
        self.assertFalse(self.refresh(new_only=False))
        self.assertEqual(len(self.archive.search("older")), 1)
        self.assertEqual(old.checkpoint("dm"), "3000")

    def seed_channels(self):
        self.channels = [
            {"id": key, "name": key, "type": "P", "last_post_at": i}
            for i, key in enumerate(("third", "second", "first"))
        ]
        seed = self.archive.start("time")
        for ch in self.channels:
            seed.put(ch["id"], "channel", "channel", ch["name"])
            seed.complete(ch["id"], "20000")
        seed.finish()

    def test_independent_clients_overlap_deltas_and_only_main_thread_writes(self):
        import threading

        self.seed_channels()
        rendezvous = threading.Barrier(2, timeout=1.5)
        get_calls = []
        clients = []

        def client(*args):
            api = Mock()
            clients.append(api)

            def get(path, **params):
                if not path.endswith("/posts"):
                    self.assertIs(threading.current_thread(), threading.main_thread())
                    return self.request(path, **params)
                cid = path.split("/")[-2]
                get_calls.append((cid, api, params["since"]))
                if cid != "third":
                    rendezvous.wait()
                return {"posts": {cid: {"message": "alert " + cid, "user_id": "me"}}}

            api.json.side_effect = get
            return api

        with patch.object(time, "Api", side_effect=client):
            self.assertTrue(self.refresh())
        self.assertEqual(len(clients), 2)
        for instance in clients:
            instance.http.close.assert_called_once()
        self.assertEqual({cid for cid, _, _ in get_calls}, {"first", "second", "third"})
        self.assertIsNot(get_calls[0][1], get_calls[1][1])
        self.assertEqual([x[2] for x in get_calls], [19000] * 3)
        rows = self.archive.db.execute(
            "SELECT scope FROM records WHERE kind='message' ORDER BY id"
        )
        self.assertEqual([r[0] for r in rows], ["first", "second", "third"])

    def test_failed_or_capped_read_ahead_never_advances_past_omitted_posts(self):
        from cu_brief.common import Problem

        self.seed_channels()
        second = []

        def get(path, **params):
            if not path.endswith("/second/posts"):
                return self.request(path, **params)
            second.append(params)
            if len(second) == 1:
                raise Problem("Transient failure")
            if "since" in params:
                return {"posts": {"fromdelta": {"message": "delta"}}, "has_next": True}
            return {
                "posts": {"frompage": {"message": "earlier", "create_at": 1000}},
                "order": ["frompage"],
            }

        self.api.json.side_effect = get
        self.assertFalse(self.refresh())
        self.assertEqual(
            [e["scope"] for e in self.archive.status()["time"]["issues"]], ["second"]
        )
        self.assertEqual(
            {
                row[0]
                for row in self.archive.db.execute(
                    "SELECT scope FROM new_entry_cursors"
                )
            },
            {"first", "third"},
        )
        self.assertTrue(self.refresh())
        self.assertEqual([p.get("since") for p in second], [19000, 19000, None])
        self.assertEqual(len(self.archive.search("delta")), 1)
        self.assertEqual(len(self.archive.search("earlier")), 1)

    def test_silently_truncated_thread_keeps_earlier_replies(self):
        old = self.archive.start("time")
        old.put("dm", "prev", "reply", "still needed", "text", parent="p")
        old.complete("dm", "3000")
        old.finish()
        self.posts = {"p": {"id": "p", "channel_id": "dm", "reply_count": 2}}
        self.thread = {
            "posts": {
                **self.posts,
                "r": {
                    "id": "r",
                    "channel_id": "dm",
                    "root_id": "p",
                    "message": "latest",
                },
            }
        }
        self.assertFalse(self.refresh(new_only=False))
        self.assertTrue(self.archive.search("needed"))
        self.assertTrue(self.archive.search("latest"))
        self.assertEqual(old.checkpoint("dm"), "3000")

    def test_rejects_unrelated_posts_in_a_thread(self):
        self.posts = {"p": {"id": "p", "channel_id": "dm", "reply_count": 1}}
        self.thread = {
            "posts": {
                **self.posts,
                "x": {
                    "id": "x",
                    "channel_id": "foreign",
                    "root_id": "p",
                    "message": "unexpected",
                },
            }
        }
        self.assertFalse(self.refresh())
        self.assertEqual(self.archive.search("unexpected"), [])
        self.assertEqual(self.archive.status()["time"]["result"], "partial")

    def test_bad_history_does_not_authorize_edits_deletes_or_new_cursor(self):
        for invalid in (
            {"id": "p", "channel_id": "other", "message": "Unexpected"},
            {"id": "foreign", "channel_id": "dm", "message": "Unexpected"},
            {"id": "p", "channel_id": "other", "delete_at": 1},
            {"id": "p", "channel_id": "dm", "delete_at": "0"},
            {"id": "p", "channel_id": "dm", "reply_count": -1},
            {"id": "p", "create_at": True},
            {"id": "p", "create_at": -1},
            {"id": "p", "create_at": "yesterday"},
            {"id": "p", "create_at": 2**64},
        ):
            for new_only in (True, False):
                with self.subTest(invalid=invalid, new_only=new_only):
                    old = self.archive.start("time")
                    old.put("dm", "p", "message", "Old", "Saved copy")
                    old.complete("dm", "3000")
                    old.finish()
                    self.posts = {
                        "new": {"id": "new", "message": "Unexpected"},
                        "p": invalid,
                    }
                    self.assertFalse(self.refresh(new_only=new_only))
                    self.assertEqual(old.checkpoint("dm"), "3000")
                    self.assertEqual(len(self.archive.search("Saved copy")), 1)
                    self.assertFalse(self.archive.search("Unexpected"))

    def test_inconsistent_delta_keeps_the_cursor_until_the_missing_post_arrives(self):
        seed = self.archive.start("time")
        seed.put("dm", "old", "message", "Old", "Saved copy")
        seed.complete("dm", "3000")
        seed.finish()
        post = {"id": "new", "message": "Recovered"}
        pages = [
            {"order": ["missing"], "posts": {}},
            {"order": ["new", "missing"], "posts": {"new": post}},
            {"order": ["new", "new"], "posts": {"new": post}},
            {"order": "new", "posts": {"new": post}},
            {"order": [{}], "posts": {}},
        ]
        for batch in pages:
            for new_only in (True, False):
                with self.subTest(page=batch, new_only=new_only):

                    def malformed(path, page=batch, **params):
                        if path.endswith("/posts") and "since" in params:
                            return page
                        return self.request(path, **params)

                    self.api.json.side_effect = malformed
                    scan = self.archive.start("time", content="text", new_only=new_only)
                    time.sync(scan, {})
                    self.assertFalse(scan.finish())
                    self.assertEqual(scan.checkpoint("dm"), "3000")
                    self.assertFalse(self.archive.search("Recovered"))
        self.api.json.side_effect = self.request
        self.posts = {"new": post}
        self.assertTrue(self.refresh())
        self.assertEqual(self.calls("/posts")[0]["since"], 2000)
        self.assertEqual(len(self.archive.search("Recovered")), 1)

    def test_missing_post_in_thread_order_cannot_advance_chat_cursor(self):
        seed = self.archive.start("time")
        seed.complete("dm", "3000")
        seed.finish()
        self.posts = {"p": {"id": "p", "channel_id": "dm", "reply_count": 1}}
        self.thread = {
            "order": ["p", "r", "missing"],
            "posts": {
                **self.posts,
                "r": {"id": "r", "root_id": "p", "message": "Unverified"},
            },
        }
        self.assertFalse(self.refresh())
        self.assertFalse(self.archive.search("Unverified"))
        self.assertIsNone(
            self.archive.db.execute(
                "SELECT cursor FROM new_entry_cursors WHERE scope='dm'"
            ).fetchone()
        )

    def test_incomplete_or_repeated_history_page_cannot_clear_a_chat(self):
        for invalid in (
            {"order": [], "posts": {}, "has_next": True},
            {"order": [], "posts": {}, "prev_post_id": "missing"},
            {"order": ["p", "p"], "posts": {"p": {"id": "p"}}},
        ):
            with self.subTest(page=invalid):

                def truncated(path, page=invalid, **params):
                    if path.endswith("/posts") and not params.get("before"):
                        return page
                    return self.request(path, **params)

                self.api.json.side_effect = truncated
                old = self.archive.start("time")
                old.put("dm", "old", "message", "Old", "Saved copy")
                old.complete("dm", "3000")
                old.finish()
                self.assertFalse(self.refresh(new_only=False))
                self.assertEqual(old.checkpoint("dm"), "3000")
                self.assertEqual(len(self.archive.search("Saved copy")), 1)

    def test_bad_attachments_do_not_start_downloads_or_save_part_of_a_page(self):
        for invalid in (
            {"file_ids": "abc"},
            {"file_ids": [None]},
            {"file_ids": [""]},
            {"metadata": {"files": [{"name": "notes.pdf"}]}},
            {"metadata": {"files": "abc"}},
            {"message": False},
        ):
            with (
                self.subTest(post=invalid),
                patch.object(time, "_store_file") as download,
            ):
                self.posts = {
                    "first": {"id": "first", "message": "Unverified"},
                    "second": {"id": "second", "message": "Unknown", **invalid},
                }
                self.assertFalse(self.refresh())
                download.assert_not_called()
                self.assertFalse(self.archive.search("Unverified"))

    def test_repeated_history_boundary_is_rejected_before_it_removes_a_post(self):
        def replay(path, **params):
            if not path.endswith("/posts"):
                return self.request(path, **params)
            post = {"id": "p", "message": "Keep this"}
            if params.get("before"):
                post["delete_at"] = 1
            return {"order": ["p"], "posts": {"p": post}}

        self.api.json.side_effect = replay
        self.assertFalse(self.refresh(new_only=False))
        self.assertEqual(len(self.archive.search("Keep this")), 1)

    def test_nullable_and_omitted_file_lists_are_empty(self):
        self.posts = {
            "p": {
                "id": "p",
                "message": "Readable",
                "file_ids": None,
                "metadata": {"files": None},
            }
        }
        self.assertTrue(self.refresh())
        self.assertEqual(len(self.archive.search("Readable")), 1)

    def test_a_valid_empty_page_still_reconciles_a_chat(self):
        old = self.archive.start("time")
        old.put("dm", "old", "message", "Old", "Saved copy")
        old.complete("dm", "3000")
        old.finish()
        self.assertTrue(self.refresh(new_only=False))
        self.assertFalse(self.archive.search("Saved copy"))

    def test_read_ahead_records_the_boundary_before_starting_the_request(self):
        from types import SimpleNamespace

        self.seed_channels()
        clock = [100000]

        def get(path, **params):
            if path.endswith("/second/posts"):
                clock[0] = 200000
            return self.request(path, **params)

        self.api.json.side_effect = get
        with patch.object(time, "time", SimpleNamespace(time=lambda: clock[0])):
            self.assertTrue(self.refresh())
        self.assertEqual(
            self.archive.db.execute(
                "SELECT cursor FROM new_entry_cursors WHERE scope='second'"
            ).fetchone()[0],
            "100000000",
        )
