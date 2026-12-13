"""Expired service sessions must stop at the right boundary without retry storms."""

import io
import tempfile
import unittest
from contextlib import redirect_stderr
from unittest.mock import Mock, patch

from requests import Response

from cu_brief import auth, common, jobs
from cu_brief.archive import Archive
from cu_brief.extract import attachment


def response(code, *, target=None):
    value = Response()
    value.status_code = code
    value._content_consumed = True
    if target:
        value.headers["Location"] = target
    return value


class SessionExpiryTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.archive = Archive(folder.name)
        self.addCleanup(self.archive.db.close)
        self.client = Mock()
        self.enterContext(patch.object(common, "session", return_value=self.client))
        self.creds = {
            "base": "https://my.cu.ru",
            "cookie": "private-test",
            "agent": "test",
        }

    def test_expired_lms_stops_first_request_and_another_source_can_finish(self):
        scan = self.archive.start("lms")
        scan.put("c", "lesson", "lesson", "Earlier lecture")
        scan.finish()
        self.archive.db.execute(
            "UPDATE runs SET success='2026-01-01' WHERE source='lms'"
        )
        events = []
        self.client.request.side_effect = lambda *a, **k: response(401)
        errors = io.StringIO()
        with (
            patch.object(jobs, "credentials", return_value=self.creds),
            patch.object(jobs, "collect_links") as files,
            patch("cu_brief.sources.handlog.sync") as other,
            redirect_stderr(errors),
        ):
            self.assertFalse(
                jobs.sync(
                    self.archive,
                    ["lms", "handlog"],
                    new_only=True,
                    progress=events.append,
                )
            )
        self.client.request.assert_called_once()
        files.assert_not_called()
        other.assert_called_once()
        lms = [e for e in events if e.get("source") == "lms"][-1]
        self.assertEqual(lms["stage"], "failed")
        self.assertTrue(lms["sign_in_required"])
        self.assertEqual(
            events[-1], {"source": "handlog", "stage": "done", "records": 0}
        )
        status = self.archive.status()["lms"]
        self.assertEqual(status["success"], "2026-01-01")
        self.assertEqual(status["records"], 1)
        self.assertEqual([i["scope"] for i in status["issues"]], ["account"])
        self.assertNotIn("private-test", repr((events, status, errors.getvalue())))

    def test_only_authenticated_401_or_confirmed_yandex_sign_in_is_session_expiry(self):
        for code, target, expired in [
            (401, None, True),
            (403, None, False),
            (404, None, False),
            (429, None, False),
            (302, "https://passport.yandex.ru/auth?private=1", True),
            (302, "https://id.yandex.ru/auth/", True),
            (302, "https://id.yandex.ru/help", False),
            (302, "https://other.invalid/auth", False),
        ]:
            with self.subTest(code=code, target=target):
                api = common.Api("https://mail.yandex.ru", self.creds)
                self.client.request.return_value = response(code, target=target)
                with self.assertRaises(common.Problem) as issue:
                    api.request("GET", "/mail")
                self.assertEqual(
                    isinstance(issue.exception, common.SessionExpired), expired
                )
                self.assertNotIn("private=1", str(issue.exception))
                self.assertFalse(
                    self.client.request.call_args.kwargs["allow_redirects"]
                )
        with self.assertRaises(common.HttpProblem):
            common.checked(response(401))

    def test_authenticated_file_session_failure_stops_the_scope_and_preserves_old_copy(
        self,
    ):
        api = common.Api(common.TIME, self.creds)
        self.client.request.return_value = response(401)
        scan = self.archive.start("time", content="text")
        scan.put(
            "channel",
            "file",
            "attachment",
            "Earlier.txt",
            "Earlier text",
            version="old",
        )
        with self.assertRaises(common.SessionExpired), scan.guard("channel"):
            attachment(
                scan,
                "channel",
                "file",
                "new",
                "new.txt",
                "",
                lambda: api.request("GET", "/api/v4/files/x"),
            )
        self.assertEqual(self.archive.search("Earlier")[0]["coverage"], "text")
        self.assertEqual(scan.problem_count, 0)

    def test_renewal_probes_real_read_access_before_reusing_an_existing_session(self):
        def probe(source, data, *, pull=False):
            if pull:
                raise common.Problem("HTTP 401")
            return True

        with (
            patch.object(auth, "credentials", return_value=self.creds),
            patch.object(auth, "verify_session", side_effect=probe),
            patch.object(auth, "_browser_signin") as browser,
        ):
            auth.university("time")
        browser.assert_called_once_with(["time"])

    def test_redirect_is_not_a_sign_in_request_and_typed_expiry_needs_no_hint(self):
        for fault, status in (
            (common.SessionExpired("Account expired"), "signin"),
            (common.Problem("Reconnect if your session expired"), "unavailable"),
        ):
            with (
                self.subTest(status=status),
                patch.object(auth, "credentials", return_value=self.creds),
                patch.object(auth, "verify_session", side_effect=fault),
                patch.object(auth, "_browser_signin") as browser,
            ):
                self.assertEqual(auth.account_status()["time"], status)
                if status == "signin":
                    auth.university("time")
                    browser.assert_called_once_with(["time"])
                else:
                    with self.assertRaises(common.Problem):
                        auth.university("time")
                    browser.assert_not_called()
