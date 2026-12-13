"""Public downloads share only their transport, and only for one source job."""

import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch

from cu_brief import file_io, handlog_files, linked_files, retry_files
from cu_brief.archive import Archive
from cu_brief.common import Problem
from cu_brief.sources import lms


class AnonymousDownloads(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.archive = Archive(folder.name)
        self.addCleanup(self.archive.db.close)
        self.clients = []
        self.responses = []
        self.enterContext(patch.object(file_io, "session", side_effect=self.open))

    def open(self):
        client = MagicMock()
        client.__enter__.return_value = client
        client.cookies = {}

        def get(url, **options):
            self.assertFalse(client.cookies)
            self.assertFalse(options["allow_redirects"])
            self.assertTrue(options["stream"])
            client.cookies["from-server"] = "discard"
            r = MagicMock(status_code=200, ok=True, headers={})
            r.__enter__.return_value = r
            r.iter_content.return_value = [b"Sample"]
            self.responses.append(r)
            return r

        client.get.side_effect = get
        self.clients.append(client)
        return client

    def assert_closed(self):
        for c in self.clients:
            c.__exit__.assert_called_once()
        for r in self.responses:
            r.__exit__.assert_called()

    def test_public_links_reuse_one_client_and_cached_pass_opens_none(self):
        scan = self.archive.start("lms")
        urls = [linked_files.PREFIX + f"docs/lecture-{i}.txt" for i in range(4)]
        scan.put("course/1", "notes", "material", "Notes", " ".join(urls))
        scan.finish()
        self.assertEqual(linked_files.sync_links(self.archive, "lms")["saved"], 4)
        self.assertEqual(len(self.clients), 1)
        self.assertEqual(len(self.responses), 4)
        self.assert_closed()
        self.assertEqual(linked_files.sync_links(self.archive, "lms")["existing"], 4)
        self.assertEqual(len(self.clients), 1)
        self.assert_closed()

    def test_handbook_batches_keep_different_hosts_and_jobs_separate(self):
        scan = self.archive.start("handlog")
        urls = [linked_files.PREFIX + f"docs/lecture-{i}.pdf" for i in range(3)]
        urls.append(
            "https://cuhandlog.ru/attachments/12345678-1234-1234-1234-123456789abc"
        )
        scan.put("handbook", "article", "handbook article", "Files", "\n".join(urls))
        with patch.object(
            handlog_files, "native_text", return_value=("Example", "text")
        ):
            self.assertEqual(handlog_files.preserve_current(scan)["saved"], 4)
        self.assertCountEqual([c.get.call_count for c in self.clients], [1, 3])
        self.assert_closed()
        self.assertEqual(linked_files.download(urls[0]), b"Sample")
        self.assertEqual(len(self.clients), 3)
        self.assert_closed()

    def test_signed_lms_download_is_isolated_and_closes_on_an_interrupted_batch(self):
        api = Mock()
        api.json.side_effect = [
            {"url": f"https://files.example.org/doc{i}"} for i in range(3)
        ]
        with self.assertRaises(Problem), file_io.download_batch():
            for i in range(3):
                with lms.file_response(api, {"filename": str(i), "version": 1}):
                    pass
            raise Problem("stopped")
        self.assertEqual(len(self.clients), 1)
        self.assertEqual(len(self.responses), 3)
        self.assert_closed()
        api.http.get.assert_not_called()

    def test_saving_missing_lms_originals_uses_one_anonymous_transport(self):
        scan = self.archive.start("lms")
        for i in range(3):
            scan.put(
                "task/1",
                f"task/file/{i}",
                "attachment",
                f"Lecture {i}.txt",
                version="1",
                parent="task",
                coverage="pending",
            )
        scan.finish()
        api = Mock()

        def original(row):
            api.json.return_value = {"url": f"https://files.example.org/doc{row['id']}"}
            return lms.file_response(api, {"filename": row["key"], "version": 1}), ""

        with patch.object(retry_files, "loader", return_value=(api, original)):
            result = retry_files.backfill(self.archive, ["lms"])
        self.assertEqual(result["lms"]["saved"], 3)
        api.http.close.assert_called_once()
        self.assertEqual(len(self.clients), 1)
        self.assert_closed()

    def test_pool_is_bounded_even_when_file_origins_rotate(self):
        with file_io.download_batch():
            for i in range(8):
                file_io.download_file(
                    f"https://files{i}.example.org/plan.pdf", "Course"
                )
                self.assertLessEqual(
                    sum(not c.__exit__.called for c in self.clients), 4
                )
        self.assert_closed()
        self.assertEqual(len(self.clients), 8)
