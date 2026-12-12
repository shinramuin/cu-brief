import argparse
import io
import tempfile
import unittest
from contextlib import closing, redirect_stderr
from pathlib import Path
from unittest.mock import patch

from cu_brief import cli
from cu_brief.archive import Archive


class LocalCommandTest(unittest.TestCase):
    def test_removed_commands_and_options_are_rejected_before_dispatch(self):
        for args in (
            ["gui"],
            ["ask"],
            ["desktop-history"],
            ["desktop-question"],
            ["run", "--ai"],
            ["watch", "--ai"],
            ["run", "--question", "hello"],
        ):
            with self.subTest(args=args), patch("sys.argv", ["cu-brief", *args]):
                with (
                    redirect_stderr(io.StringIO()),
                    self.assertRaises(SystemExit) as result,
                ):
                    cli.arguments()
                self.assertEqual(result.exception.code, 2)

    def test_partial_sync_still_writes_a_local_brief(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Archive(directory)
            with closing(archive.db):
                previous = Path(directory, "investigation.md")
                previous.write_text("previous report")
                args = argparse.Namespace(source=["lms"], full=False, days=7)
                with (
                    patch.object(cli, "sync", return_value=False) as sync,
                    patch(
                        "subprocess.Popen",
                        side_effect=AssertionError("unexpected child"),
                    ),
                ):
                    self.assertFalse(cli.job(archive, args))
                sync.assert_called_once_with(archive, ["lms"], False)
                self.assertTrue(Path(directory, "brief.md").read_text().strip())
                self.assertEqual(previous.read_text(), "previous report")
