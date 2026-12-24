"""Unit tests for scripts/validate_env.py, with simulated GitHub and GHCR
answers (no network). Run: python -m unittest discover tests
"""

import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import validate_env  # noqa: E402

ENV_FILE = """\
version: 1
environment: preprod
services:
  app-web:
    repo: Astrea-EIP/app-web
    version: v0.3.1
  app-mobile:
    repo: Astrea-EIP/app-mobile
    version: v0.3.1
  api-back:
    repo: Astrea-EIP/api-back
    version: v0.10.0
  core-moteur:
    repo: Astrea-EIP/core-moteur
    version: v0.4.0
"""


def response(status, payload=None):
    r = mock.Mock()
    r.status_code = status
    r.json.return_value = payload or {}
    return r


class ValidateEnvTest(unittest.TestCase):
    def setUp(self):
        validate_env.RATE_LIMIT_INTERVAL = 0
        handle, self.path = tempfile.mkstemp(suffix=".yml")
        with os.fdopen(handle, "w", encoding="utf-8") as f:
            f.write(ENV_FILE)
        self.addCleanup(os.remove, self.path)
        self.tag = mock.patch.object(validate_env, "check_tag", return_value=True).start()
        self.token = mock.patch.object(
            validate_env.GHCR_SESSION, "get", return_value=response(200, {"token": "t"})
        ).start()
        self.head = mock.patch.object(validate_env.GHCR_SESSION, "head").start()
        self.addCleanup(mock.patch.stopall)

    def run_validate(self, **kwargs):
        out = io.StringIO()
        with redirect_stdout(out):
            ok = validate_env.validate(self.path, **kwargs)
        return ok, out.getvalue()

    def checked_urls(self):
        return [c.args[0] for c in self.head.call_args_list]

    def test_all_images_present(self):
        self.head.return_value = response(200)
        ok, out = self.run_validate()
        self.assertTrue(ok)
        self.assertIn("[OK]", out)
        self.assertEqual(
            self.checked_urls(),
            [
                "https://ghcr.io/v2/astrea-eip/app-web/manifests/v0.3.1",
                "https://ghcr.io/v2/astrea-eip/api-back/manifests/v0.10.0",
                "https://ghcr.io/v2/astrea-eip/graphhopper/manifests/v0.4.0",
            ],
        )

    def test_app_mobile_has_no_image(self):
        self.head.return_value = response(200)
        self.run_validate()
        self.assertFalse(any("app-mobile" in url for url in self.checked_urls()))

    def test_missing_image_fails_with_service_version_and_image(self):
        def head(url, **kwargs):
            return response(404 if "graphhopper" in url else 200)

        self.head.side_effect = head
        ok, out = self.run_validate()
        self.assertFalse(ok)
        self.assertIn(
            "core-moteur: image ghcr.io/astrea-eip/graphhopper:v0.4.0 not found on GHCR", out
        )
        self.assertNotIn("app-web:", out)

    def test_access_denied_by_registry(self):
        self.head.return_value = response(403)
        ok, out = self.run_validate()
        self.assertFalse(ok)
        self.assertIn("api-back: access denied to ghcr.io/astrea-eip/api-back:v0.10.0", out)
        self.assertIn("GHCR_TOKEN", out)

    def test_access_denied_when_token_refused(self):
        self.token.return_value = response(401)
        ok, out = self.run_validate()
        self.assertFalse(ok)
        self.assertEqual(out.count("access denied"), 3)
        self.head.assert_not_called()

    def test_allow_denied_only_warns_and_says_images_not_checked(self):
        self.head.return_value = response(403)
        ok, out = self.run_validate(allow_denied=True)
        self.assertTrue(ok)
        self.assertEqual(out.count("image not checked"), 3)
        self.assertIn("images not checked: app-web, api-back, core-moteur", out)
        self.assertNotIn("tags and images", out)

    def test_allow_denied_still_fails_on_missing_image(self):
        self.head.side_effect = lambda url, **kwargs: response(404 if "app-web" in url else 403)
        ok, out = self.run_validate(allow_denied=True)
        self.assertFalse(ok)
        self.assertIn("app-web: image ghcr.io/astrea-eip/app-web:v0.3.1 not found on GHCR", out)

    def test_unexpected_registry_answer(self):
        self.head.return_value = response(500)
        ok, out = self.run_validate()
        self.assertFalse(ok)
        self.assertIn("could not check ghcr.io/astrea-eip/app-web:v0.3.1", out)

    def test_skip_images_only_checks_tags(self):
        ok, out = self.run_validate(check_images=False)
        self.assertTrue(ok)
        self.assertIn("images skipped", out)
        self.head.assert_not_called()

    def test_invalid_tag_does_not_check_image(self):
        self.tag.return_value = False
        ok, out = self.run_validate()
        self.assertFalse(ok)
        self.assertIn("app-web: invalid version tag v0.3.1", out)
        self.head.assert_not_called()

    def test_output_encodes_in_cp1252(self):
        self.head.side_effect = lambda url, **kwargs: response(404 if "app-web" in url else 200)
        _, out = self.run_validate()
        out.encode("cp1252")
        self.assertTrue(out.isascii())


if __name__ == "__main__":
    unittest.main()
