"""Package a native build with its matching reader and third-party notices."""

import argparse
import json
import shutil
import subprocess
import tarfile
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "apps/desktop"


def stage_reader(source, dest):
    """Only distribute audited runtime files. Fail closed on missing files or symlinks."""
    manifest = Path(__file__).with_name("reader-files.txt").read_text(encoding="utf-8")
    for line in manifest.splitlines():
        relative = Path(line)
        if (
            relative.anchor
            or ".." in relative.parts
            or (
                relative.suffix not in (".py", ".cjs", ".sql")
                and line not in {"assessment_terms.json", "file_formats.json"}
            )
        ):
            raise ValueError(f"Invalid reader manifest entry: {line}")
        path = source / relative
        if (
            not path.is_file()
            or path.resolve() != source.parent.resolve() / source.name / relative
        ):
            raise ValueError(f"Missing or redirected reader file: {line}")
        target = dest / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)


def notices(dest):
    metadata = json.loads(
        subprocess.check_output(
            [
                "cargo",
                "metadata",
                "--locked",
                "--format-version",
                "1",
                "--manifest-path",
                str(APP / "Cargo.toml"),
            ]
        )
    )
    lines = []
    for crate in metadata["packages"]:
        if not crate["source"]:
            continue
        name = f"{crate['name']}-{crate['version']}"
        lines.append(f"{name}\t{crate['license'] or 'see crate distribution'}")
        src = Path(crate["manifest_path"]).parent
        for file in src.rglob("*"):
            if not file.is_file():
                continue
            if file.name.upper().startswith(
                ("LICENSE", "LICENCE", "COPYING", "NOTICE", "OFL", "UNLICENSE")
            ) or file.parent.name.lower() in ("licenses", "licences"):
                target = dest / name / file.relative_to(src)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(file, target)
    (dest / "crates.txt").write_text("\n".join(sorted(lines)) + "\n", encoding="utf-8")


def build(target):
    win = target.startswith("windows")
    suffix = ".exe" if win else ""
    output = ROOT / "dist"
    output.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output) as work:
        app = Path(work) / ("cu-brief-" + target)
        app.mkdir()
        for name in ("README.md", "LICENSE", "pyproject.toml", "uv.lock"):
            shutil.copyfile(ROOT / name, app / name)
        stage_reader(ROOT / "cu_brief", app / "cu_brief")
        binary = "cu-brief-desktop" + suffix
        shutil.copy2(APP / "target/release" / binary, app / binary)
        if win:
            shutil.copy2(ROOT / "packaging/CU Brief.cmd", app)
        else:
            name = "CU Brief.command" if target.startswith("macos") else "cu-brief"
            shutil.copy2(ROOT / "packaging/cu-brief", app / name)
        if target == "linux-x86_64":
            shutil.copy2(ROOT / "packaging/nixos.nix", app)
        licenses = app / "third-party"
        licenses.mkdir()
        for path in (APP / "assets").glob("LICENSE-*"):
            shutil.copy2(path, licenses)
        notices(licenses)
        package = Path(work) / (app.name + (".zip" if win else ".tar.gz"))
        if win:
            with zipfile.ZipFile(package, "w", zipfile.ZIP_DEFLATED) as z:
                for path in app.rglob("*"):
                    if path.is_file():
                        z.write(path, path.relative_to(work))
        else:
            with tarfile.open(package, "w:gz") as t:
                t.add(app, arcname=app.name)
        package.replace(output / package.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "target",
        choices=("linux-x86_64", "windows-x86_64", "macos-arm64", "macos-x86_64"),
    )
    build(parser.parse_args().target)
