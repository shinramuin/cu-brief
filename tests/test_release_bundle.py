"""Release boundaries. No desktop build or network required."""

import runpy
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
stage_reader = runpy.run_path(str(ROOT / "packaging/bundle.py"))["stage_reader"]


class BundleTests(unittest.TestCase):
    def test_release_versions_agree(self):
        def metadata(path):
            return tomllib.loads((ROOT / path).read_text(encoding="utf-8"))

        reader = metadata("pyproject.toml")["project"]
        desktop = metadata("apps/desktop/Cargo.toml")["package"]
        version = reader["version"]
        self.assertEqual(desktop["version"], version)
        for manifest, lock in (
            (reader, "uv.lock"),
            (desktop, "apps/desktop/Cargo.lock"),
        ):
            with self.subTest(lock=lock):
                versions = [
                    package["version"]
                    for package in metadata(lock)["package"]
                    if package["name"] == manifest["name"]
                ]
                self.assertEqual(versions, [version])
        nix = (ROOT / "apps/desktop/default.nix").read_text(encoding="utf-8")
        self.assertIn(f'version = "{version}";', nix)

    def test_release_contains_every_runtime_module_and_only_runtime_files(self):
        source = ROOT / "cu_brief"
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "reader"
            stage_reader(source, dest)
            actual = {p.relative_to(dest) for p in dest.rglob("*") if p.is_file()}
            expected = {
                p.relative_to(source)
                for p in source.rglob("*")
                if p.suffix in (".py", ".cjs", ".sql")
                or p.name in {"assessment_terms.json", "file_formats.json"}
            }
            self.assertEqual(actual, expected)

    def test_unrelated_local_files_are_excluded_and_missing_module_aborts(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source"
            stage_reader(ROOT / "cu_brief", source)
            for name in (".env", "archive.sqlite3", "notes.py", "sources/debug.log"):
                (source / name).write_bytes(b"fixture")
            dest = Path(tmp) / "bundle"
            stage_reader(source, dest)
            self.assertFalse(
                any(
                    p.read_bytes() == b"fixture" for p in dest.rglob("*") if p.is_file()
                )
            )
            (source / "jobs.py").unlink()
            with self.assertRaises(ValueError):
                stage_reader(source, Path(tmp) / "incomplete")

    def test_reader_refuses_redirected_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source"
            stage_reader(ROOT / "cu_brief", source)
            target = source / "jobs.py"
            target.unlink()
            try:
                target.symlink_to(source / "auth.py")
            except OSError:
                self.skipTest("Symlinks unavailable on this host")
            with self.assertRaises(ValueError):
                stage_reader(source, Path(tmp) / "dest")
