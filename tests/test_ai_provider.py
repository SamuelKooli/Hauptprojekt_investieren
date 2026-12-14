"""Exercise the Claude boundary with a fake SDK; these tests make no API calls."""

from copy import deepcopy
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from ai_provider import ClaudeProvider, DEFAULT_MODEL, ProviderError, WebKeyError, verify_web_key
from ai_budget import BudgetLedger


def response(content=None, stop_reason="end_turn", usage=None):
    return SimpleNamespace(
        content=content if content is not None else [{"type": "text", "text": "A considered answer."}],
        stop_reason=stop_reason,
        model=DEFAULT_MODEL,
        usage=usage or {"input_tokens": 10, "output_tokens": 20},
    )


class Dumpable:
    def __init__(self, value):
        self.value = value

    def model_dump(self, **_):
        return deepcopy(self.value)


class FakeClient:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []
        self.messages = SimpleNamespace(create=self.create)
        self.closed = False

    def create(self, **kwargs):
        self.calls.append(deepcopy(kwargs))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def close(self):
        self.closed = True


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.provider = ClaudeProvider(api_key="test-key-never-exposed", model=DEFAULT_MODEL)

    def fake_sdk(self, replies):
        client = FakeClient(replies)
        sdk = SimpleNamespace(Anthropic=Mock(return_value=client))
        patched = patch("ai_provider.import_module", return_value=sdk)
        patched.start()
        self.addCleanup(patched.stop)
        return client, sdk

    def test_web_key_verification_uses_only_direct_model_metadata(self):
        client = Mock()
        sdk = Mock()
        sdk.Anthropic.return_value = client
        with patch.dict("os.environ", {"ANTHROPIC_ANALYSIS_MODEL": "report", "ANTHROPIC_CHAT_MODEL": "chat"}, clear=True), \
                patch("ai_provider.import_module", return_value=sdk):
            verify_web_key("test-secret")
        self.assertEqual(sdk.Anthropic.call_args.kwargs["base_url"], "https://api.anthropic.com")
        self.assertEqual([call.kwargs["model_id"] for call in client.models.retrieve.call_args_list], ["report", "chat"])
        client.messages.create.assert_not_called()
        client.close.assert_called_once()

    def test_web_key_never_reaches_a_custom_connection(self):
        for name in ("ANTHROPIC_BASE_URL", "ANTHROPIC_CUSTOM_HEADERS", "ANTHROPIC_AUTH_TOKEN"):
            with self.subTest(name=name), patch.dict("os.environ", {name: "custom-setting"}, clear=True), \
                    patch("ai_provider.import_module") as load, self.assertRaises(WebKeyError) as failed:
                verify_web_key("test-secret")
            self.assertNotIn("test-secret", str(failed.exception))
            load.assert_not_called()

    def test_web_key_rejection_is_redacted_and_local_session_stays_valid(self):
        rejection = RuntimeError("Authorization: Bearer test-secret")
        rejection.status_code = 401
        sdk = Mock()
        client = sdk.Anthropic.return_value
        client.models.retrieve.side_effect = rejection
        with patch.dict("os.environ", {}, clear=True), patch("ai_provider.import_module", return_value=sdk), \
                self.assertRaises(WebKeyError) as failed:
            verify_web_key("test-secret")
        self.assertEqual(failed.exception.status, 422)
        self.assertIn("401", str(failed.exception))
        self.assertNotIn("test-secret", str(failed.exception))
        client.close.assert_called_once()

    def test_missing_key_does_not_load_sdk_or_attempt_request(self):
        provider = ClaudeProvider(api_key="")
        with patch("ai_provider.import_module") as load:
            self.assertFalse(provider.status()["configured"])
            with self.assertRaises(ProviderError) as failed:
                provider.generate("Instructions", [{"role": "user", "content": "Hello"}])
        self.assertEqual(failed.exception.status, 503)
        load.assert_not_called()

    def test_missing_dependency_is_a_configuration_state(self):
        with patch("ai_provider.import_module", side_effect=ImportError("private import details")):
            status = self.provider.status()
            self.assertFalse(status["configured"])
            self.assertIn("requirements.txt", status["message"])
            self.assertNotIn("private", status["message"])

    def test_present_key_status_does_not_claim_verified_access_or_send_a_request(self):
        client, sdk = self.fake_sdk([])
        status = self.provider.status()
        self.assertTrue(status["configured"])
        self.assertIn("present", status["message"])
        self.assertIn("not been verified", status["message"])
        self.assertNotIn("test-key-never-exposed", str(status))
        sdk.Anthropic.assert_not_called()
        self.assertEqual(client.calls, [])

    def test_default_and_environment_model_selection(self):
        with patch.dict("os.environ", {"ANTHROPIC_API_KEY": "from-environment", "ANTHROPIC_MODEL": "other-model"}):
            provider = ClaudeProvider()
        self.assertEqual(provider.api_key, "from-environment")
        self.assertEqual(provider.model, "other-model")
        self.assertEqual(ClaudeProvider(api_key="", model=" ").model, DEFAULT_MODEL)

    def test_bounded_request_parameters_and_usage(self):
        client, sdk = self.fake_sdk([response()])
        result = self.provider.generate("Instructions", [{"role": "user", "content": "Hello"}])
        sdk.Anthropic.assert_called_once_with(api_key="test-key-never-exposed", timeout=60, max_retries=0)
        request = client.calls[0]
        self.assertEqual(request["model"], DEFAULT_MODEL)
        self.assertEqual(request["output_config"], {"effort": "medium"})
        self.assertEqual(request["tools"][0]["max_uses"], 3)
        self.assertEqual(request["max_tokens"], 4096)
        self.assertLessEqual(request["timeout"], 60)
        self.assertTrue({"temperature", "top_p", "top_k"}.isdisjoint(request))
        self.assertEqual(result["usage"], {"input_tokens": 10, "output_tokens": 20})
        self.assertEqual(result["blocks"], [{"text": "A considered answer.", "citations": []}])
        self.assertTrue(client.closed)

    def test_native_citations_preserved_but_unsafe_display_links_removed(self):
        native = [{"type": "text", "text": "Evidence.", "citations": [
            {"type": "web_search_result_location", "url": "https://example.com/report", "title": "Report", "encrypted_index": "keep-me"},
            {"url": "https://example.com/report", "title": "Duplicate"},
            {"url": "javascript:alert(1)", "title": "Unsafe"},
            {"url": "file:///private.txt", "title": "Private"},
            {"url": "https://example.com/\nreport", "title": "Control character"},
            {"url": "http://user:password@example.com", "title": "Credentials"},
            {"url": "https://[broken", "title": "Malformed"},
        ]}]
        self.fake_sdk([response([Dumpable(native[0])])])
        result = self.provider.generate("Instructions", [{"role": "user", "content": "Assess"}])
        self.assertEqual(result["blocks"][0]["citations"], [{"url": "https://example.com/report", "title": "Report"}])
        self.assertEqual(result["messages"][0]["content"], native)

    def test_pause_continuation_keeps_native_tool_content_and_totals(self):
        paused = [
            {"type": "thinking", "thinking": "Researching", "signature": "signed-content"},
            {"type": "server_tool_use", "id": "tool-1", "name": "web_search", "input": {"query": "company results"}},
            {"type": "web_search_tool_result", "tool_use_id": "tool-1", "content": [
                {"type": "web_search_result", "url": "https://example.com", "encrypted_content": "exact-encrypted-content"}
            ]},
        ]
        final = [{"type": "text", "text": "The answer.", "citations": [{
            "type": "web_search_result_location", "url": "https://example.com", "encrypted_index": "encrypted-index"
        }]}]
        client, _ = self.fake_sdk([
            response(paused, "pause_turn", {"input_tokens": 10, "output_tokens": 20, "server_tool_use": {"web_search_requests": 1}}),
            response(final, usage={"input_tokens": 30, "output_tokens": 40, "server_tool_use": {"web_search_requests": 2}}),
        ])
        messages = [{"role": "user", "content": "Assess"}]
        result = self.provider.generate("Instructions", messages)
        self.assertEqual(messages, [{"role": "user", "content": "Assess"}])
        self.assertEqual(client.calls[1]["messages"], messages + [{"role": "assistant", "content": paused}])
        self.assertEqual(result["messages"], [{"role": "assistant", "content": paused}, {"role": "assistant", "content": final}])
        self.assertEqual(result["usage"], {"input_tokens": 40, "output_tokens": 60, "server_tool_use": {"web_search_requests": 3}})
        self.assertEqual(result["blocks"][0]["text"], "The answer.")

    def test_search_error_in_successful_http_response_is_not_hidden(self):
        self.fake_sdk([response([
            {"type": "web_search_tool_result", "content": {"type": "web_search_tool_result_error", "error_code": "max_uses_exceeded"}},
            {"type": "text", "text": "Evidence is limited."},
        ])])
        result = self.provider.generate("Instructions", [{"role": "user", "content": "Assess"}])
        self.assertIn("three-search limit", result["warnings"][0])

    def test_recommendation_starts_with_final_answer_after_web_search(self):
        native = [
            {"type": "text", "text": "I will look up the latest filing."},
            {"type": "server_tool_use", "id": "tool-1", "name": "web_search"},
            {"type": "web_search_tool_result", "tool_use_id": "tool-1", "content": []},
            {"type": "text", "text": "Buy — Cash flow improved.", "citations": [
                {"url": "https://example.com/filing", "title": "Company filing"}]},
        ]
        self.fake_sdk([response(native)])
        result = self.provider.generate("Instructions", [{"role": "user", "content": "Assess"}])
        self.assertEqual(result["blocks"], [{"text": native[-1]["text"], "citations": native[-1]["citations"]}])
        self.assertEqual(result["messages"][0]["content"], native)

    def test_provider_errors_never_expose_sdk_messages_or_api_key(self):
        for code, expected_status in [(401, 503), (402, 503), (403, 503), (429, 429), (400, 502), (500, 502)]:
            with self.subTest(code=code):
                error = RuntimeError("Private request body with test-key-never-exposed")
                error.status_code = code
                client, _ = self.fake_sdk([error])
                with self.assertRaises(ProviderError) as failed:
                    self.provider.generate("Instructions", [{"role": "user", "content": "Assess"}])
                self.assertEqual(failed.exception.status, expected_status)
                self.assertNotIn("test-key", str(failed.exception))
                self.assertNotIn("Private request", str(failed.exception))
                self.assertTrue(client.closed)

    def test_authentication_permissions_and_billing_have_distinct_public_errors(self):
        authentication = type("AuthenticationError", (Exception,), {})
        permissions = type("PermissionDeniedError", (Exception,), {})
        cases = [(401, RuntimeError(), "rejected the API key (401)"),
                 (403, RuntimeError(), "lacks permission (403)"),
                 (402, RuntimeError(), "billing or credits (402)"),
                 (None, authentication(), "rejected the API key (401)"),
                 (None, permissions(), "lacks permission (403)")]
        for code, error, expected in cases:
            with self.subTest(code=code, exception=type(error).__name__):
                error.args = ("Private response with test-key-never-exposed",)
                if code is not None:
                    error.status_code = code
                self.fake_sdk([error])
                with self.assertRaises(ProviderError) as failed:
                    self.provider.generate("Instructions", [{"role": "user", "content": "Assess"}])
                self.assertEqual(failed.exception.status, 503)
                self.assertIn(expected, str(failed.exception))
                self.assertNotIn("test-key-never-exposed", str(failed.exception))
                self.assertNotIn("Private response", str(failed.exception))
                if code == 402:
                    self.assertNotIn("API key", str(failed.exception))

    def test_definitive_http_rejections_release_the_local_budget_reservation(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "budget.sqlite3"
            ledger = BudgetLedger(database, daily_limit="0.13", monthly_limit="0.13")
            provider = ClaudeProvider(api_key="test-key-never-exposed", model=DEFAULT_MODEL, budget=ledger)
            codes = (400, 401, 402, 403, 404, 413, 422, 429)
            for code in codes:
                with self.subTest(code=code):
                    error = RuntimeError("Private HTTP response with test-key-never-exposed")
                    error.status_code = code
                    client, _ = self.fake_sdk([error])
                    with self.assertRaises(ProviderError) as failed:
                        provider.generate("Instructions", [{"role": "user", "content": "Assess"}])
                    self.assertNotIn("test-key-never-exposed", str(failed.exception))
                    self.assertEqual(len(client.calls), 1)
                    self.assertTrue(client.closed)
                    self.assertEqual(ledger.status()["daily"]["spent"], 0)
                    self.assertEqual(ledger.status()["daily"]["reserved"], 0)
                    self.assertEqual(ledger.status()["daily"]["remaining"], .13)
            with closing(sqlite3.connect(database)) as connection:
                rows = connection.execute("SELECT status,charged_microusd FROM ai_usage_ledger").fetchall()
            self.assertEqual(len(rows), len(codes))
            self.assertTrue(all(state == "settled" and charged == 0 for state, charged in rows))
            # Definitively rejected calls do not prevent a later valid request.
            client, _ = self.fake_sdk([response()])
            provider.generate("Instructions", [{"role": "user", "content": "Assess"}])
            self.assertEqual(len(client.calls), 1)
            self.assertGreater(ledger.status()["daily"]["spent"], 0)

    def test_transport_timeouts_and_unknown_http_errors_keep_uncertain_allowance(self):
        errors = [TimeoutError("test-key-never-exposed"), ConnectionError("test-key-never-exposed"),
                  RuntimeError("test-key-never-exposed")]
        for code in (418, 500):
            error = RuntimeError("test-key-never-exposed")
            error.status_code = code
            errors.append(error)
        with tempfile.TemporaryDirectory() as directory:
            for index, error in enumerate(errors):
                with self.subTest(exception=type(error).__name__, status=getattr(error, "status_code", None)):
                    database = Path(directory) / f"case-{index}.sqlite3"
                    ledger = BudgetLedger(database, daily_limit="0.13", monthly_limit="0.13")
                    provider = ClaudeProvider(api_key="test-key-never-exposed", model=DEFAULT_MODEL, budget=ledger)
                    client, _ = self.fake_sdk([error])
                    with self.assertRaises(ProviderError) as failed:
                        provider.generate("Instructions", [{"role": "user", "content": "Assess"}])
                    self.assertNotIn("test-key-never-exposed", str(failed.exception))
                    self.assertEqual(len(client.calls), 1)
                    with closing(sqlite3.connect(database)) as connection:
                        state, reserved, charged = connection.execute(
                            "SELECT status,reserved_microusd,charged_microusd FROM ai_usage_ledger"
                        ).fetchone()
                    self.assertEqual(state, "uncertain")
                    self.assertGreater(charged, 0)
                    self.assertEqual(reserved, charged)
                    next_client, _ = self.fake_sdk([response()])
                    with self.assertRaises(ProviderError) as blocked:
                        provider.generate("Instructions", [{"role": "user", "content": "Assess"}])
                    self.assertEqual(blocked.exception.status, 429)
                    self.assertEqual(next_client.calls, [])

    def test_client_constructor_error_is_redacted(self):
        sdk = SimpleNamespace(Anthropic=Mock(side_effect=RuntimeError("test-key-never-exposed")))
        with patch("ai_provider.import_module", return_value=sdk), self.assertRaises(ProviderError) as failed:
            self.provider.generate("Instructions", [{"role": "user", "content": "Assess"}])
        self.assertNotIn("test-key", str(failed.exception))

    def test_account_spending_limit_is_clear_without_exposing_provider_body(self):
        for code, body in [
            (400, {"error": {"message": "You have reached your specified API usage limits: private-test-key"}}),
            (429, {"error": {"details": {"error_code": "enforced_spend_limit_reached"}, "message": "private-test-key"}}),
        ]:
            error = RuntimeError("Private SDK body")
            error.status_code = code
            error.body = body
            self.fake_sdk([error])
            with self.assertRaises(ProviderError) as failed:
                self.provider.generate("Instructions", [{"role": "user", "content": "Assess"}])
            self.assertEqual(failed.exception.status, 429)
            self.assertIn("spending limit", str(failed.exception))
            self.assertNotIn("private-test-key", str(failed.exception))

    def test_bad_request_categories_are_specific_without_exposing_private_details(self):
        cases = [
            ("Your credit balance is too low to access the Claude API. Private organization text.", "", "invalid_request_error", "insufficient API credits", 503),
            ("Private organization text", "organization_on_hold", "invalid_request_error", "organization is on hold", 503),
            ("Private organization text", "claude_code_key_creator_not_member", "invalid_request_error", "creator no longer belongs", 503),
            ("anthropic-version: unsupported version. Private organization text.", "", "invalid_request_error", "API version header", 502),
            ("The anthropic-workspace-id header must match the key's workspace. Private organization text.", "", "invalid_request_error", "matching workspace configuration", 502),
            ("A workspace must be specified. Private organization text.", "", "invalid_request_error", "matching workspace configuration", 502),
            ("Private organization text", "", "billing_error", "insufficient API credits", 503),
        ]
        for message, code, error_type, expected, public_status in cases:
            for use_sdk_fields in (False, True):
                with self.subTest(expected=expected, sdk_fields=use_sdk_fields):
                    error = RuntimeError("Private exception with test-key-never-exposed")
                    error.status_code = 400
                    private_message = message + " test-key-never-exposed"
                    if use_sdk_fields:
                        error.api_message, error.error_code, error.type = private_message, code, error_type
                    else:
                        error.body = {"error": {"message": private_message, "type": error_type,
                                                "details": {"error_code": code}}}
                    self.fake_sdk([error])
                    with self.assertRaises(ProviderError) as failed:
                        self.provider.generate("Instructions", [{"role": "user", "content": "Assess"}])
                    self.assertEqual(failed.exception.status, public_status)
                    self.assertIn(expected, str(failed.exception))
                    self.assertNotIn("Private organization text", str(failed.exception))
                    self.assertNotIn("test-key-never-exposed", str(failed.exception))
                    self.assertNotIn("Private exception", str(failed.exception))

    def test_unknown_or_malformed_bad_request_has_no_web_search_assumption(self):
        for fields in [
            {"body": {"error": {"message": "Unrecognized cause test-key-never-exposed",
                                "details": {"error_code": "private-unrecognized-code"}}}},
            {"body": ["test-key-never-exposed"], "api_message": {}, "error_code": [], "type": 123},
            {"body": {"error": "test-key-never-exposed"}},
        ]:
            error = RuntimeError("Private exception with test-key-never-exposed")
            error.status_code = 400
            for key, value in fields.items():
                setattr(error, key, value)
            self.fake_sdk([error])
            with self.assertRaises(ProviderError) as failed:
                self.provider.generate("Instructions", [{"role": "user", "content": "Assess"}])
            self.assertEqual(failed.exception.status, 502)
            self.assertIn("configuration (400)", str(failed.exception))
            self.assertIn("check_claude.py", str(failed.exception))
            self.assertNotIn("web search", str(failed.exception).lower())
            self.assertNotIn("test-key-never-exposed", str(failed.exception))
            self.assertNotIn("private-unrecognized-code", str(failed.exception))

    def test_typed_sdk_spend_limit_field_keeps_its_existing_mapping(self):
        error = RuntimeError("Private exception with test-key-never-exposed")
        error.status_code = 429
        error.error_code = "enforced_spend_limit_reached"
        error.api_message = "Private organization text"
        self.fake_sdk([error])
        with self.assertRaises(ProviderError) as failed:
            self.provider.generate("Instructions", [{"role": "user", "content": "Assess"}])
        self.assertEqual(failed.exception.status, 429)
        self.assertIn("spending limit", str(failed.exception))
        self.assertNotIn("Private organization text", str(failed.exception))

    def test_refusal_truncation_and_empty_answers_are_not_successes(self):
        for reason, content in [("refusal", [{"type": "text", "text": "Cannot answer"}]),
                                ("max_tokens", [{"type": "text", "text": "Half an answer"}]),
                                ("model_context_window_exceeded", []),
                                ("tool_use", []), ("end_turn", []),
                                ("end_turn", [{"type": "thinking", "thinking": "No final answer"}])]:
            with self.subTest(reason=reason, content=content):
                self.fake_sdk([response(content, reason)])
                with self.assertRaises(ProviderError):
                    self.provider.generate("Instructions", [{"role": "user", "content": "Assess"}])

    def test_repeated_pauses_have_a_finite_request_limit(self):
        client, _ = self.fake_sdk([response([], "pause_turn") for _ in range(4)])
        with self.assertRaises(ProviderError) as failed:
            self.provider.generate("Instructions", [{"role": "user", "content": "Assess"}])
        self.assertEqual(len(client.calls), 4)
        self.assertEqual(failed.exception.status, 504)
        self.assertTrue(client.closed)

    def test_elapsed_budget_prevents_another_paid_request(self):
        client, _ = self.fake_sdk([response([], "pause_turn")])
        with patch("ai_provider.time.monotonic", side_effect=[0, 0, 181]), self.assertRaises(ProviderError) as failed:
            self.provider.generate("Instructions", [{"role": "user", "content": "Assess"}])
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(failed.exception.status, 504)


if __name__ == "__main__":
    unittest.main()
