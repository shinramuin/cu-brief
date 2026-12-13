"""Exercise browser lifecycle errors with a local, network-free driver double."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import playwright

DRIVER = Path(playwright.__file__).parent / "driver"
NODE = shutil.which("node") or str(DRIVER / ("node.exe" if os.name == "nt" else "node"))
SIGNIN = Path(__file__).resolve().parents[1] / "cu_brief" / "signin.cjs"

FAKE = """
const scenario = process.env.TEST_SIGNIN_STATE;
const pages = [];
const context = {
  pages: () => pages,
  async newPage() {
    const page = {
      url: () => "https://example.test/",
      evaluate: async () => "test",
      async goto() {
        if (scenario === "navigation") throw Error("opaque-provider-error");
        if (scenario === "closed" || (scenario === "second" && pages.length === 2)) pages.pop();
      }
    };
    pages.push(page);
    return page;
  },
  cookies: async () => scenario === "second" ? [{name:"example",value:"test"}] : []
};
if (scenario === "timeout") {
  let n = 0;
  Date.now = () => ++n * 3600000;
}
exports.chromium = {
  async launch() {
    if (scenario === "runtime") throw Error("opaque-launch-error");
    return {newContext: async () => context, close: async () => {}};
  }
};
"""


class BrowserDriverTest(unittest.TestCase):
    def invoke(self, scenario, *sources):
        with tempfile.TemporaryDirectory() as folder:
            module = Path(folder) / "fake.cjs"
            module.write_text(FAKE, encoding="utf-8")
            result = subprocess.run(
                [NODE, str(SIGNIN), str(module), "", *sources],
                input="{}\nverified\n",
                check=False,
                text=True,
                capture_output=True,
                env={**os.environ, "TEST_SIGNIN_STATE": scenario},
                timeout=8,
            )
        self.assertNotIn("opaque", result.stderr)
        return result.returncode

    def test_driver_distinguishes_browser_navigation_closure_and_timeout(self):
        for state, expected in (
            ("runtime", 11),
            ("navigation", 12),
            ("closed", 13),
            ("timeout", 14),
        ):
            with self.subTest(state=state):
                self.assertEqual(self.invoke(state, "lms"), expected)

    def test_closing_the_second_service_does_not_wait_on_an_already_verified_tab(self):
        self.assertEqual(self.invoke("second", "lms", "time"), 13)
