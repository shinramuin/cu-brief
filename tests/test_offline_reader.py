"""Desktop entry reads should not initialize network and HTML libraries."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from cu_brief.archive import Archive


class OfflineReaderTest(unittest.TestCase):
    def test_desktop_entry_opens_with_just_the_standard_library(self):
        with tempfile.TemporaryDirectory() as folder:
            archive = Archive(folder)
            try:
                archive.start("time").put(
                    "joined", "msg", "message", "Seminar", "Завтра в 15:00"
                )
            finally:
                archive.db.close()
            # Simulate a host without a system zoneinfo database (e.g. Windows).
            # A local record needs neither the calendar nor any site packages.
            result = subprocess.run(
                [sys.executable, "-S", "-m", "cu_brief.cli", "entry", "1"],
                cwd=Path(__file__).resolve().parents[1],
                env={
                    **os.environ,
                    "PYTHONPATH": "",
                    "PYTHONTZPATH": "",
                    "PYTHONIOENCODING": "utf-8",
                    "CU_BRIEF_HOME": folder,
                },
                capture_output=True,
                check=False,
                timeout=15,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["description"], "Завтра в 15:00")

    def test_listing_saved_files_does_not_load_downloaders_or_decoders(self):
        with tempfile.TemporaryDirectory() as folder:
            archive = Archive(folder)
            try:
                archive.start("handlog").put(
                    "handbook",
                    "rules",
                    "handbook article",
                    "Rules",
                    "https://static.centraluniversity.ru/rules.pdf",
                )
            finally:
                archive.db.close()
            result = subprocess.run(
                [
                    sys.executable,
                    "-S",
                    "-c",
                    (
                        "from cu_brief.archive import Archive;from cu_brief.study import originals;"
                        "print(originals(Archive(readonly=True))['coverage']['handlog']['indexed'])"
                    ),
                ],
                cwd=Path(__file__).resolve().parents[1],
                env={**os.environ, "PYTHONPATH": "", "CU_BRIEF_HOME": folder},
                capture_output=True,
                check=False,
                timeout=15,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), b"1")
