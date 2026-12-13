"""Anonymous handbook reads may reuse connections within one import only."""

import json
import tempfile
import threading
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import patch

from cu_brief import progress
from cu_brief.archive import Archive
from cu_brief.sources import handlog
from cu_brief.sources import handlog_reader as reader

SPACE, ROOT = handlog.SEED.split("/")[2::2]


def response(data):
    return nullcontext(SimpleNamespace(status_code=200, ok=True, json=lambda: data))


class PublicClient:
    def __init__(self, checks):
        self.checks = checks
        self.cookies = {}
        self.calls = []
        self.thread = None
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.checks.assertFalse(self.closed)
        self.closed = True

    def request(self, url, allow_redirects, **kw):
        self.checks.assertFalse(self.closed)
        self.checks.assertFalse(allow_redirects)
        self.checks.assertFalse(self.cookies)
        self.cookies["server-preference"] = "discard"
        self.calls.append(url)
        if self.thread is None:
            self.thread = threading.get_ident()
        self.checks.assertEqual(self.thread, threading.get_ident())

    def get(self, url, **kw):
        self.request(url, **kw)
        return response(
            {
                "spaceId": SPACE,
                "id": url.rsplit("/", 1)[1],
                "title": {"text": "Title"},
                "editorContentObject": {"content": json.dumps({"type": "doc"})},
            }
        )

    def post(self, url, **kw):
        self.request(url, **kw)
        i = kw["json"]["query"]["articles"]["__pagination"]["page"]
        subset = self.checks.ids[(i - 1) * 6 : i * 6]
        return response(
            {
                "articles": {
                    "paginate": {"current_page": i, "total": 12, "last_page": 2},
                    "data": [
                        {
                            "space_id": SPACE,
                            "id": j,
                            "title": "Title",
                            "breadcrumbs": [],
                        }
                        for j in subset
                    ],
                }
            }
        )


class HandbookConnections(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = Archive(tmp.name)
        self.addCleanup(self.archive.db.close)
        self.ids = [ROOT] + [ROOT[:-3] + f"{i:03x}" for i in range(11)]
        self.clients = []

    def make_client(self):
        client = PublicClient(self)
        self.clients.append(client)
        return client

    def refresh(self, new=False):
        self.clients = []
        with (
            patch.object(handlog, "fetch", return_value=None),
            patch.object(reader, "session", side_effect=self.make_client),
            patch.object(handlog, "session", side_effect=self.make_client),
        ):
            scan = self.archive.start("handlog", new_only=new)
            handlog.sync(scan, {})
            self.assertTrue(scan.finish())
        self.assertTrue(all(c.closed for c in self.clients))

    def test_one_directory_session_and_up_to_three_isolated_article_sessions(self):
        self.refresh()
        directory = [c for c in self.clients if c.thread == threading.get_ident()]
        self.assertEqual(len(directory), 1)
        self.assertEqual(len(directory[0].calls), 2)
        workers = [c for c in self.clients if c not in directory]
        self.assertLessEqual(len(workers), 3)
        self.assertEqual(len({c.thread for c in workers}), len(workers))
        self.assertCountEqual(
            [url.rsplit("/", 1)[1] for c in workers for url in c.calls], self.ids
        )
        # Rechecking known articles should open no worker clients.
        self.refresh(new=True)
        self.assertEqual(len(self.clients), 1)
        self.assertEqual(len(self.clients[0].calls), 2)

    def test_stop_joins_article_workers_and_closes_every_client(self):
        stop = threading.Event()
        original = PublicClient.get

        def finish_one(client, url, **kw):
            reply = original(client, url, **kw)
            stop.set()
            return reply

        with (
            patch.object(PublicClient, "get", finish_one),
            progress.stop_when(stop),
            self.assertRaises(progress.StopRequested),
        ):
            self.refresh()
        self.assertGreaterEqual(len(self.clients), 2)
        self.assertTrue(all(c.closed for c in self.clients))
        self.assertLessEqual(sum(len(c.calls) for c in self.clients), 5)
