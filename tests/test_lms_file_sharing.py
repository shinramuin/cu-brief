"""LMS returns a file both on the exercise and the student's task."""

import tempfile
import unittest
from unittest.mock import Mock, patch

from cu_brief.archive import Archive, Scan
from cu_brief.common import Problem
from cu_brief.library import original_path
from cu_brief.sources import lms


class LmsFileSharingTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = Archive(tmp.name)
        self.addCleanup(self.archive.db.close)
        self.api = Mock()
        self.get = self.enterContext(
            patch.object(lms, "file_response", return_value=b"data")
        )
        self.parse = self.enterContext(
            patch("cu_brief.extract.extract_original", return_value=("Notes", "text"))
        )
        self.first = ("course/3", "lesson/11/24")
        self.second = ("task/95", "task")

    def read(
        self,
        pair,
        *,
        version=5,
        path="path/shared.pdf",
        name="handout.pdf",
        profile="text",
        new=False,
    ):
        scan = Scan(self.archive, "lms")
        scan.content, scan.new_only = profile, new
        scope, key = pair
        lms.store_files(
            scan,
            self.api,
            scope,
            key,
            [{"filename": path, "version": version, "name": name}],
            "https://my.cu.ru/learn/" + scope,
            "Group",
        )
        row = self.archive.db.execute(
            "SELECT * FROM records WHERE scope=? AND parent=? AND kind='attachment'",
            pair,
        ).fetchone()
        return row, original_path(
            self.archive, "lms", scope, row["key"], row["version"]
        )

    def test_exact_identity_reuses_both_bytes_and_extraction_across_passes(self):
        a, p = self.read(self.first)
        b, q = self.read(self.second, new=True)
        self.get.assert_called_once()
        self.parse.assert_called_once()
        self.assertNotEqual(a["id"], b["id"])
        self.assertNotEqual(a["url"], b["url"])
        self.assertEqual((a["parent"], b["parent"]), ("lesson/11/24", "task"))
        self.assertEqual(len(self.archive.search("Notes")), 2)
        self.assertNotEqual(p, q)
        self.assertTrue(p.samefile(q))
        self.assertEqual((b["coverage"], b["state"]), (a["coverage"], a["state"]))
        p.unlink()
        self.assertEqual(q.read_bytes(), b"data")
        saved, restored = self.read(self.first)
        self.assertTrue(restored.samefile(q))
        self.assertEqual(a["id"], saved["id"])
        self.get.assert_called_once()

    def test_matching_name_or_size_is_not_an_identity(self):
        self.read(self.first)
        self.read(self.second, version=6)
        self.read(("task/6", "task"), path="other/shared.pdf")
        self.assertEqual(self.get.call_count, 3)
        self.assertEqual(self.parse.call_count, 3)

    def test_profile_upgrade_reuses_only_bytes_and_can_retry_failed_decode(self):
        self.parse.side_effect = [
            ("Draft", "partial"),
            Problem("missing reader"),
            ("Complete", "text"),
        ]
        self.read(self.first, profile="text")
        failed, _ = self.read(self.second, profile="ocr")
        self.assertEqual(failed["coverage"], "unparsed")
        fixed, _ = self.read(self.second, profile="ocr")
        self.assertEqual((fixed["coverage"], fixed["body"]), ("text", "Complete"))
        self.assertEqual(self.parse.call_count, 3)
        self.get.assert_called_once()

    def test_complete_ocr_pass_is_reused_and_cannot_be_downgraded(self):
        self.parse.return_value = ("Page 1", "partial")
        a, _ = self.read(self.first, profile="ocr")
        b, _ = self.read(self.second, profile="text")
        self.assertEqual(a["state"], b["state"])
        self.get.assert_called_once()
        self.parse.assert_called_once()

    def test_unavailable_ref_does_not_prevent_later_repair(self):
        self.get.side_effect = [Problem("offline"), b"data"]
        initial, _ = self.read(self.first)
        self.assertEqual(initial["coverage"], "unavailable")
        self.read(self.second)
        recovered, _ = self.read(self.first, new=True)
        self.assertEqual(initial["id"], recovered["id"])
        self.assertEqual(recovered["coverage"], "text")
        self.assertEqual(self.get.call_count, 2)
        self.parse.assert_called_once()
        self.assertFalse(list(self.archive.db.execute("SELECT scope FROM issues")))

    def test_changed_visible_copy_is_not_reused_as_an_original(self):
        _, p = self.read(self.first)
        p.unlink()
        p.write_bytes(b"edit")
        row, q = self.read(self.second)
        self.assertEqual(row["coverage"], "text")
        self.assertEqual(q.read_bytes(), b"data")
        self.assertEqual(self.get.call_count, 2)

    def test_names_with_unrelated_file_types_do_not_share_extraction(self):
        self.read(self.first)
        self.read(self.second, name="handout.txt")
        self.get.assert_called_once()
        self.assertEqual(self.parse.call_count, 2)

    def test_modified_hard_link_is_rejected_even_when_size_still_matches(self):
        _, p = self.read(self.first)
        p.chmod(0o600)
        p.write_bytes(b"edit")
        row, q = self.read(self.second)
        self.assertEqual(row["coverage"], "unavailable")
        self.assertIsNone(q)
        self.assertIn("digest", row["body"])
        self.assertEqual(self.get.call_count, 1)
        self.parse.assert_called_once()
