"""Verify local key setup without real keys, external requests or paid generations."""

import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from ai_provider import ClaudeProvider, WebKeyError
import server
from test_accounts_sales_http import PASSWORD, QuietHandler, market
from http.cookiejar import CookieJar
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener


# These deliberately unusable fixtures never leave this local test process.
FIRST_KEY = "sk-ant-api03-TEST-ONLY-UNUSABLE-" + "A" * 48
SECOND_KEY = "sk-ant-api03-TEST-ONLY-UNUSABLE-" + "B" * 48
REJECTED_KEY = "sk-ant-api03-TEST-ONLY-UNUSABLE-" + "C" * 48


class ClaudeSettingsHttpTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.database = Path(self.directory.name) / "legacy.sqlite3"
        self.responses = []
        self.verified = []
        self.environment = patch.dict(os.environ, {}, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        # Status may inspect SDK availability; no SDK or external service is needed.
        self.sdk = patch.object(ClaudeProvider, "_sdk", return_value=object())
        self.sdk.start()
        self.addCleanup(self.sdk.stop)
        self.generations = patch.object(ClaudeProvider, "generate", side_effect=AssertionError("No paid generations in settings tests"))
        self.generate_mock = self.generations.start()
        self.addCleanup(self.generations.stop)
        self.start_server()
        self.addCleanup(self.stop)
        self.anonymous = self.client()
        self.owner, self.owner_user = self.register("Owner")

    def start_server(self):
        self.http = server.AssetTrackerServer(("127.0.0.1", 0), QuietHandler)
        self.http.database = self.database
        self.http.claude_key_verifier = self.verified.append
        self.http.ai_chart_provider = market
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.http.server_port}"

    def close_server(self):
        self.http.shutdown()
        self.http.server_close()
        self.thread.join()

    def stop(self):
        self.close_server()
        try:
            self.assert_secrets_are_private()
        finally:
            self.directory.cleanup()

    @staticmethod
    def client():
        return build_opener(HTTPCookieProcessor(CookieJar()))

    def request(self, client, path="/api/settings/claude", method="GET", body=None, headers=None):
        request = Request(self.base + path, method=method,
                          data=json.dumps(body).encode() if body is not None else None,
                          headers={"Content-Type": "application/json", **(headers or {})})
        try:
            response = client.open(request, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            result = json.load(response)
            self.responses.append(json.dumps(result))
            return response.status, result

    def register(self, username):
        client = self.client()
        status, result = self.request(client, "/api/auth/register", "POST", {"username": username, "password": PASSWORD})
        self.assertEqual(status, 201)
        return client, result["user"]

    def update_key(self, key=FIRST_KEY):
        return self.request(self.owner, method="POST", body={"apiKey": key})

    def service(self, client, user):
        self.assertEqual(self.request(client, "/api/analyses")[0], 200)
        return self.http.ai_services[user["id"]]

    def assert_provider_key(self, service, key):
        for provider in (service.analysis_provider, service.chat_provider):
            self.assertIsInstance(provider, ClaudeProvider)
            self.assertEqual(provider.api_key, key)

    def assert_secrets_are_private(self):
        for key in (FIRST_KEY, SECOND_KEY, REJECTED_KEY):
            self.assertTrue(all(key not in response for response in self.responses), "A response exposed a key")
            for path in Path(self.directory.name).rglob("*"):
                if path.is_file():
                    self.assertNotIn(key.encode(), path.read_bytes(), "A local file persisted a key: " + path.name)
        self.assertNotIn("ANTHROPIC_API_KEY", os.environ)

    def test_only_first_account_can_update_and_guards_run_before_verification(self):
        bob, _ = self.register("Bob")
        self.assertEqual(self.request(self.owner), (200, {"canManage": True}))
        self.assertEqual(self.request(bob), (200, {"canManage": False}))
        self.assertEqual(self.request(self.anonymous)[0], 401)
        self.assertEqual(self.request(self.anonymous, method="POST", body={"apiKey": FIRST_KEY})[0], 401)
        self.assertEqual(self.request(bob, method="POST", body={"apiKey": FIRST_KEY})[0], 403)
        foreign = {"Origin": "https://unrelated.example"}
        self.assertEqual(self.request(self.owner, headers=foreign)[0], 403)
        self.assertEqual(self.request(self.owner, method="POST", body={"apiKey": FIRST_KEY}, headers=foreign)[0], 403)
        self.assertEqual(self.verified, [])
        self.assertEqual(self.update_key(), (200, {"updated": True}))
        self.assertEqual(self.verified, [FIRST_KEY])
        self.assertEqual(self.request(self.owner), (200, {"canManage": True}))

    def test_key_is_immediate_for_existing_and_new_production_providers(self):
        existing = self.service(self.owner, self.owner_user)
        self.assert_provider_key(existing, "")
        gate, budget = existing.provider_gate, existing.budget
        self.assertEqual(self.update_key(), (200, {"updated": True}))
        self.assertIs(self.service(self.owner, self.owner_user), existing)
        self.assert_provider_key(existing, FIRST_KEY)
        bob, bob_user = self.register("Bob")
        newer = self.service(bob, bob_user)
        self.assert_provider_key(newer, FIRST_KEY)
        self.assertEqual(self.update_key(SECOND_KEY), (200, {"updated": True}))
        self.assert_provider_key(existing, SECOND_KEY)
        self.assert_provider_key(newer, SECOND_KEY)
        charlie, charlie_user = self.register("Charlie")
        self.assert_provider_key(self.service(charlie, charlie_user), SECOND_KEY)
        self.assertIs(existing.provider_gate, gate)
        self.assertIs(existing.budget, budget)
        self.assertIs(newer.budget, budget)
        self.assertIs(newer.provider_gate, gate)
        self.generate_mock.assert_not_called()

    def test_failed_replacement_never_echoes_key_and_keeps_previous_key_active(self):
        self.assertEqual(self.update_key()[0], 200)
        existing = self.service(self.owner, self.owner_user)

        def reject(key):
            self.verified.append(key)
            # An upstream exception can include credentials. Never forward its text.
            raise RuntimeError("Private verifier detail containing " + key)

        self.http.claude_key_verifier = reject
        status, result = self.update_key(REJECTED_KEY)
        self.assertEqual(status, 502)
        self.assertIn("error", result)
        self.assertNotIn("Private verifier detail", result["error"])
        self.assertEqual(self.http.claude_settings.api_key, FIRST_KEY)
        self.assert_provider_key(existing, FIRST_KEY)
        bob, bob_user = self.register("Bob")
        self.assert_provider_key(self.service(bob, bob_user), FIRST_KEY)
        self.assertEqual(self.request(self.owner), (200, {"canManage": True}))

    def test_invalid_fields_and_query_parameters_do_not_invoke_verifier(self):
        invalid = [None, [], {}, {"apiKey": None}, {"apiKey": True}, {"apiKey": ""},
                   {"apiKey": "   "}, {"apiKey": FIRST_KEY + "\n"},
                   {"apiKey": FIRST_KEY, "model": "anything"}]
        for payload in invalid:
            with self.subTest(payload=payload):
                self.assertEqual(self.request(self.owner, method="POST", body=payload)[0], 400)
        self.assertEqual(self.request(self.owner, "/api/settings/claude?key=hidden")[0], 400)
        self.assertEqual(self.request(self.owner, "/api/settings/claude?key=hidden", "POST", {"apiKey": FIRST_KEY})[0], 400)
        self.assertEqual(self.verified, [])
        self.assert_provider_key(self.service(self.owner, self.owner_user), "")

    def test_rejected_credentials_do_not_log_out_owner_or_replace_active_key(self):
        self.assertEqual(self.update_key()[0], 200)
        existing = self.service(self.owner, self.owner_user)

        def reject(_key):
            raise WebKeyError("Anthropic rejected the API key. Check your Anthropic Console account.", 422)

        self.http.claude_key_verifier = reject
        status, result = self.update_key(REJECTED_KEY)
        self.assertEqual(status, 422)
        self.assertIn("error", result)
        self.assertEqual(self.request(self.owner), (200, {"canManage": True}))
        self.assertEqual(self.request(self.owner, "/api/auth/session")[1]["user"], self.owner_user)
        self.assert_provider_key(existing, FIRST_KEY)

    def test_custom_destinations_and_auth_configuration_are_rejected_before_verifier(self):
        self.assertEqual(self.update_key()[0], 200)
        self.verified.clear()
        existing = self.service(self.owner, self.owner_user)
        for variable in ("ANTHROPIC_BASE_URL", "ANTHROPIC_CUSTOM_HEADERS", "ANTHROPIC_AUTH_TOKEN"):
            with self.subTest(variable=variable), patch.dict(os.environ, {variable: "untrusted-config"}):
                status, result = self.update_key(SECOND_KEY)
                self.assertEqual(status, 503)
                self.assertNotIn("untrusted-config", json.dumps(result))
        self.assertEqual(self.verified, [])
        self.assert_provider_key(existing, FIRST_KEY)
        self.assertEqual(self.http.claude_settings.api_key, FIRST_KEY)

    def test_concurrent_replacement_cannot_overlap_or_publish_unverified_key(self):
        self.assertEqual(self.update_key()[0], 200)
        existing = self.service(self.owner, self.owner_user)
        entered, release = threading.Event(), threading.Event()
        results = []

        def verify(key):
            self.verified.append(key)
            entered.set()
            if not release.wait(4):
                raise TimeoutError("Test verifier was not released")

        self.http.claude_key_verifier = verify
        thread = threading.Thread(target=lambda: results.append(self.update_key(SECOND_KEY)))
        thread.start()
        try:
            self.assertTrue(entered.wait(2))
            self.assertEqual(self.update_key(REJECTED_KEY)[0], 409)
            self.assertEqual(self.http.claude_settings.api_key, FIRST_KEY)
            self.assert_provider_key(existing, FIRST_KEY)
        finally:
            release.set()
            thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results, [(200, {"updated": True})])
        self.assertEqual(self.verified, [FIRST_KEY, SECOND_KEY])
        self.assert_provider_key(existing, SECOND_KEY)

    def test_restart_forgets_runtime_key_but_preserves_owner_account(self):
        self.assertEqual(self.update_key()[0], 200)
        self.service(self.owner, self.owner_user)
        self.assert_secrets_are_private()
        self.close_server()
        self.start_server()
        self.owner = self.client()
        status, result = self.request(self.owner, "/api/auth/login", "POST", {"username": "Owner", "password": PASSWORD})
        self.assertEqual(status, 200)
        self.assertEqual(result["user"], self.owner_user)
        self.assertEqual(self.request(self.owner), (200, {"canManage": True}))
        self.assert_provider_key(self.service(self.owner, self.owner_user), "")
        self.assertEqual(self.verified, [FIRST_KEY])


if __name__ == "__main__":
    unittest.main()
