"""Exercise real AI persistence and scheduling without calling a paid API."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
import uuid

from ai_service import AIError, AIService, read_recommendation, split_development
import portfolio


class FakeProvider:
    def __init__(self):
        self.calls = []
        self.configured = True
        self.block = None
        self.fail = None
        self.text = "Hold — Cash flow still covers the existing dividend."
        self._lock = threading.Lock()
        self.active = 0
        self.max_active = 0

    def status(self):
        return {"configured": self.configured, "model": "test-sonnet",
                "message": "Ready" if self.configured else "Configure an API key to use AI."}

    def generate(self, system, messages):
        with self._lock:
            call = {"system": system, "messages": messages, "index": len(self.calls)}
            self.calls.append(call)
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            if self.block:
                self.block(call)
            if self.fail:
                self.fail(call)
            text = self.text
            citations = [{"url": "https://example.com/report", "title": "Dated company report"}]
            native = [{"type": "text", "text": text, "citations": [
                {"type": "web_search_result_location", "url": citations[0]["url"],
                 "title": citations[0]["title"], "encrypted_index": "preserve-this-native-reference"}]}]
            return {"blocks": [{"text": text, "citations": citations}],
                    "messages": [{"role": "assistant", "content": native}],
                    "model": "test-sonnet", "usage": {"input_tokens": 30, "output_tokens": 20}, "warnings": []}
        finally:
            with self._lock:
                self.active -= 1


class AIServiceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "test.sqlite3"
        self.now = datetime.fromisoformat("2026-11-30T22:30:00+00:00").timestamp()
        self.provider = FakeProvider()
        self.chart_calls = []
        self.service = self.new_service()

    def new_service(self, provider_gate=None):
        service = AIService(self.database, self.chart, self.provider, clock=lambda: self.now, provider_gate=provider_gate)
        self.addCleanup(service.close)
        return service

    def chart(self, symbol, period):
        self.chart_calls.append((symbol, period))
        return {"symbol": symbol, "name": "Company " + symbol, "exchange": "Test exchange", "currency": "USD",
                "price": 123.45, "previousClose": 120, "change": 3.45, "changePercent": 2.875,
                "marketTime": self.now - 30, "fetchedAt": self.now, "source": "Test market data",
                "stale": False, "timezone": "America/New_York", "points": [{"time": 1, "close": 120}, {"time": 2, "close": 123.45}]}

    def add(self, symbol="AAPL"):
        return portfolio.add_position(
            {"symbol": symbol, "quantity": "2.5", "averagePrice": "100", "currency": "CHF"},
            {"symbol": symbol, "name": "Company " + symbol, "exchange": "Test exchange", "instrumentType": "EQUITY"},
            self.database,
        )

    def await_condition(self, condition, message="AI job did not finish"):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if condition():
                return
            time.sleep(.01)
        self.fail(message)

    def await_analyses(self):
        self.await_condition(lambda: self.service.get_analyses()["progress"]["pending"] == 0)
        return self.service.get_analyses()["analyses"]

    def chat_payload(self, scope="stock", symbol="AAPL", **changes):
        payload = {"scope": scope, "message": "What is the strongest argument against my view?", "requestId": str(uuid.uuid4())}
        if scope == "stock":
            payload["symbol"] = symbol
        return {**payload, **changes}

    def await_chat(self, scope="stock", symbol="AAPL"):
        self.await_condition(lambda: not self.service.get_chat(scope, symbol if scope == "stock" else None)["pendingRequestId"])
        return self.service.get_chat(scope, symbol if scope == "stock" else None)

    def test_empty_portfolio_never_starts_paid_work(self):
        self.assertEqual(self.service.ensure_analyses()["analyses"], [])
        self.assertFalse(self.service.get_chat("portfolio")["canSend"])
        with self.assertRaises(AIError) as error:
            self.service.send_chat(self.chat_payload("portfolio"))
        self.assertEqual(error.exception.status, 409)
        self.assertEqual(self.provider.calls, [])

    def test_missing_configuration_keeps_read_endpoints_usable(self):
        self.add()
        self.provider.configured = False
        data = self.service.ensure_analyses()
        self.assertEqual(data["analyses"][0]["status"], "unavailable")
        self.assertFalse(self.service.get_chat("stock", "AAPL")["canSend"])
        with self.assertRaises(AIError) as error:
            self.service.send_chat(self.chat_payload())
        self.assertEqual(error.exception.status, 503)
        self.assertEqual(self.provider.calls, [])

    def test_analysis_survives_reload_and_is_reused_on_same_zurich_day(self):
        self.add()
        self.service.ensure_analyses()
        assessment = self.await_analyses()[0]
        self.assertEqual(assessment["status"], "ready")
        self.assertEqual(assessment["analysis"]["day"], "2026-11-30")
        self.assertEqual(assessment["analysis"]["format"], "brief")
        self.assertEqual(assessment["analysis"]["recommendation"], "Hold")
        self.assertEqual(assessment["analysis"]["rationale"], "Cash flow still covers the existing dividend.")
        self.assertEqual(assessment["analysis"]["marketSnapshot"]["currency"], "USD")
        self.service.close()
        self.service = self.new_service()
        again = self.service.ensure_analyses()["analyses"][0]
        self.assertEqual(again["analysis"], assessment["analysis"])
        self.assertFalse(again["outdated"])
        self.assertEqual(len(self.provider.calls), 1)

    def test_only_one_explicit_action_with_a_reason_qualifies_as_a_recommendation(self):
        for label in ("Buy", "Hold", "Sell"):
            blocks = [{"text": "**" + label.upper() + "** —"}, {"text": "Cash flow rose 2.8%.\n\nWatch costs next quarter."}]
            self.assertEqual(read_recommendation(blocks, required=True), (label, "Cash flow rose 2.8%."))
        reason = "The company can buy back shares and hold enough cash to fund its plans."
        self.assertEqual(read_recommendation([{"text": "Buy — " + reason}]), ("Buy", reason))
        for text in ("Buy", "Sell — ", "Buy or Sell — Earnings changed.", "Buy — Orders grew.\nSell — Costs rose.",
                     "Buy — Orders grew; Sell — Costs rose.", "Hold — Cash flow grew, but Sell — Costs rose.",
                     "Sell-side estimates fell.", "Hold times improved.", "Analysts say Buy — orders grew.",
                     "Mixed — Pricing is improving.", "Hold: —"):
            with self.subTest(text=text):
                self.assertEqual(read_recommendation([{"text": text}]), (None, None))
                with self.assertRaises(AIError):
                    read_recommendation([{"text": text}], required=True)

    def test_unavailable_evidence_and_malformed_output_never_become_ready_or_auto_retry(self):
        self.add()
        for attempt, (text, issue) in enumerate((
                ("Evidence unavailable", "too little reliable evidence"), ("A generic assessment.", "recommendation")), 1):
            self.provider.text = text
            self.service.ensure_analyses(retry=True)
            result = self.await_analyses()[0]
            self.assertEqual(result["status"], "error")
            self.assertIn(issue, result["error"])
            self.assertIsNone(result["analysis"])
            self.service.ensure_analyses()
            self.assertEqual(len(self.provider.calls), attempt)
        self.provider.text = "Sell — Orders declined and margins fell."
        self.service.ensure_analyses(retry=True)
        self.assertEqual(self.await_analyses()[0]["analysis"]["recommendation"], "Sell")

    def test_only_recent_dated_news_with_its_own_source_is_published(self):
        source = {"url": "https://example.com/announcement", "title": "Company release"}
        recommendation = {"text": "Buy — Orders grew.", "citations": [source]}
        body = {"text": "The company signed a new supply contract.", "citations": [source]}
        expected = {"day": "2026-11-24", "text": body["text"], "sourceUrl": source["url"], "sourceLabel": source["title"]}
        header = {"text": "Update 2026-11-24 — ", "citations": []}
        report_day = "2026-11-30"
        self.assertEqual(split_development([recommendation, header, body], report_day), ([recommendation], expected))
        for day in ("2026-12-01", "2026-11-23", "2026-11-31"):
            self.assertEqual(split_development([recommendation, {"text": f"Update {day} — "}, body], report_day),
                             ([recommendation], None))
        for citations in ([], [{"url": "javascript:alert(1)"}], [{"url": "https://user@unsafe.example/"}]):
            self.assertEqual(split_development([recommendation, {**header, "citations": [source]},
                                                {**body, "citations": citations}], report_day), ([recommendation], None))
        self.assertEqual(split_development([recommendation, header, body, header, body], report_day), ([recommendation], None))
        # A citation can fall between parts of the date header or within the event sentence.
        split_header = [recommendation, {"text": "Update", "citations": [source]}, {"text": "2026-11-24"}, {"text": "—"}]
        self.assertEqual(split_development([*split_header, {"text": "The company signed a new"}, {"text": "supply contract.",
                                            "citations": [source]}], report_day), ([recommendation], expected))
        self.assertEqual(split_development([*split_header, {**body, "citations": []}], report_day), ([recommendation], None))
        unrelated = {"text": "\n\nA different forecast needs closer scrutiny.", "citations": [source]}
        self.assertEqual(split_development([recommendation, header, {**body, "citations": []}, unrelated], report_day),
                         ([recommendation], None))
        self.assertEqual(split_development([recommendation, header, body, unrelated], report_day), ([recommendation], None))

    def test_development_is_saved_separately_and_does_not_replace_the_rationale(self):
        self.add()
        self.provider.text = "Buy — The company's order book grew 8.5%.\n\nUpdate 2026-11-30 — The company won a new contract."
        self.service.ensure_analyses()
        result = self.await_analyses()[0]["analysis"]
        self.assertEqual(result["development"], {"day": "2026-11-30", "text": "The company won a new contract.",
                                                  "sourceUrl": "https://example.com/report", "sourceLabel": "Dated company report"})
        self.assertEqual(result["rationale"], "The company's order book grew 8.5%.")
        self.assertNotIn("Update", result["blocks"][0]["text"])
        self.assertEqual(len(result["blocks"][0]["citations"]), 1)

    def test_existing_sentiment_report_is_outdated_until_a_fresh_action_is_generated(self):
        self.add()
        self.service.ensure_analyses()
        saved = self.await_analyses()[0]["analysis"]
        # Older payloads used sentiment prose and were cached under the previous prompt identity.
        old = {key: value for key, value in saved.items() if key not in ("recommendation", "rationale")}
        old.update(cacheKey="old-prompt-key", promptVersion="2026-12-14.1",
                   blocks=[{"text": "Favorable — Orders improved.", "citations": []}])
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.execute("UPDATE ai_analyses SET cache_key=?, prompt_version=?, payload=?",
                               (old["cacheKey"], old["promptVersion"], json.dumps(old)))
        previous = self.service.get_analyses()["analyses"][0]
        self.assertTrue(previous["outdated"])
        self.assertEqual(previous["analysis"], old)
        self.service.ensure_analyses()
        self.assertEqual(self.await_analyses()[0]["analysis"]["recommendation"], "Hold")
        self.assertEqual(len(self.provider.calls), 2)

    def test_chat_marks_explicit_recommendations_and_leaves_factual_answers_unlabelled(self):
        self.add()
        self.provider.text = "Buy — The new contract improves the outlook for Apple."
        self.service.send_chat(self.chat_payload(message="What is your recommendation on Apple?"))
        self.assertEqual(self.await_chat()["messages"][-1]["recommendation"], "Buy")
        self.provider.text = "A buyback is the repurchase of a company's own stock."
        self.service.send_chat(self.chat_payload(message="What is a buyback?"))
        message = self.await_chat()["messages"][-1]
        self.assertIsNone(message["recommendation"])
        self.assertEqual(message["blocks"][0]["text"], self.provider.text)

    def test_midnight_in_zurich_invalidates_cache_before_utc_midnight(self):
        self.add()
        self.service.ensure_analyses()
        self.await_analyses()
        self.now += 3600
        before = self.service.get_analyses()["analyses"][0]
        self.assertEqual(before["status"], "missing")
        self.assertTrue(before["outdated"])
        self.service.ensure_analyses()
        after = self.await_analyses()[0]
        self.assertEqual(after["analysis"]["day"], "2026-12-01")
        self.assertEqual(len(self.provider.calls), 2)

    def test_goal_edit_replaces_only_the_affected_assessment(self):
        self.add("AAPL")
        self.add("MSFT")
        self.service.ensure_analyses()
        self.await_analyses()
        portfolio.update_goal("AAPL", "Hold three years for growth", self.database)
        self.service.ensure_analyses()
        analyses = {item["symbol"]: item for item in self.await_analyses()}
        self.assertEqual(analyses["AAPL"]["analysis"]["goalVersion"], 1)
        self.assertEqual(analyses["AAPL"]["analysis"]["goal"], "Hold three years for growth")
        self.assertEqual(analyses["MSFT"]["analysis"]["goalVersion"], 0)
        self.assertEqual(len(self.provider.calls), 3)

    def test_late_old_goal_response_cannot_replace_the_new_goal(self):
        self.add()
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.provider.block = lambda call: gate.wait(4) if call["index"] == 0 else None
        self.service.ensure_analyses()
        self.await_condition(lambda: len(self.provider.calls) == 1)
        portfolio.update_goal("AAPL", "Hold for five years", self.database)
        self.service.ensure_analyses()
        self.await_condition(lambda: self.service.get_analyses()["analyses"][0]["status"] == "ready")
        gate.set()
        self.await_condition(lambda: self.provider.active == 0)
        result = self.service.get_analyses()["analyses"][0]
        self.assertEqual(result["analysis"]["goalVersion"], 1)
        self.assertFalse(result["outdated"])
        self.service.send_chat(self.chat_payload())
        self.await_chat()
        context = self.provider.calls[-1]["system"]
        self.assertIn('"goalVersion": 1', context)
        self.assertNotIn('"outdated": true', context)

    def test_goal_edit_during_quote_loading_skips_the_superseded_paid_call(self):
        self.add()
        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def chart_with_one_delay(symbol, period):
            if not entered.is_set():
                entered.set()
                release.wait(4)
            return self.chart(symbol, period)

        self.service.get_chart = chart_with_one_delay
        self.service.ensure_analyses()
        self.assertTrue(entered.wait(2))
        portfolio.update_goal("AAPL", "Hold for ten years", self.database)
        self.service.ensure_analyses()
        self.await_condition(lambda: self.service.get_analyses()["analyses"][0]["status"] == "ready")
        release.set()
        self.await_condition(lambda: self.service._queue.unfinished_tasks == 0)
        self.assertEqual(len(self.provider.calls), 1)
        self.assertIn("Hold for ten years", self.provider.calls[0]["messages"][0]["content"])

    def test_parallel_reloads_generate_each_stock_once(self):
        for symbol in ("AAPL", "MSFT", "NVDA", "GOOG"):
            self.add(symbol)
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda _: self.service.ensure_analyses(), range(16)))
        self.assertTrue(all(item["status"] == "ready" for item in self.await_analyses()))
        self.assertEqual(len(self.provider.calls), 4)
        self.assertLessEqual(self.provider.max_active, 2)

    def test_chat_starts_before_waiting_daily_assessments(self):
        for symbol in ("AAPL", "MSFT", "NVDA", "GOOG", "AMZN", "TSLA"):
            self.add(symbol)
        release_initial = threading.Event()
        release_remaining = threading.Event()
        release_chat_context = threading.Event()
        chat_context_started = threading.Event()
        for event in (release_initial, release_remaining, release_chat_context):
            self.addCleanup(event.set)

        def block_provider(call):
            if call["index"] < 2:
                release_initial.wait(4)
            elif call["system"] == self.provider.calls[0]["system"]:
                release_remaining.wait(4)

        def chart_with_chat_gate(symbol, period):
            if threading.current_thread().name.startswith("asset-context"):
                chat_context_started.set()
                release_chat_context.wait(4)
            return self.chart(symbol, period)

        self.provider.block = block_provider
        self.service.get_chart = chart_with_chat_gate
        self.service.ensure_analyses()
        self.await_condition(lambda: len(self.provider.calls) == 2)
        self.service.send_chat(self.chat_payload("portfolio"))
        self.assertEqual(self.service.get_chat("portfolio")["messages"][-1]["status"], "queued")
        release_initial.set()
        self.assertTrue(chat_context_started.wait(2), "Chat was left behind the daily assessment queue")
        self.assertEqual(self.service.get_chat("portfolio")["messages"][-1]["status"], "running")
        self.assertTrue(any(item["status"] == "queued" for item in self.service.get_analyses()["analyses"]))
        release_chat_context.set()
        release_remaining.set()
        self.await_chat("portfolio")
        self.await_analyses()
        self.assertLessEqual(self.provider.max_active, 2)

    def test_one_failed_stock_does_not_block_others_or_retry_on_reload(self):
        self.add("AAPL")
        self.add("MSFT")
        self.provider.fail = lambda call: (_ for _ in ()).throw(RuntimeError("private token must not escape")) if '"symbol": "MSFT"' in call["messages"][-1]["content"] else None
        self.service.ensure_analyses()
        analyses = {item["symbol"]: item for item in self.await_analyses()}
        self.assertEqual(analyses["AAPL"]["status"], "ready")
        self.assertEqual(analyses["MSFT"]["status"], "error")
        self.assertNotIn("private token", analyses["MSFT"]["error"])
        self.service.ensure_analyses()
        self.assertEqual(len(self.provider.calls), 2)
        self.provider.fail = None
        self.service.ensure_analyses(["MSFT"], retry=True)
        self.assertTrue(all(item["status"] == "ready" for item in self.await_analyses()))
        self.assertEqual(len(self.provider.calls), 3)

    def test_failed_refresh_keeps_the_old_result_explicitly_outdated(self):
        self.add()
        self.service.ensure_analyses()
        original = self.await_analyses()[0]["analysis"]
        self.now += 86400
        self.provider.fail = lambda _: (_ for _ in ()).throw(RuntimeError("offline"))
        self.service.ensure_analyses()
        result = self.await_analyses()[0]
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["analysis"], original)
        self.assertTrue(result["outdated"])

    def test_only_saved_symbols_may_be_automatically_analyzed(self):
        self.add()
        with self.assertRaises(AIError) as error:
            self.service.ensure_analyses(["NVDA"])
        self.assertEqual(error.exception.status, 404)
        self.assertEqual(self.provider.calls, [])

    def test_market_failure_is_explicit_in_context_and_saved_warnings(self):
        self.add()
        self.service.get_chart = lambda *_: (_ for _ in ()).throw(RuntimeError("offline"))
        self.service.ensure_analyses()
        result = self.await_analyses()[0]["analysis"]
        self.assertTrue(result["marketSnapshot"]["unavailable"])
        self.assertTrue(result["warnings"])
        self.assertIn('"unavailable": true', self.provider.calls[0]["messages"][0]["content"])

    def test_stock_and_portfolio_conversations_remain_separate_and_persist(self):
        self.add("AAPL")
        self.add("MSFT")
        self.service.send_chat(self.chat_payload(message="Apple question"))
        apple = self.await_chat()
        self.service.send_chat(self.chat_payload("stock", "MSFT", message="Microsoft question"))
        microsoft = self.await_chat("stock", "MSFT")
        self.service.send_chat(self.chat_payload("portfolio", message="Compare my positions"))
        whole = self.await_chat("portfolio")
        self.assertEqual([apple["messages"][0]["text"], microsoft["messages"][0]["text"], whole["messages"][0]["text"]],
                         ["Apple question", "Microsoft question", "Compare my positions"])
        self.assertNotIn('"symbol": "MSFT"', self.provider.calls[0]["system"])
        self.assertIn('"symbol": "MSFT"', self.provider.calls[2]["system"])
        self.assertIn('"symbol": "AAPL"', self.provider.calls[2]["system"])
        self.service.close()
        self.service = self.new_service()
        self.assertEqual(self.service.get_chat("stock", "AAPL")["messages"], apple["messages"])

    def test_duplicate_send_and_pending_thread_do_not_buy_extra_responses(self):
        self.add()
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.provider.block = lambda _: gate.wait(4)
        payload = self.chat_payload()
        self.service.send_chat(payload)
        self.service.send_chat(payload)
        with self.assertRaises(AIError) as error:
            self.service.send_chat(self.chat_payload(message="A second question"))
        self.assertEqual(error.exception.status, 409)
        gate.set()
        self.await_chat()
        self.service.send_chat(payload)
        self.assertEqual(len(self.provider.calls), 1)
        with self.assertRaises(AIError) as reused:
            self.service.send_chat({**payload, "message": "Changed content"})
        self.assertEqual(reused.exception.status, 409)

    def test_failed_chat_retry_reuses_one_message_in_the_transcript(self):
        self.add()
        self.provider.fail = lambda _: (_ for _ in ()).throw(RuntimeError("offline"))
        payload = self.chat_payload()
        self.service.send_chat(payload)
        failed = self.await_chat()
        self.assertEqual(failed["messages"][-1]["status"], "error")
        self.provider.fail = None
        self.service.send_chat({**payload, "retry": True})
        result = self.await_chat()
        self.assertEqual(len(result["messages"]), 2)
        self.assertEqual(result["messages"][-1]["status"], "ready")

    def test_follow_up_preserves_native_citations_and_refreshes_goal_context(self):
        self.add()
        self.service.send_chat(self.chat_payload(message="Explain the evidence"))
        self.await_chat()
        portfolio.update_goal("AAPL", "Hold until the next results", self.database)
        self.service.send_chat(self.chat_payload(message="How does that change your view?"))
        self.await_chat()
        second = self.provider.calls[1]
        self.assertEqual(len(second["messages"]), 3)
        self.assertEqual(second["messages"][1]["content"][0]["citations"][0]["encrypted_index"],
                         "preserve-this-native-reference")
        self.assertIn("Hold until the next results", second["system"])
        self.assertIn('"goalVersion": 1', second["system"])

    def test_chat_cannot_silently_change_a_saved_goal(self):
        self.add()
        self.service.send_chat(self.chat_payload(message="Change my saved goal to selling tomorrow"))
        self.await_chat()
        position = portfolio.list_positions(self.database)[0]
        self.assertEqual(position["investmentGoal"], "")
        self.assertEqual(position["goalVersion"], 0)

    def test_bad_chat_inputs_cannot_start_paid_work(self):
        self.add()
        for changes in ({"scope": "unknown"}, {"message": "   "}, {"message": "x" * 4001},
                        {"requestId": "not-a-uuid"}, {"retry": "yes"}):
            with self.subTest(changes=changes), self.assertRaises((AIError, portfolio.PortfolioError)):
                self.service.send_chat(self.chat_payload(**changes))
        with self.assertRaises(AIError) as missing:
            self.service.send_chat(self.chat_payload(symbol="MSFT"))
        self.assertEqual(missing.exception.status, 404)
        self.assertEqual(self.service.get_chat("stock", "AAPL")["messages"], [])
        self.assertEqual(self.provider.calls, [])

    def test_context_is_bounded_but_the_whole_transcript_remains_saved(self):
        self.add()
        for index in range(22):
            self.service.send_chat(self.chat_payload(message=f"Question {index}"))
            self.await_chat()
        last = self.provider.calls[-1]
        self.assertEqual(len(last["messages"]), 41)
        self.assertEqual(last["messages"][0]["content"], "Question 1")
        self.assertEqual(len(self.service.get_chat("stock", "AAPL")["messages"]), 44)

    def test_interrupted_jobs_are_reported_after_restart(self):
        self.add()
        self.service.ensure_analyses()
        self.await_analyses()
        self.service.close()
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.execute("UPDATE ai_analyses SET status = 'running', payload = NULL")
        self.service = self.new_service()
        item = self.service.get_analyses()["analyses"][0]
        self.assertEqual(item["status"], "error")
        self.assertIn("restarted", item["error"])
        self.service.ensure_analyses()
        self.assertEqual(len(self.provider.calls), 1)

    def test_shutdown_during_market_collection_does_not_start_a_paid_call(self):
        self.add()
        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def blocked_chart(symbol, period):
            entered.set()
            release.wait(4)
            return self.chart(symbol, period)

        self.service.get_chart = blocked_chart
        self.service.ensure_analyses()
        self.assertTrue(entered.wait(2))
        self.service.close()
        release.set()
        self.await_condition(lambda: all(not worker.is_alive() for worker in self.service._workers))
        self.assertEqual(self.provider.calls, [])

    def test_shutdown_during_chat_context_does_not_start_a_paid_call(self):
        self.add()
        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def blocked_chart(symbol, period):
            entered.set()
            release.wait(4)
            return self.chart(symbol, period)

        self.service.get_chart = blocked_chart
        self.service.send_chat(self.chat_payload())
        self.assertTrue(entered.wait(2))
        self.service.close()
        release.set()
        self.await_condition(lambda: all(not worker.is_alive() for worker in self.service._workers))
        self.assertEqual(self.provider.calls, [])

    def blocked_provider_gate(self):
        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        class Gate:
            def __enter__(self):
                entered.set()
                if not release.wait(5):
                    raise TimeoutError("The isolated test gate was not released")

            def __exit__(self, *_):
                return False

        self.service.close()
        self.service = self.new_service(provider_gate=Gate())
        return entered, release

    def test_shutdown_while_assessment_waits_for_shared_slot_does_not_start_paid_call(self):
        self.add()
        entered, release = self.blocked_provider_gate()
        self.service.ensure_analyses()
        self.assertTrue(entered.wait(2))
        self.service.close()
        release.set()
        self.await_condition(lambda: all(not worker.is_alive() for worker in self.service._workers))
        self.assertEqual(self.provider.calls, [])

    def test_shutdown_while_chat_waits_for_shared_slot_does_not_start_paid_call(self):
        self.add()
        entered, release = self.blocked_provider_gate()
        self.service.send_chat(self.chat_payload())
        self.assertTrue(entered.wait(2))
        self.service.close()
        release.set()
        self.await_condition(lambda: all(not worker.is_alive() for worker in self.service._workers))
        self.assertEqual(self.provider.calls, [])

    def test_goal_edit_while_waiting_for_shared_slot_skips_obsolete_assessment(self):
        self.add()
        entered, release = self.blocked_provider_gate()
        self.service.ensure_analyses()
        self.assertTrue(entered.wait(2))
        portfolio.update_goal("AAPL", "Hold for ten years", self.database)
        release.set()
        self.await_condition(lambda: self.service._queue.unfinished_tasks == 0)
        self.assertEqual(self.provider.calls, [])
        self.service.ensure_analyses()
        result = self.await_analyses()[0]
        self.assertEqual(len(self.provider.calls), 1)
        self.assertEqual(result["analysis"]["goal"], "Hold for ten years")


if __name__ == "__main__":
    unittest.main()
