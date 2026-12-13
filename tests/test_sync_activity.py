"""The importer's public progress stream must remain free of private record data."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cu_brief.archive import Archive
from cu_brief.extract import attachment
from cu_brief.jobs import parse_saved, sync


class ActivityTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = Archive(tmp.name)
        self.addCleanup(self.archive.db.close)
        self.events = []
        self.observed = []

    def external_tool(self, args, *_, **kwargs):
        self.observed.append(
            (args[0], self.events[-1].get("activity"), self.events[-1]["stage"])
        )
        if args[0] == "whisper-cli":
            Path(args[-1] + ".txt").write_text("private transcript")
        return "private document"

    def test_decoders_publish_live_activity_without_paths_or_contents(self):
        def read(scan, *_):
            attachment(scan, "secret", "speech", 1, "private.mp3", "", lambda: b"audio")
            attachment(scan, "secret", "image", 1, "private.png", "", lambda: b"image")

        with (
            patch("cu_brief.sources.lms.sync", side_effect=read),
            patch("cu_brief.jobs.credentials", return_value={}),
            patch("cu_brief.extract.shutil.which", return_value="tool"),
            patch.dict("os.environ", {"CU_WHISPER_MODEL": "private model"}),
            patch("cu_brief.extract.execute", side_effect=self.external_tool),
        ):
            self.assertTrue(
                sync(self.archive, ["lms"], content="all", progress=self.events.append)
            )
        self.assertIn(("whisper-cli", "speech", "reading"), self.observed)
        self.assertIn(("tesseract", "ocr", "reading"), self.observed)
        self.assertNotIn("private", str(self.events))
        self.assertNotIn("secret", str(self.events))
        self.assertEqual(
            self.events[-1], {"source": "lms", "stage": "done", "records": 2}
        )

    def test_offline_decoder_failure_restores_stage(self):
        scan = self.archive.start("mail", content="text")
        attachment(scan, "box", "img", 1, "private.png", "", lambda: b"image")
        scan.finish()
        with (
            patch("cu_brief.extract.shutil.which", return_value="tool"),
            patch("cu_brief.extract.execute", side_effect=ValueError("private error")),
        ):
            self.assertFalse(
                parse_saved(self.archive, ["mail"], "ocr", self.events.append)
            )
        self.assertTrue(
            any(
                e.get("activity") == "ocr" and e["stage"] == "local"
                for e in self.events
            )
        )
        self.assertEqual(
            self.events[-1], {"source": "mail", "stage": "partial", "records": 1}
        )
        self.assertNotIn("private", str(self.events))

    def test_collection_counts_are_bounded_and_do_not_leak_names(self):
        from cu_brief.progress import SourceProgress, decoding, track

        status = SourceProgress("time", self.events.append)
        status.stage("reading")
        with (
            status.monitor(),
            patch("cu_brief.progress.time.monotonic", return_value=20),
        ):
            for i, row in enumerate(track("chats", ["private_chat"] * 900)):
                self.assertEqual(row, "private_chat")
                if i == 17:
                    with decoding("ocr"):
                        self.assertEqual(
                            self.events[-1]["work"],
                            {"unit": "chats", "processed": 17, "total": 900},
                        )
                status.record()
            status.stage("files")
        status.stage("done")
        work = [e["work"] for e in self.events if "work" in e]
        self.assertEqual(work[0], {"unit": "chats", "processed": 0, "total": 900})
        self.assertEqual(work[-1], {"unit": "chats", "processed": 900, "total": 900})
        self.assertLess(len(self.events), 11)
        self.assertNotIn("work", self.events[-2])
        self.assertNotIn("private_chat", str(self.events))
        self.assertEqual(
            self.events[-1], {"source": "time", "stage": "done", "records": 900}
        )

    def test_partial_time_refresh_counts_attempts_without_counting_them_as_successes(
        self,
    ):
        from cu_brief.common import Problem
        from cu_brief.sources import time

        def get(path, **params):
            if path.endswith("/users/me"):
                return {"id": "me", "username": "student"}
            if path.endswith("/teams"):
                return []
            if path.endswith("/channels"):
                return [{"id": str(n), "name": "secret", "type": "G"} for n in range(3)]
            if path.endswith("/1/posts"):
                raise Problem("Channel failed")
            if path.endswith("/posts"):
                return {"order": [], "posts": {}}
            self.fail(path)

        with (
            patch.object(time, "Api") as api,
            patch("cu_brief.jobs.credentials", return_value={}),
        ):
            api.return_value.json.side_effect = get
            self.assertFalse(
                sync(self.archive, ["time"], new_only=True, progress=self.events.append)
            )
        work = [e["work"] for e in self.events if "work" in e]
        self.assertEqual(work[-1], {"unit": "chats", "processed": 3, "total": 3})
        self.assertNotIn("secret", str(self.events))
        self.assertEqual(self.events[-1]["stage"], "partial")
        self.assertNotIn("work", self.events[-1])
