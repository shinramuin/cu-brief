"""Private, content-deduplicated originals, with a record and version manifest."""

import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import unicodedata
from contextlib import contextmanager
from pathlib import Path

from .common import Problem
from .file_io import max_bytes
from .progress import checkpoint


class DiskReserve(Problem):
    pass


def _private_directory(path):
    if path.is_symlink():
        raise Problem("Unexpected symlink in file library")
    path.mkdir(mode=0o700, exist_ok=True)


def _segment(value, limit=120):
    value = unicodedata.normalize("NFC", str(value)).split("?", 1)[0].split("#", 1)[0]
    value = re.sub(
        r"(?i)(?:token|password|signature|secret|authorization|cookie)\s*[=:].*",
        "redacted",
        value,
    )
    value = "".join(
        "_" if unicodedata.category(c).startswith("C") else c for c in value
    )
    value = re.sub(r'[\\/:*?"<>|]+', "_", value).strip(" .")
    name = value.encode()[:limit].decode(errors="ignore").strip(" .") or "unnamed"
    if re.fullmatch(
        r"CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³]", name.split(".")[0], re.IGNORECASE
    ):
        name = "_" + name
    return name


def original_path(archive, source, scope, key, version):
    try:
        row = archive.db.execute(
            "SELECT path FROM file_originals WHERE source=? AND scope=? AND key=? AND version=?",
            tuple(map(str, (source, scope, key, version))),
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table: file_originals" in str(exc):
            return None
        raise
    return manifest_path(archive, row[0] if row else None)


def manifest_path(archive, relative):
    """Validate a version-matched file path from a single or joined manifest lookup."""
    if relative is not None:
        path = (archive.folder / "files" / relative).absolute()
        root = archive.folder.absolute() / "files"
        if not path.is_relative_to(root) or ".." in path.relative_to(root).parts:
            raise Problem("Invalid file library path")
        if any(p.is_symlink() for p in (path, *path.parents) if p.is_relative_to(root)):
            raise Problem("Unexpected symlink in file library")
        if path.is_file():
            return path
    return None


def _check_space(root, incoming, reserve):
    if shutil.disk_usage(root).free < incoming + reserve:
        raise DiskReserve("Original file would exceed the library disk reserve")


def _object_path(root, digest):
    folder = root / ".objects" / digest[:2]
    _private_directory(folder)
    obj = folder / digest
    if obj.is_symlink():
        raise Problem("Unexpected symlink in file library")
    return obj


@contextmanager
def _incoming(folder):
    with tempfile.NamedTemporaryFile(
        dir=folder, prefix=".incoming-", delete=False
    ) as tmp:
        try:
            yield tmp
        finally:
            tmp.close()
            Path(tmp.name).unlink(missing_ok=True)


def _publish_temp(tmp, obj):
    tmp.flush()
    if os.name != "nt":
        os.fchmod(tmp.fileno(), 0o400)
    os.fsync(tmp.fileno())
    tmp.close()
    try:
        os.link(tmp.name, obj)
    except FileExistsError:
        if obj.is_symlink() or not obj.is_file():
            raise Problem("Unexpected file library object") from None


def _check_cap(size, cap):
    if cap is not None and size > cap:
        raise Problem("Original file exceeds CU_ORIGINAL_MIB")


def _store_object(root, data):
    reserve = max(0, int(os.getenv("CU_LIBRARY_RESERVE_MIB", "8192"))) * 1024**2
    configured = os.getenv("CU_ORIGINAL_MIB")
    cap = int(configured) * 1024**2 if configured else None
    if isinstance(data, (bytes, bytearray, memoryview)):
        size = len(data)
        if size > max_bytes():
            raise Problem("File exceeds CU_FILE_MIB")
        _check_cap(size, cap)
        digest = hashlib.sha256(data).hexdigest()
        obj = _object_path(root, digest)
        if not obj.exists():
            _check_space(root, size, reserve)
            with _incoming(obj.parent) as tmp:
                tmp.write(data)
                _publish_temp(tmp, obj)
        return obj, digest, size

    # A streamed response is consumed while the caller's HTTP session is alive.
    with data as response:
        if response.status_code == 206 or "Content-Range" in response.headers:
            raise Problem("Source returned a partial response to a full-file request")
        if response.status_code in (204, 205):
            raise Problem("Source returned no file content")
        length = response.headers.get("Content-Length", "")
        expected = (
            int(length)
            if length.isdigit() and not response.headers.get("Content-Encoding")
            else None
        )
        _check_cap(expected or 0, cap)
        _check_space(root, expected or 0, reserve)
        hasher = hashlib.sha256()
        size = 0
        with _incoming(root / ".objects") as tmp:
            for chunk in response.iter_content(256 * 1024):
                checkpoint()
                size += len(chunk)
                _check_cap(size, cap)
                _check_space(root, len(chunk), reserve)
                tmp.write(chunk)
                hasher.update(chunk)
            if expected is not None and size != expected:
                raise Problem(
                    "Source download was incomplete (Content-Length mismatch)"
                )
            digest = hasher.hexdigest()
            obj = _object_path(root, digest)
            if not obj.exists():
                _publish_temp(tmp, obj)
    return obj, digest, size


def save_original(archive, source, scope, key, version, name, data, *, channel=""):
    """Save bytes or a context-managed, streaming HTTP response; return the visible path."""
    root = (archive.folder / "files").absolute()
    _private_directory(root)
    _private_directory(root / ".objects")
    obj, digest, size = _store_object(root, data)
    return _publish_reference(
        archive, source, scope, key, version, name, channel, obj, digest, size
    )


def share_original(archive, source, scope, key, version, name, channel, prior):
    """Give an exact-version reference its own link to a verified library object."""
    src = original_path(archive, source, prior["scope"], prior["key"], version)
    if not src:
        return None
    digest, size = archive.db.execute(
        "SELECT sha256,size FROM file_originals WHERE source=? AND scope=? AND key=? AND version=?",
        (source, prior["scope"], prior["key"], str(version)),
    ).fetchone()
    if not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise Problem("Invalid file library digest")
    root = (archive.folder / "files").absolute()
    _private_directory(root / ".objects")
    obj = _object_path(root, digest)
    if not obj.is_file() or not src.samefile(obj):
        return None
    with obj.open("rb") as f:
        if (
            os.fstat(f.fileno()).st_size != size
            or hashlib.file_digest(f, "sha256").hexdigest() != digest
        ):
            raise Problem("Saved file no longer matches its library digest")
    return _publish_reference(
        archive, source, scope, key, version, name, channel, obj, digest, size
    )


def _publish_reference(
    archive, source, scope, key, version, name, channel, obj, digest, size
):
    identity = tuple(map(str, (source, scope, key, version)))
    root = (archive.folder / "files").absolute()
    source_dir = root / _segment(source)
    _private_directory(source_dir)
    label = _segment(channel or scope)
    if source in {"time", "telegram", "mail"} and channel:
        scope_tag = hashlib.sha256(str(scope).encode()).hexdigest()[:10]
        label = f"{label} [{scope_tag}]"
    group = source_dir / label
    _private_directory(group)
    filename = Path(
        _segment(re.split(r"[\\/]", str(name).split("?", 1)[0].split("#", 1)[0])[-1])
    )
    tag = hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:16]
    path = group / f"{filename.stem} [{tag}-{digest[:12]}]{filename.suffix}"
    try:
        os.link(obj, path)
    except FileExistsError:
        if path.is_symlink() or not obj.samefile(path):
            raise Problem("Library filename collision") from None
    archive.db.execute("""CREATE TABLE IF NOT EXISTS file_originals(
        source TEXT, scope TEXT, key TEXT, version TEXT, path TEXT, sha256 TEXT, size INTEGER,
        PRIMARY KEY(source,scope,key,version))""")
    archive.db.execute(
        """INSERT INTO file_originals VALUES(?,?,?,?,?,?,?)
        ON CONFLICT(source,scope,key,version) DO UPDATE SET
        path=excluded.path, sha256=excluded.sha256, size=excluded.size""",
        (*identity, str(path.relative_to(root)), digest, size),
    )
    return path
