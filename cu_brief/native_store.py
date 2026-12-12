"""Session storage for macOS Keychain and Windows Credential Manager."""

import json
import sys
import uuid
from contextlib import contextmanager, suppress

from .archive import home
from .common import Problem
from .locking import LOCK_EX, flock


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
        except Exception as exc:
            raise Problem("Desktop keyring unavailable or locked") from exc


def has(source):
    with vault(source) as store:
        return store.get_password("cu-brief/" + source, "session") is not None


def read(source):
    name = "cu-brief/" + source
    with vault(source) as store:
        manifest = store.get_password(name, "session")
        if manifest is None:
            return None
        generation, count = json.loads(manifest)
        return json.loads(
            "".join(
                store.get_password(f"{name}/{generation}/{i}", "session")
                for i in range(count)
            )
        )


def write(source, data):
    # ASCII chunks stay below the Windows generic credential limit in UTF-16.
    name = "cu-brief/" + source
    payload = json.dumps(data, ensure_ascii=True)
    parts = [payload[i : i + 1000] for i in range(0, len(payload), 1000)]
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
            old, count = json.loads(previous)
            for i in range(count):
                with suppress(Exception):
                    store.delete_password(f"{name}/{old}/{i}", "session")
