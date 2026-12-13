"""Session storage for macOS Keychain and Windows Credential Manager."""

import json
import re
import sys
import uuid
from contextlib import contextmanager, suppress

from .archive import home
from .common import Problem, UnreadableCredentials
from .locking import LOCK_EX, flock

# Keep a corrupt manifest from requesting an unbounded number of native
# keyring operations. These entries hold sign-in data only.
PART_SIZE = 1000
MAX_PARTS = 1024


def backend():
    if sys.platform == "win32":
        from keyring.backends.Windows import WinVaultKeyring

        store = WinVaultKeyring()
        store.persist = "local machine"
        return store
    from keyring.backends.macOS import Keyring

    return Keyring()


@contextmanager
def vault(source):
    directory = home()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / (source + ".vault.lock")).open("a") as lock:
        flock(lock, LOCK_EX)
        try:
            yield backend()
        except UnreadableCredentials:
            raise
        except Exception:  # noqa: BLE001 - platform errors may contain private data
            raise Problem("Desktop keyring unavailable or locked") from None


def has(source):
    with vault(source) as store:
        return store.get_password("cu-brief/" + source, "session") is not None


def _parts(manifest):
    """Only our own manifest format can select chunk names for reads or cleanup."""
    try:
        pair = json.loads(manifest)
    except (ValueError, TypeError, RecursionError):
        raise UnreadableCredentials() from None
    if (
        not isinstance(pair, list)
        or len(pair) != 2
        or not isinstance(pair[0], str)
        or not re.fullmatch(r"[0-9a-f]{32}", pair[0])
        or type(pair[1]) is not int
        or not 1 <= pair[1] <= MAX_PARTS
    ):
        raise UnreadableCredentials()
    return pair


def read(source):
    name = "cu-brief/" + source
    with vault(source) as store:
        manifest = store.get_password(name, "session")
        if manifest is None:
            return None
        generation, count = _parts(manifest)
        chunks = []
        for i in range(count):
            part = store.get_password(f"{name}/{generation}/{i}", "session")
            if not isinstance(part, str) or not 1 <= len(part) <= PART_SIZE:
                raise UnreadableCredentials()
            chunks.append(part)
        try:
            result = json.loads("".join(chunks))
        except (ValueError, RecursionError):
            raise UnreadableCredentials() from None
        if not isinstance(result, dict):
            raise UnreadableCredentials()
        return result


def write(source, data):
    # ASCII chunks stay below the Windows generic credential limit in UTF-16.
    name = "cu-brief/" + source
    payload = json.dumps(data, ensure_ascii=True)
    if len(payload) > MAX_PARTS * PART_SIZE:
        raise Problem("Sign-in data is too large for the desktop keyring")
    parts = [payload[i : i + PART_SIZE] for i in range(0, len(payload), PART_SIZE)]
    generation = uuid.uuid4().hex
    with vault(source) as store:
        previous = store.get_password(name, "session")
        written = []
        try:
            for i, part in enumerate(parts):
                key = f"{name}/{generation}/{i}"
                store.set_password(key, "session", part)
                written.append(key)
            store.set_password(name, "session", json.dumps([generation, len(parts)]))
        except Exception:
            for key in written:
                with suppress(Exception):
                    store.delete_password(key, "session")
            raise
        if previous:
            try:
                old, count = _parts(previous)
            except UnreadableCredentials:
                # The new entry is committed. Never guess which old parts to remove.
                return
            for i in range(count):
                with suppress(Exception):
                    store.delete_password(f"{name}/{old}/{i}", "session")
