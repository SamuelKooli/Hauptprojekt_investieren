"""The local diagnostic must not generate answers or reveal its test credential."""

from contextlib import redirect_stdout
import io
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import check_claude


class ClaudeCheckTests(unittest.TestCase):
    def run_check(self, sdk):
        output = io.StringIO()
        with patch.dict("os.environ", {"ANTHROPIC_API_KEY": "private-diagnostic-test-key"}, clear=True), \
                patch("ai_provider.import_module", return_value=sdk), \
                patch("check_claude.import_module", return_value=sdk), redirect_stdout(output):
            code = check_claude.main()
        text = output.getvalue()
        self.assertNotIn("private-diagnostic-test-key", text)
        return code, text

    def sdk(self, error=None):
        retrieve = Mock(side_effect=error) if error else Mock(return_value=SimpleNamespace(id="model"))
        self.client = SimpleNamespace(models=SimpleNamespace(retrieve=retrieve),
                                      messages=SimpleNamespace(create=Mock()), close=Mock())
        return SimpleNamespace(Anthropic=Mock(return_value=self.client))

    def test_missing_key_makes_no_request(self):
        with patch.dict("os.environ", {}, clear=True), patch("check_claude.import_module") as load, \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(check_claude.main(), 1)
        load.assert_not_called()
        self.assertIn("ANTHROPIC_API_KEY", output.getvalue())

    def test_metadata_check_uses_both_models_without_generating_answers(self):
        sdk = self.sdk()
        code, text = self.run_check(sdk)
        self.assertEqual(code, 0)
        self.assertEqual([call.kwargs["model_id"] for call in self.client.models.retrieve.call_args_list],
                         ["claude-haiku-5-5", "claude-sonnet-5-5"])
        self.client.messages.create.assert_not_called()
        self.client.close.assert_called_once()
        self.assertIn("Generation and billing were not tested", text)

    def test_invalid_key_stops_after_first_rejection_without_exposing_sdk_error(self):
        error = RuntimeError("Private SDK details private-diagnostic-test-key")
        error.status_code = 401
        sdk = self.sdk(error)
        code, text = self.run_check(sdk)
        self.assertEqual(code, 1)
        self.assertIn("401", text)
        self.assertNotIn("Private SDK details", text)
        self.assertEqual(self.client.models.retrieve.call_count, 1)
        self.client.messages.create.assert_not_called()

    def test_permission_failure_still_checks_the_other_model(self):
        error = RuntimeError("Private SDK details")
        error.status_code = 403
        sdk = self.sdk([error, SimpleNamespace(id="model")])
        code, text = self.run_check(sdk)
        self.assertEqual(code, 1)
        self.assertIn("403", text)
        self.assertIn("Chat: model metadata is accessible", text)
        self.client.messages.create.assert_not_called()

    def test_bad_request_prints_its_safe_reason_without_suggesting_web_search(self):
        error = RuntimeError("Private SDK body must not be printed")
        error.status_code = 400
        error.body = {"error": {"message": "Your credit balance is too low to access the API."}}
        code, text = self.run_check(self.sdk(error))
        self.assertEqual(code, 1)
        self.assertIn("HTTP 400", text)
        self.assertIn("credit balance is too low", text)
        self.assertNotIn("Private SDK body", text)
        self.assertNotIn("web search", text.lower())
        self.client.messages.create.assert_not_called()

    def test_reason_redacts_credentials_and_terminal_controls(self):
        secret = "private-diagnostic-test-key"
        error = RuntimeError("Never display SDK exceptions")
        error.status_code = 400
        error.body = {"error": {"message": "Invalid value " + secret + "; sk-ant-api03-example-private-value "
                               "Bearer another-secret-value\x1b[31m\nnext line"}}
        code, text = self.run_check(self.sdk(error))
        self.assertEqual(code, 1)
        self.assertNotIn("sk-ant-api03-example-private-value", text)
        self.assertNotIn("another-secret-value", text)
        self.assertNotIn("\x1b", text)
        self.assertIn("[REDACTED]", text)

    def test_sdk_authentication_header_override_is_also_redacted(self):
        override = "different-private-header-credential"
        error = RuntimeError("Never display SDK exceptions")
        error.status_code = 400
        error.body = {"error": {"message": "Invalid credentials " + override}}
        sdk = self.sdk(error)
        self.client.default_headers = {"Authorization": "Bearer " + override}
        _, text = self.run_check(sdk)
        self.assertNotIn(override, text)
        self.assertIn("[REDACTED]", text)

    def test_custom_connection_settings_are_reported_without_their_values(self):
        sdk = self.sdk()
        with patch.dict("os.environ", {"ANTHROPIC_API_KEY": "private-diagnostic-test-key",
                                       "ANTHROPIC_BASE_URL": "https://private-endpoint.example/",
                                       "ANTHROPIC_CUSTOM_HEADERS": "private-header-value"}, clear=True), \
                patch("ai_provider.import_module", return_value=sdk), \
                patch("check_claude.import_module", return_value=sdk), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(check_claude.main(), 0)
        self.assertIn("Custom API endpoint: yes", output.getvalue())
        self.assertIn("Custom API headers: yes", output.getvalue())
        self.assertNotIn("private-endpoint", output.getvalue())
        self.assertNotIn("private-header-value", output.getvalue())


if __name__ == "__main__":
    unittest.main()
