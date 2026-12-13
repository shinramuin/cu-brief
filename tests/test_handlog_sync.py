"""Public handbook resources have independent availability and retry times."""

import tempfile
import unittest
from unittest.mock import patch

from requests import Response

from cu_brief.archive import Archive
from cu_brief.common import checked
from cu_brief.handlog_files import backfill
from cu_brief.jobs import sync
from cu_brief.sources.handlog import SEED

PDF = "https://static.centraluniversity.ru/rules.pdf"


class HandbookSyncTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.archive = Archive(folder.name)
        self.addCleanup(self.archive.db.close)
        self.page = f"""<nav><ul class="tree"><a href="{SEED}">Rules</a></ul></nav>
          <main><h1>Rules</h1><article>Read the rules ({PDF})</article></main>"""
        self.enterContext(
            patch(
                "cu_brief.sources.handlog.fetch",
                side_effect=lambda _: self.page.encode(),
            )
        )
        self.code = 403
        self.downloads = []
        self.enterContext(patch("cu_brief.handlog_files.download", self.respond))

    def respond(self, url):
        self.downloads.append(url)
        response = Response()
        response.status_code = self.code
        response._content_consumed = True
        checked(response)
        return b"document"

    def run_sync(self, **kwargs):
        progress = []
        result = sync(self.archive, ["handlog"], progress=progress.append, **kwargs)
        return result, progress[-1]["stage"]

    def test_denial_is_a_file_warning_and_does_not_invalidate_directory_refresh(self):
        old = self.archive.start("handlog")
        old.issue("handbook", "1 linked handbook files could not be saved.")
        old.issue("unrelated", "earlier article failure")
        old.finish("ReadTimeout")
        self.assertEqual(self.run_sync(new_only=True), (True, "done"))
        status = self.archive.status()["handlog"]
        self.assertEqual(status["result"], "ok")
        self.assertTrue(status["success"])
        self.assertEqual(status["unavailable_files"], 1)
        self.assertEqual(
            status["issues"],
            [{"scope": "unrelated", "detail": "earlier article failure"}],
        )
        row = self.archive.db.execute(
            "SELECT id,body,coverage FROM records WHERE kind='attachment'"
        ).fetchone()
        self.assertEqual(row["coverage"], "unavailable")
        self.assertIn("403", row["body"])
        self.assertNotIn("reconnect", row["body"].lower())
        self.assertTrue(self.archive.search("rules", "handlog"))

    def test_incremental_retries_wait_a_day_and_recovery_keeps_citation(self):
        with patch("time.time", return_value=1800000000):
            self.run_sync()
        before = self.archive.db.execute(
            "SELECT id FROM records WHERE kind='attachment'"
        ).fetchone()[0]
        self.code = 200
        other = Archive(self.archive.folder)
        self.addCleanup(other.db.close)
        with patch("time.time", return_value=1800086399):
            self.assertTrue(sync(other, ["handlog"], new_only=True))
        self.assertEqual(self.downloads, [PDF])
        self.assertEqual(other.read(before)["coverage"], "unavailable")
        with patch("time.time", return_value=1800086400):
            self.assertTrue(sync(other, ["handlog"], new_only=True))
        self.assertEqual(self.downloads, [PDF, PDF])
        self.assertNotEqual(other.read(before)["coverage"], "unavailable")
        self.assertEqual(other.status()["handlog"]["unavailable_files"], 0)

    def test_manual_repair_and_full_history_bypass_cooldown(self):
        self.code = 404
        self.assertEqual(self.run_sync(), (True, "done"))
        self.code = 410
        self.assertEqual(self.run_sync(full=True), (True, "done"))
        self.assertEqual(self.downloads, [PDF, PDF])
        self.code = 200
        self.assertEqual(backfill(self.archive)["saved"], 1)
        self.assertEqual(self.archive.status()["handlog"]["unavailable_files"], 0)

    def test_temporary_file_failure_is_partial_and_can_retry_immediately(self):
        self.code = 503
        self.assertEqual(self.run_sync(new_only=True), (False, "partial"))
        self.assertFalse(self.archive.status()["handlog"]["success"])
        self.code = 200
        self.assertEqual(self.run_sync(new_only=True), (True, "done"))
        self.assertEqual(self.downloads, [PDF, PDF])
        self.assertEqual(self.archive.status()["handlog"]["issues"], [])

    def test_removed_link_is_reconciled_without_waiting_for_retry(self):
        self.run_sync()
        self.page = self.page.replace(PDF, "")
        self.assertEqual(self.run_sync(full=True), (True, "done"))
        self.assertEqual(self.archive.status()["handlog"]["unavailable_files"], 0)
        self.assertEqual(self.downloads, [PDF])

    def test_denial_from_mirror_itself_still_counts_as_partial(self):
        self.page = self.page.replace(
            PDF, "https://cuhandlog.ru/attachments/12345678-1234-1234-1234-123456789abc"
        )
        self.assertEqual(self.run_sync(), (False, "partial"))
        self.assertFalse(self.archive.status()["handlog"]["success"])

    def test_skipped_file_does_not_count_as_new_during_cooldown(self):
        self.assertEqual(self.run_sync(), (True, "done"))
        progress = []
        self.assertTrue(
            sync(self.archive, ["handlog"], new_only=True, progress=progress.append)
        )
        self.assertEqual(self.downloads, [PDF])
        self.assertEqual(progress[-1]["records"], 0)
        self.assertEqual(self.archive.status()["handlog"]["unavailable_files"], 1)

    def test_removed_saved_file_is_historical_until_the_same_link_returns(self):
        from cu_brief.entry import entry_details
        from cu_brief.study import file_path, originals

        self.code = 200
        page = self.page
        with patch(
            "cu_brief.handlog_files.native_text", return_value=("Регламент", "text")
        ):
            self.assertEqual(self.run_sync(full=True), (True, "done"))
        rid = self.archive.search("Регламент")[0]["id"]
        article = self.archive.db.execute(
            "SELECT id FROM records WHERE kind='handbook article'"
        ).fetchone()[0]
        self.assertEqual(entry_details(self.archive, article)["files"][0]["id"], rid)
        self.page = page.replace(f"({PDF})", "")
        for _ in range(2):
            self.assertEqual(self.run_sync(full=True), (True, "done"))
            info = entry_details(self.archive, article)
            self.assertEqual(info["files"], [])
            self.assertEqual([f["id"] for f in info["earlier_files"]], [rid])
            older = self.archive.search("Регламент")
            self.assertEqual(
                [(r["id"], r["kind"]) for r in older], [(rid, "archived attachment")]
            )
            self.assertTrue(entry_details(self.archive, rid)["file"]["saved"])
            self.assertEqual(file_path(self.archive, rid)[0].read_bytes(), b"document")
            listing = originals(self.archive, source="handlog")
            self.assertEqual(listing["files"][0]["kind"], "archived attachment")
            self.assertEqual(
                listing["coverage"]["handlog"],
                {"indexed": 0, "available": 0, "retained": 1},
            )
            self.assertEqual(self.archive.status()["handlog"]["retained_files"], 1)
            self.assertEqual(backfill(self.archive)["discovered"], 0)
            self.assertEqual(self.run_sync(new_only=True), (True, "done"))
        self.page = page
        self.assertEqual(self.run_sync(full=True), (True, "done"))
        self.assertEqual(self.archive.read(rid)["kind"], "attachment")
        self.assertEqual(entry_details(self.archive, article)["files"][0]["id"], rid)
        self.assertEqual(entry_details(self.archive, article)["earlier_files"], [])
        self.assertEqual(self.archive.status()["handlog"]["retained_files"], 0)
        self.assertEqual(self.downloads, [PDF])

    def test_only_exact_manifest_versions_are_retained(self):
        self.code = 200
        self.assertEqual(self.run_sync(full=True), (True, "done"))
        self.archive.db.execute("UPDATE file_originals SET version='different'")
        self.page = self.page.replace(f"({PDF})", "")
        self.assertEqual(self.run_sync(full=True), (True, "done"))
        self.assertEqual(
            self.archive.db.execute(
                "SELECT COUNT(*) FROM records WHERE kind LIKE '%attachment'"
            ).fetchone()[0],
            0,
        )

    def test_explicit_offline_repair_includes_previously_saved_blank_originals(self):
        from cu_brief.jobs import parse_saved

        self.code = 200
        with patch("cu_brief.handlog_files.native_text", return_value=("", "text")):
            self.run_sync(full=True)
        self.page = self.page.replace(f"({PDF})", "")
        self.run_sync(full=True)
        with patch(
            "cu_brief.extract.extract_original", return_value=("Регламент", "text")
        ) as read:
            self.assertTrue(parse_saved(self.archive, ["handlog"], "ocr", None))
            read.assert_called_once()
        self.assertEqual(
            self.archive.search("Регламент")[0]["kind"], "archived attachment"
        )
        self.assertEqual(self.downloads, [PDF])
