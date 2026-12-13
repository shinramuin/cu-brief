import os
import unittest
from pathlib import Path
from unittest.mock import patch

from cu_brief import auth
from cu_brief.common import Problem


class SessionReuseTest(unittest.TestCase):
    def test_direct_nixos_launch_prefers_native_node_and_preserves_other_platforms(
        self,
    ):
        import playwright

        bundled = (
            Path(playwright.__file__).parent
            / "driver"
            / ("node.exe" if os.name == "nt" else "node")
        )
        native = str(Path("native") / "bin" / "node")
        for platform, marker, found, expected in (
            ("linux", True, native, native),
            ("linux", False, native, str(bundled)),
            ("darwin", True, native, str(bundled)),
            ("win32", True, native, str(bundled)),
            ("linux", True, None, str(bundled)),
        ):
            with (
                self.subTest(platform=platform, marker=marker, found=found),
                patch.dict(
                    os.environ, {"PLAYWRIGHT_NODEJS_PATH": "", "CU_CHROME": "browser"}
                ),
                patch.object(auth.sys, "platform", platform),
                patch.object(
                    Path,
                    "is_file",
                    lambda p, present=marker: (
                        present if p == Path("/etc/NIXOS") else p == bundled
                    ),
                ),
                patch.object(auth.shutil, "which", return_value=found),
                patch("subprocess.Popen", side_effect=PermissionError) as spawn,
            ):
                with self.assertRaises(PermissionError):
                    auth._browser_signin(["mail"], progress=lambda *_: None)
                self.assertEqual(spawn.call_args.args[0][0], expected)

    def test_browser_signin_honors_playwright_node_override(self):
        runtime = "/native-runtime/node"
        with (
            patch.dict(os.environ, {"PLAYWRIGHT_NODEJS_PATH": runtime}),
            patch("subprocess.Popen", side_effect=PermissionError) as spawn,
            self.assertRaises(PermissionError),
        ):
            auth._browser_signin(["mail"])
        self.assertEqual(spawn.call_args.args[0][0], runtime)

    def test_group_only_signs_in_expired_service(self):
        with (
            patch.object(auth, "credentials", side_effect=lambda s: {"cookie": s}),
            patch.object(
                auth,
                "verify_session",
                side_effect=lambda source, data, *, pull: source == "time" and pull,
            ),
            patch.object(auth, "_browser_signin") as browser,
        ):
            auth.university("cu")
        browser.assert_called_once_with(["lms"])

    def test_valid_mail_skips_browser_dependency(self):
        with (
            patch.object(auth, "credentials", return_value={"cookie": "stored"}),
            patch.object(auth, "verify_session", return_value=True),
            patch.object(auth, "_browser_signin") as browser,
        ):
            auth.university("mail")
        browser.assert_not_called()

    def test_provider_failure_does_not_trigger_browser(self):
        with (
            patch.object(
                auth, "credentials", return_value={"base": auth.TIME, "cookie": "x"}
            ),
            patch.object(auth, "Api") as api,
            patch.object(auth, "_browser_signin") as browser,
        ):
            api.return_value.json.side_effect = Problem("Source returned HTTP 503")
            with self.assertRaisesRegex(Problem, "503"):
                auth.university("time")
        browser.assert_not_called()

    def test_locked_keyring_does_not_trigger_browser(self):
        with (
            patch.object(
                auth, "credentials", side_effect=Problem("Desktop keyring is locked")
            ),
            patch.object(auth, "_browser_signin") as browser,
            self.assertRaisesRegex(Problem, "locked"),
        ):
            auth.university("lms")
        browser.assert_not_called()

    def test_missing_signin_and_expired_passport_only_start_requested_services(self):
        from cu_brief.auth import MissingCredentials

        def creds(source):
            if source == "mail":
                raise MissingCredentials("Account setup needed")
            return {"cookie": "old"}

        with (
            patch.object(auth, "credentials", side_effect=creds),
            patch.object(
                auth,
                "verify_session",
                side_effect=Problem(
                    "Yandex session expired. Run cu-brief connect yandex"
                ),
            ),
            patch.object(auth, "_browser_signin") as browser,
        ):
            auth.university("yandex")
        browser.assert_called_once_with(["mail", "yandex"])

    def test_time_requires_valid_identity_response(self):
        with patch.object(auth, "Api") as api:
            api.return_value.json.return_value = {"message": "maintenance"}
            with self.assertRaises(Problem):
                auth.verify_session("time", {"base": auth.TIME})
            api.return_value.json.return_value = {"id": "person"}
            self.assertTrue(auth.verify_session("time", {"base": auth.TIME}))

    def test_calendar_alternate_connection_is_preserved(self):
        def stored(source):
            return (
                {"feeds": ["private"]} if source == "yandex" else {"cookie": "stored"}
            )

        with (
            patch.object(auth, "credentials", side_effect=stored),
            patch.object(auth, "verify_session", return_value=True) as verify,
            patch.object(auth, "_browser_signin") as browser,
        ):
            auth.university("yandex")
        verify.assert_called_once_with("mail", {"cookie": "stored"}, pull=True)
        browser.assert_not_called()

    def test_lms_catalog_endpoint_fallback_requires_identity(self):
        with patch.object(auth, "Api") as api:
            api.return_value.json.side_effect = [
                Problem("Source returned HTTP 404"),
                {"id": 123},
            ]
            self.assertTrue(auth.verify_session("lms", {"base": "https://my.cu.ru"}))
            self.assertEqual(api.return_value.json.call_count, 2)
