"""LMS reads can overlap without moving archive writes off their owner thread."""

import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from cu_brief.archive import Archive
from cu_brief.common import Problem
from cu_brief.sources import lms


class LmsRefreshTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.archive = Archive(folder.name)
        self.addCleanup(self.archive.db.close)
        self.clients = []
        self.requests = []
        self.threads = {}
        self.overlap = {}
        self.fail_page = None

    def api(self, base, creds):
        api = Mock(base=base)
        self.clients.append(api)

        def get(path, **params):
            path = path.removeprefix(lms.ROOT)
            self.threads.setdefault(api, set()).add(threading.get_ident())
            self.requests.append((path, params.get("offset")))
            if params.get("offset", 0) == 0 and path in self.overlap:
                self.overlap[path].wait()
            if path == self.fail_page:
                raise Problem("Transient failure")
            if path == "/courses/student":
                return [{"id": 1, "name": "Statistics"}]
            if path == "/courses/1/overview":
                return {"themes": [{"id": 2, "longreads": [{"id": 10}, {"id": 11}]}]}
            if path.endswith("/materials"):
                lid = int(path.split("/")[2])
                off = params["offset"]
                return {
                    "items": [{"id": lid * 10 + off, "name": "Slides", "taskId": lid}],
                    "paging": {"totalCount": 2},
                }
            if path == "/tasks/student":
                return [{"id": 10}, {"id": 11}]
            if path == "/deadlines":
                return []
            if path.endswith("/comments"):
                off = params["offset"]
                return {
                    "comments": [{"id": off, "text": "Mentioned"}],
                    "paging": {"totalCount": 2},
                }
            return {}

        api.json.side_effect = get
        return api

    def refresh(self, new_only=True):
        self.clients.clear()
        self.requests.clear()
        self.threads.clear()
        scan = self.archive.start("lms", new_only=new_only)
        with patch.object(lms, "Api", side_effect=self.api):
            lms.sync(scan, {"base": "https://my.cu.ru"}, full=not new_only)
        for client in self.clients:
            client.http.close.assert_called_once()
            self.assertEqual(len(self.threads[client]), 1)
        return scan.finish()

    def test_prefetches_once_preserves_order_and_checks_second_comment_pages(self):
        self.assertTrue(self.refresh(new_only=False))
        self.archive.db.execute("DELETE FROM records WHERE kind='comment'")
        for template in ("/longreads/{}/materials", "/tasks/{}/comments"):
            ready = threading.Barrier(2, timeout=1.5)
            for tid in (10, 11):
                self.overlap[template.format(tid)] = ready
        self.assertTrue(self.refresh())
        self.assertEqual(len(self.clients), 2)
        for path in self.overlap:
            self.assertEqual(
                [offset for name, offset in self.requests if name == path], [0, 1]
            )
        self.assertNotIn(("/tasks/10", None), self.requests)
        rows = self.archive.db.execute(
            "SELECT scope,key FROM records WHERE kind='comment' ORDER BY id"
        )
        self.assertEqual(
            [tuple(r) for r in rows],
            [(f"task/{i}", f"comment/{j}") for i in (10, 11) for j in (0, 1)],
        )

    def test_failure_does_not_remove_existing_material_or_lose_later_comments(self):
        self.assertTrue(self.refresh(new_only=False))
        self.archive.db.execute("DELETE FROM records WHERE kind='comment'")
        self.fail_page = "/longreads/11/materials"
        self.assertFalse(self.refresh(new_only=False))
        self.assertEqual(self.requests.count((self.fail_page, 0)), 1)
        self.assertEqual(len(self.archive.search("Slides")), 4)
        self.assertEqual(len(self.archive.search("Mentioned")), 4)
        self.assertEqual(
            [r["scope"] for r in self.archive.status()["lms"]["issues"]],
            ["course/1/lesson/11"],
        )
        self.fail_page = None
        self.assertTrue(self.refresh(new_only=False))
        self.assertEqual(self.archive.status()["lms"]["issues"], [])

    def test_healthy_full_refresh_overlaps_detail_and_comments_for_same_task(self):
        gate = threading.Barrier(2, timeout=1.5)
        self.overlap["/tasks/student"] = self.overlap["/deadlines"] = gate
        for tid in (10, 11):
            ready = threading.Barrier(2, timeout=1.5)
            self.overlap[f"/tasks/{tid}"] = ready
            self.overlap[f"/tasks/{tid}/comments"] = ready
        self.assertTrue(self.refresh(new_only=False))
        self.assertEqual(len(self.clients), 2)
        self.assertEqual(len(self.archive.search("Mentioned")), 4)

    def test_damaged_deadline_feed_keeps_student_tasks_and_marks_the_scope_incomplete(
        self,
    ):
        self.fail_page = "/deadlines"
        self.assertFalse(self.refresh(new_only=False))
        self.assertIn(("/tasks/10", None), self.requests)
        self.assertEqual(self.requests.count(("/deadlines", None)), 1)
        self.assertIsNone(
            self.archive.db.execute("SELECT 1 FROM lms_deadlines").fetchone()
        )
        self.assertEqual(
            [row[0] for row in self.archive.db.execute("SELECT scope FROM issues")],
            ["deadlines"],
        )
