import os
import tempfile
import unittest
from unittest.mock import patch

from cu_brief import native_store
from cu_brief.common import Problem


class TestVault(unittest.TestCase):
    def test_large_sessions_and_interrupted_replacement(self):
        class Store:
            def __init__(self):
                self.items = {}
                self.fail_manifest = False

            def get_password(self, key, user):
                return self.items.get(key)

            def set_password(self, key, user, value):
                if self.fail_manifest and key == "cu-brief/example":
                    raise RuntimeError("locked")
                assert len(value.encode("utf-16-le")) <= 2000
                self.items[key] = value

            def delete_password(self, key, user):
                del self.items[key]

        store = Store()
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.dict(os.environ, CU_BRIEF_HOME=folder),
            patch.object(native_store, "backend", return_value=store),
        ):
            self.assertIsNone(native_store.read("example"))
            first = {"sample": "Ж" * 2048}
            native_store.write("example", first)
            self.assertTrue(native_store.has("example"))
            saved = dict(store.items)
            store.fail_manifest = True
            with self.assertRaises(Problem):
                native_store.write("example", {"sample": "second"})
            self.assertEqual(store.items, saved)
            self.assertEqual(native_store.read("example"), first)
            store.fail_manifest = False
            native_store.write("example", {})
            self.assertEqual(native_store.read("example"), {})
            self.assertEqual(len(store.items), 2)
