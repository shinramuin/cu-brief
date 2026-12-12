import unittest
from unittest.mock import patch

from cu_brief import auth, yandex_web
from cu_brief.common import Problem


class DesktopConnectionTests(unittest.TestCase):
    def test_account_reuses_one_browser_for_all_missing_services(self):
        with (
            patch.object(
                auth, "credentials", side_effect=auth.MissingCredentials("missing")
            ),
            patch.object(auth, "_browser_signin") as browser,
        ):
            auth.university("account")
        browser.assert_called_once_with(["lms", "time", "mail", "yandex"])

    def test_changed_yandex_page_is_not_evidence_of_expiry(self):
        with (
            patch.object(yandex_web, "page", return_value="<html>Maintenance</html>"),
            self.assertRaises(Problem) as issue,
        ):
            yandex_web.bootstrap(None)
        self.assertNotIn("expired", str(issue.exception))

    def test_access_checks_keep_service_failures_independent(self):
        def verify(source, creds, *, pull):
            self.assertTrue(pull)
            if source == "time":
                raise Problem("Source returned HTTP 503")
            return True

        with (
            patch.object(auth, "credentials", return_value={"cookie": "example"}),
            patch.object(auth, "verify_session", side_effect=verify),
        ):
            self.assertEqual(
                auth.account_status(),
                {
                    "lms": "ok",
                    "time": "unavailable",
                    "mail": "ok",
                    "yandex": "ok",
                },
            )
