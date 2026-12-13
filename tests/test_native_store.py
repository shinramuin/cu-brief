import json
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from cu_brief import native_store
from cu_brief.common import Problem


class TestVault(unittest.TestCase):
    def test_bad_manifests_are_isolated_and_never_guide_cleanup_of_a_new_session(self):
        from cu_brief.common import UnreadableCredentials

        with (
            tempfile.TemporaryDirectory() as folder,
            patch.dict(os.environ, CU_BRIEF_HOME=folder),
        ):
            for bad in (
                "{",
                "null",
                '["other", 2]',
                json.dumps(["0" * 32, -1]),
                json.dumps(["0" * 32, True]),
                json.dumps(["0" * 32, 2**31]),
            ):
                data = {"cu-brief/example": bad}
                store = Mock()
                store.get_password.side_effect = lambda name, _, data=data: data.get(
                    name
                )
                store.set_password.side_effect = lambda name, _, value, data=data: (
                    data.update({name: value})
                )
                with (
                    self.subTest(bad=bad),
                    patch.object(native_store, "backend", return_value=store),
                ):
                    with self.assertRaises(UnreadableCredentials):
                        native_store.read("example")
                    self.assertEqual(store.get_password.call_count, 1)
                    native_store.write("example", {"sample": "new"})
                    self.assertEqual(native_store.read("example"), {"sample": "new"})
                    store.delete_password.assert_not_called()

    def test_partial_or_malformed_data_is_distinct_from_a_locked_store(self):
        from cu_brief.common import UnreadableCredentials

        with (
            tempfile.TemporaryDirectory() as folder,
            patch.dict(os.environ, CU_BRIEF_HOME=folder),
            patch.object(native_store, "backend") as backend,
        ):
            read = backend.return_value.get_password
            for part in (None, "sensitive-truncated", "[]"):
                read.side_effect = [json.dumps(["0" * 32, 1]), part]
                with self.assertRaises(UnreadableCredentials) as exc:
                    native_store.read("example")
                self.assertNotIn("sensitive", str(exc.exception))
            read.side_effect = RuntimeError("sensitive")
            with self.assertRaises(Problem) as exc:
                native_store.read("example")
            self.assertNotIsInstance(exc.exception, UnreadableCredentials)
            self.assertNotIn("sensitive", str(exc.exception))

    def test_missing_old_chunk_does_not_leave_the_other_known_parts_behind(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.dict(os.environ, CU_BRIEF_HOME=folder),
            patch.object(native_store, "backend") as backend,
        ):
            store = backend.return_value
            store.get_password.return_value = json.dumps(["a" * 32, 3])
            store.delete_password.side_effect = [None, KeyError(), None]
            native_store.write("example", {"sample": "new"})
            removed = [item.args[0] for item in store.delete_password.call_args_list]
            self.assertEqual(
                removed, ["cu-brief/example/" + "a" * 32 + f"/{i}" for i in range(3)]
            )

    def test_an_oversized_write_cannot_replace_the_existing_manifest(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.dict(os.environ, CU_BRIEF_HOME=folder),
            patch.object(native_store, "backend") as vault,
        ):
            with self.assertRaises(Problem):
                native_store.write("example", {"sample": "x" * 1_100_000})
            vault.assert_not_called()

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
