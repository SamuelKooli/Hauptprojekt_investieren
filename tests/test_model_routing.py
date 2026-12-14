"""Exercise task-specific models and their shared spending guard without API calls."""

from contextlib import closing
from copy import deepcopy
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid

from ai_budget import BudgetLedger
from ai_provider import ClaudeProvider, ProviderError
from ai_service import AIService
from portfolio import add_position


HAIKU = "claude-haiku-5-5"
SONNET = "claude-sonnet-5-5"
TEST_KEY = "sentinel-test-key-routing-only"


class RecordingSDK:
    def __init__(self):
        self.requests = []
        self.failure = None
        self.replies = []

    def Anthropic(self, **authentication):
        if authentication["api_key"] != TEST_KEY:
            raise AssertionError("Only the explicit test authentication key is allowed.")
        return SimpleNamespace(messages=SimpleNamespace(create=self.create), close=lambda: None)

    def create(self, **request):
        self.requests.append(deepcopy(request))
        if self.failure is not None:
            raise self.failure
        if self.replies:
            return self.replies.pop(0)
        return SimpleNamespace(
            content=[{"type": "text", "text": "Mixed. This is an isolated routing test.", "citations": [{
                "type": "web_search_result_location", "url": "https://example.com/filing",
                "title": "Test filing", "encrypted_index": "test-index",
            }]}],
            stop_reason="end_turn", model=request["model"],
            usage={"input_tokens": 10, "output_tokens": 20, "server_tool_use": {"web_search_requests": 1}},
        )


class ModelRoutingTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "test.sqlite3"
        self.now = 1796126400
        add_position({"symbol": "AAPL", "quantity": "2", "averagePrice": "100", "currency": "USD"},
                     {"symbol": "AAPL", "name": "Apple", "exchange": "NASDAQ", "instrumentType": "EQUITY"},
                     self.database)
        self.sdk = RecordingSDK()
        sdk_patch = patch("ai_provider.import_module", return_value=self.sdk)
        sdk_patch.start()
        self.addCleanup(sdk_patch.stop)
        # Isolate only model settings; the real API key is never read by these tests.
        model_patch = patch.dict("os.environ", {"ANTHROPIC_ANALYSIS_MODEL": "", "ANTHROPIC_CHAT_MODEL": "",
                                               "ANTHROPIC_MODEL": ""})
        model_patch.start()
        self.addCleanup(model_patch.stop)

    def quote(self, symbol, period):
        return {"symbol": symbol, "name": "Apple", "exchange": "NASDAQ", "currency": "USD", "price": 110,
                "marketTime": self.now, "fetchedAt": self.now, "source": "Test fixture", "stale": False,
                "points": [{"time": self.now - 86400, "close": 100}, {"time": self.now, "close": 110}]}

    def service(self, analysis_model=None, chat_model=None, budget=None):
        analysis = ClaudeProvider(api_key=TEST_KEY, model=analysis_model, purpose="analysis", budget=budget)
        chat = ClaudeProvider(api_key=TEST_KEY, model=chat_model, purpose="chat", budget=budget)
        service = AIService(self.database, self.quote, provider=analysis, clock=lambda: self.now,
                            analysis_provider=analysis, chat_provider=chat, budget=budget)
        self.addCleanup(service.close)
        return service

    def await_analysis(self, service):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            state = service.get_analyses()
            if not state["progress"]["pending"]:
                self.assertEqual(state["analyses"][0]["status"], "ready")
                return state["analyses"][0]
            time.sleep(.01)
        self.fail("The isolated analysis job did not finish")

    def chat(self, service):
        service.send_chat({"scope": "stock", "symbol": "AAPL", "message": "Challenge the investment thesis.",
                           "requestId": str(uuid.uuid4())})
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            state = service.get_chat("stock", "AAPL")
            if not state["pendingRequestId"]:
                self.assertEqual(state["messages"][-1]["status"], "ready")
                return state["messages"][-1]
            time.sleep(.01)
        self.fail("The isolated chat job did not finish")

    def test_default_reports_use_haiku_and_chats_use_sonnet_at_sdk_boundary(self):
        service = self.service()
        service.ensure_analyses()
        assessment = self.await_analysis(service)
        reply = self.chat(service)
        self.assertEqual([request["model"] for request in self.sdk.requests], [HAIKU, SONNET])
        self.assertEqual(assessment["analysis"]["model"], HAIKU)
        self.assertEqual(reply["model"], SONNET)
        configuration = service.configuration()
        self.assertEqual(configuration["analysisModel"], HAIKU)
        self.assertEqual(configuration["chatModel"], SONNET)
        self.assertEqual(configuration["model"], SONNET)
        self.assertNotIn(TEST_KEY, json.dumps(self.sdk.requests))

    def test_changing_chat_model_preserves_the_daily_analysis_cache(self):
        original = self.service()
        original.ensure_analyses()
        first = self.await_analysis(original)["analysis"]
        original.close()
        changed = self.service(chat_model="alternate-chat-model")
        changed.ensure_analyses()
        same = self.await_analysis(changed)
        self.assertEqual(len(self.sdk.requests), 1)
        self.assertEqual(same["analysis"]["cacheKey"], first["cacheKey"])
        self.assertFalse(same["outdated"])
        self.assertEqual(self.chat(changed)["model"], "alternate-chat-model")
        self.assertEqual([request["model"] for request in self.sdk.requests], [HAIKU, "alternate-chat-model"])

    def test_changing_analysis_model_creates_a_new_assessment(self):
        original = self.service()
        original.ensure_analyses()
        first = self.await_analysis(original)["analysis"]
        original.close()
        changed = self.service(analysis_model="alternate-analysis-model")
        previous = changed.get_analyses()["analyses"][0]
        self.assertEqual(previous["status"], "missing")
        self.assertTrue(previous["outdated"])
        changed.ensure_analyses()
        current = self.await_analysis(changed)["analysis"]
        self.assertNotEqual(current["cacheKey"], first["cacheKey"])
        self.assertEqual(current["model"], "alternate-analysis-model")
        self.assertEqual([request["model"] for request in self.sdk.requests], [HAIKU, "alternate-analysis-model"])

    def test_dedicated_model_settings_override_legacy_chat_only_fallback(self):
        with patch.dict("os.environ", {"ANTHROPIC_MODEL": "legacy-model"}):
            # Dedicated blank settings intentionally select each task's default.
            self.assertEqual(ClaudeProvider(api_key=TEST_KEY, purpose="analysis").model, HAIKU)
            self.assertEqual(ClaudeProvider(api_key=TEST_KEY, purpose="chat").model, SONNET)
        with patch.dict("os.environ", {"ANTHROPIC_ANALYSIS_MODEL": "custom-report", "ANTHROPIC_CHAT_MODEL": "custom-chat",
                                       "ANTHROPIC_MODEL": "legacy-model"}):
            self.assertEqual(ClaudeProvider(api_key=TEST_KEY, purpose="analysis").model, "custom-report")
            self.assertEqual(ClaudeProvider(api_key=TEST_KEY, purpose="chat").model, "custom-chat")
            self.assertEqual(ClaudeProvider(api_key=TEST_KEY, model="explicit-model", purpose="analysis").model,
                             "explicit-model")
            self.assertEqual(ClaudeProvider(api_key=TEST_KEY, model="  ", purpose="analysis").model, HAIKU)
        # Remove the dedicated variables rather than giving them blank overrides.
        with patch.dict("os.environ", {"ANTHROPIC_MODEL": "legacy-model"}, clear=True):
            self.assertEqual(ClaudeProvider(api_key=TEST_KEY, purpose="analysis").model, HAIKU)
            self.assertEqual(ClaudeProvider(api_key=TEST_KEY, purpose="chat").model, "legacy-model")
        with patch.dict("os.environ", {"ANTHROPIC_ANALYSIS_MODEL": "  ", "ANTHROPIC_CHAT_MODEL": "  ",
                                       "ANTHROPIC_MODEL": "  "}):
            self.assertEqual(ClaudeProvider(api_key=TEST_KEY, purpose="analysis").model, HAIKU)
            self.assertEqual(ClaudeProvider(api_key=TEST_KEY, purpose="chat").model, SONNET)

    def test_zero_budget_prevents_the_sdk_create_call(self):
        ledger = BudgetLedger(self.database, daily_limit="0", monthly_limit="10", clock=lambda: self.now)
        provider = ClaudeProvider(api_key=TEST_KEY, purpose="chat", budget=ledger)
        with self.assertRaises(ProviderError) as error:
            provider.generate("Explain the evidence.", [{"role": "user", "content": "Hello"}])
        self.assertEqual(error.exception.status, 429)
        self.assertEqual(self.sdk.requests, [])
        with closing(sqlite3.connect(self.database)) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM ai_usage_ledger").fetchone()[0], 0)

    def test_both_model_routes_charge_the_same_persistent_ledger(self):
        ledger = BudgetLedger(self.database, daily_limit="100", monthly_limit="100", clock=lambda: self.now)
        service = self.service(budget=ledger)
        service.ensure_analyses()
        self.await_analysis(service)
        self.chat(service)
        self.assertIs(service.analysis_provider.budget, ledger)
        self.assertIs(service.chat_provider.budget, ledger)
        with closing(sqlite3.connect(self.database)) as connection:
            rows = connection.execute("SELECT model, status, charged_microusd FROM ai_usage_ledger ORDER BY created_at,rowid").fetchall()
        self.assertEqual([row[0] for row in rows], [HAIKU, SONNET])
        self.assertEqual([row[1] for row in rows], ["settled", "settled"])
        self.assertTrue(all(row[2] > 0 for row in rows))
        spent = Decimal(str(ledger.status()["daily"]["spent"]))
        self.assertEqual(spent, Decimal(sum(row[2] for row in rows)) / Decimal("1000000"))
        self.assertEqual(ledger.status()["daily"]["reserved"], 0)

    def test_ambiguous_sdk_failure_retains_allowance_and_blocks_another_call(self):
        ledger = BudgetLedger(self.database, daily_limit="0.10", monthly_limit="0.10", clock=lambda: self.now)
        provider = ClaudeProvider(api_key=TEST_KEY, purpose="analysis", budget=ledger)
        self.sdk.failure = TimeoutError("The test connection ended after submission.")
        request = [{"role": "user", "content": "Explain the evidence."}]
        with self.assertRaises(ProviderError) as first:
            provider.generate("Independent analysis.", request)
        self.assertEqual(first.exception.status, 504)
        self.assertEqual(len(self.sdk.requests), 1)
        with closing(sqlite3.connect(self.database)) as connection:
            state, reserved, charged = connection.execute(
                "SELECT status,reserved_microusd,charged_microusd FROM ai_usage_ledger"
            ).fetchone()
        self.assertEqual(state, "uncertain")
        self.assertGreater(reserved, 0)
        self.assertEqual(charged, reserved)
        self.sdk.failure = None
        # A new ledger instance simulates restarting the server after a lost response.
        restarted = BudgetLedger(self.database, daily_limit="0.10", monthly_limit="0.10", clock=lambda: self.now)
        provider = ClaudeProvider(api_key=TEST_KEY, purpose="analysis", budget=restarted)
        with self.assertRaises(ProviderError) as second:
            provider.generate("Independent analysis.", request)
        self.assertEqual(second.exception.status, 429)
        self.assertEqual(len(self.sdk.requests), 1)

    def test_usage_exceeding_estimate_blocks_a_pause_continuation_before_sdk_call(self):
        ledger = BudgetLedger(self.database, daily_limit="0.10", monthly_limit="0.10", clock=lambda: self.now)
        provider = ClaudeProvider(api_key=TEST_KEY, purpose="analysis", budget=ledger)
        self.sdk.replies = [SimpleNamespace(
            content=[{"type": "server_tool_use", "id": "search-1", "name": "web_search",
                      "input": {"query": "company results"}}],
            stop_reason="pause_turn", model=HAIKU,
            # Search context can exceed the estimate even when output stays small.
            usage={"input_tokens": 300000, "output_tokens": 20, "server_tool_use": {"web_search_requests": 1}},
        )]
        with self.assertRaises(ProviderError) as error:
            provider.generate("Independent analysis.", [{"role": "user", "content": "Research the latest results."}])
        self.assertEqual(error.exception.status, 429)
        self.assertEqual(len(self.sdk.requests), 1)
        with closing(sqlite3.connect(self.database)) as connection:
            rows = connection.execute(
                "SELECT status,reserved_microusd,charged_microusd FROM ai_usage_ledger"
            ).fetchall()
        self.assertEqual(len(rows), 1)
        state, reserved, charged = rows[0]
        self.assertEqual(state, "settled")
        self.assertGreater(charged, reserved)
        self.assertGreaterEqual(charged, 100000)
        self.assertEqual(Decimal(str(ledger.status()["daily"]["spent"])), Decimal(charged) / Decimal("1000000"))
        self.assertEqual(ledger.status()["daily"]["remaining"], 0)

    def test_truncated_or_refused_responses_still_settle_reported_cost(self):
        ledger = BudgetLedger(self.database, daily_limit="100", monthly_limit="100", clock=lambda: self.now)
        provider = ClaudeProvider(api_key=TEST_KEY, purpose="analysis", budget=ledger)
        for index, (stop_reason, status) in enumerate((("max_tokens", 502), ("refusal", 422)), start=1):
            with self.subTest(stop_reason=stop_reason):
                self.sdk.replies = [SimpleNamespace(
                    content=[{"type": "text", "text": "This response cannot be shown as a completed assessment."}],
                    stop_reason=stop_reason, model=HAIKU,
                    usage={"input_tokens": 10, "output_tokens": 20, "server_tool_use": {"web_search_requests": 1}},
                )]
                with self.assertRaises(ProviderError) as error:
                    provider.generate("Independent analysis.", [{"role": "user", "content": "Assess the evidence."}])
                self.assertEqual(error.exception.status, status)
                self.assertEqual(len(self.sdk.requests), index)
                with closing(sqlite3.connect(self.database)) as connection:
                    rows = connection.execute(
                        "SELECT status,reserved_microusd,charged_microusd FROM ai_usage_ledger ORDER BY rowid"
                    ).fetchall()
                self.assertEqual(len(rows), index)
                state, reserved, charged = rows[-1]
                self.assertEqual(state, "settled")
                self.assertGreater(charged, 0)
                self.assertLess(charged, reserved)
                spent = Decimal(str(ledger.status()["daily"]["spent"]))
                self.assertEqual(spent, Decimal(sum(row[2] for row in rows)) / Decimal("1000000"))


if __name__ == "__main__":
    unittest.main()
