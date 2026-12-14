"""Exercise durable local budget decisions without sending any API requests."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfoNotFoundError

from ai_budget import BudgetError, BudgetLedger


HAIKU = "claude-haiku-5-5"
SONNET = "claude-sonnet-5-5"


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "budget.sqlite3"
        self.now = datetime(2026, 12, 1, 12, tzinfo=timezone.utc).timestamp()

    def ledger(self, daily=1, monthly=10):
        return BudgetLedger(self.database, daily_limit=daily, monthly_limit=monthly, clock=lambda: self.now)

    @staticmethod
    def reserve(ledger, model=HAIKU):
        return ledger.reserve(model, "Assess the evidence.", [{"role": "user", "content": "AAPL"}])

    def test_default_limits_and_backend_environment_settings(self):
        with patch.dict("os.environ", {}, clear=True):
            state = BudgetLedger(self.database, clock=lambda: self.now).status()
        self.assertEqual(state["daily"]["limit"], 1)
        self.assertEqual(state["monthly"]["limit"], 10)
        self.assertTrue(state["estimated"])
        with patch.dict("os.environ", {"AI_DAILY_BUDGET_USD": "", "AI_MONTHLY_BUDGET_USD": "5"}):
            state = BudgetLedger(self.database, clock=lambda: self.now).status()
        self.assertIsNone(state["daily"]["limit"])
        self.assertEqual(state["monthly"]["limit"], 5)

    def test_parallel_reservations_cannot_overbook_daily_allowance(self):
        ledger = self.ledger(daily="0.12")
        gate = threading.Barrier(8)

        def reserve(_):
            gate.wait()
            try:
                return self.reserve(ledger)
            except BudgetError:
                return None

        with ThreadPoolExecutor(max_workers=8) as executor:
            tickets = list(executor.map(reserve, range(8)))
        self.assertEqual(sum(ticket is not None for ticket in tickets), 2)
        state = ledger.status()
        self.assertLessEqual(state["daily"]["reserved"], .12)
        self.assertGreaterEqual(state["daily"]["remaining"], 0)
        with closing(sqlite3.connect(self.database)) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM ai_usage_ledger").fetchone()[0], 2)

    def test_model_allowances_share_the_same_budget(self):
        ledger = self.ledger(daily="0.15")
        self.reserve(ledger, HAIKU)
        with self.assertRaises(BudgetError):
            self.reserve(ledger, SONNET)
        self.assertGreater(ledger.status()["daily"]["reserved"], 0)

    def test_pending_reservation_survives_new_ledger_and_restart(self):
        first = self.ledger(daily="0.08")
        self.reserve(first)
        state = first.status()
        restored = self.ledger(daily="0.08")
        self.assertEqual(restored.status(), state)
        with self.assertRaises(BudgetError):
            self.reserve(restored)

    def test_monthly_limit_applies_when_daily_limit_is_disabled(self):
        ledger = self.ledger(daily=None, monthly="0.08")
        self.reserve(ledger)
        self.now += 86400
        self.assertEqual(ledger.status()["daily"]["reserved"], 0)
        with self.assertRaises(BudgetError) as failed:
            self.reserve(ledger)
        self.assertIn("monthly", str(failed.exception))
        self.assertIsNone(ledger.status()["daily"]["remaining"])

    def test_daily_limit_applies_when_monthly_limit_is_disabled(self):
        ledger = self.ledger(daily="0.08", monthly="")
        self.reserve(ledger)
        with self.assertRaises(BudgetError) as failed:
            self.reserve(ledger)
        self.assertIn("daily", str(failed.exception))
        self.assertIsNone(ledger.status()["monthly"]["limit"])

    def test_zero_limit_blocks_before_any_request_is_recorded(self):
        ledger = self.ledger(daily=0)
        with self.assertRaises(BudgetError):
            self.reserve(ledger)
        self.assertEqual(ledger.status()["daily"]["reserved"], 0)

    def test_invalid_budget_configuration_fails_closed_without_echoing_values(self):
        for value in ("NaN", "Infinity", "-1", True, "1e999999999", "private-key-sentinel"):
            with self.subTest(value=value):
                ledger = self.ledger(daily=value)
                self.assertTrue(ledger.status()["error"])
                with self.assertRaises(BudgetError) as failed:
                    self.reserve(ledger)
                self.assertEqual(failed.exception.status, 503)
                self.assertNotIn("private-key-sentinel", str(failed.exception))
        with self.assertRaises(BudgetError):
            self.reserve(self.ledger(daily=None, monthly=None))

    def test_missing_timezone_data_is_a_safe_configuration_error(self):
        with patch("ai_budget.ZoneInfo", side_effect=ZoneInfoNotFoundError("Europe/Zurich")):
            ledger = self.ledger()
        self.assertIn("time-zone", ledger.status()["error"])
        self.assertIsNone(ledger.status()["daily"]["remaining"])
        with self.assertRaises(BudgetError) as failed:
            self.reserve(ledger)
        self.assertEqual(failed.exception.status, 503)

    def test_zurich_day_and_month_roll_over_before_utc(self):
        self.now = datetime(2026, 12, 31, 22, 30, tzinfo=timezone.utc).timestamp()
        ledger = self.ledger(daily="0.08", monthly="0.08")
        self.reserve(ledger)
        self.now += 3600
        state = ledger.status()
        self.assertEqual(state["daily"]["reserved"], 0)
        self.assertEqual(state["monthly"]["reserved"], 0)
        self.reserve(ledger)

    def test_reported_tokens_and_searches_replace_estimate(self):
        ledger = self.ledger()
        ticket = self.reserve(ledger)
        result = ledger.settle(ticket, {"input_tokens": 1000, "output_tokens": 100,
                                        "server_tool_use": {"web_search_requests": 2}})
        self.assertEqual(result["status"], "settled")
        self.assertEqual(result["charged"], .02075)
        state = ledger.status()["daily"]
        self.assertEqual(state["reserved"], 0)
        self.assertEqual(state["spent"], .02075)
        self.assertEqual(state["remaining"], .97925)

    def test_cache_token_accounting_is_conservative(self):
        ledger = self.ledger()
        ticket = self.reserve(ledger)
        charged = ledger.settle(ticket, {"input_tokens": 1000, "output_tokens": 100,
                                         "cache_creation_input_tokens": 300, "cache_read_input_tokens": 400})
        self.assertEqual(charged["charged"], .00125)

    def test_sonnet_is_charged_at_its_own_model_rate(self):
        ledger = self.ledger()
        ticket = self.reserve(ledger, SONNET)
        charged = ledger.settle(ticket, {"input_tokens": 1000, "output_tokens": 100,
                                         "server_tool_use": {"web_search_requests": 2}})
        self.assertEqual(charged["charged"], .023)

    def test_settlement_and_failure_are_idempotent(self):
        ledger = self.ledger()
        ticket = self.reserve(ledger)
        first = ledger.settle(ticket, {"input_tokens": 1000, "output_tokens": 100})
        self.assertEqual(ledger.settle(ticket, {"input_tokens": 9000, "output_tokens": 900}), first)
        self.assertEqual(ledger.fail(ticket), first)
        self.assertEqual(ledger.status()["daily"]["spent"], first["charged"])

    def test_timeout_keeps_reservation_instead_of_refunding_uncertain_bill(self):
        ledger = self.ledger(daily="0.08")
        ticket = self.reserve(ledger)
        reserved = ledger.status()["daily"]["reserved"]
        result = ledger.fail(ticket)
        self.assertEqual(result["status"], "uncertain")
        self.assertEqual(result["charged"], reserved)
        self.assertEqual(ledger.status()["daily"]["spent"], reserved)
        self.assertEqual(ledger.status()["daily"]["reserved"], 0)
        self.assertEqual(ledger.fail(ticket), result)
        with self.assertRaises(BudgetError):
            self.reserve(self.ledger(daily="0.08"))

    def test_missing_or_invalid_usage_keeps_conservative_reservation(self):
        for usage in (None, {}, {"input_tokens": -1, "output_tokens": 10},
                      {"input_tokens": 10, "output_tokens": True},
                      {"input_tokens": 10, "output_tokens": 10, "speed": "fast"}):
            with self.subTest(usage=usage):
                ledger = self.ledger(daily=None, monthly=100)
                ticket = self.reserve(ledger)
                result = ledger.settle(ticket, usage)
                self.assertEqual(result["status"], "uncertain")
                self.assertEqual(result["charged"], result["reserved"])

    def test_larger_reported_cost_stops_subsequent_requests(self):
        ledger = self.ledger(daily="0.06")
        ticket = self.reserve(ledger)
        ledger.settle(ticket, {"input_tokens": 1000, "output_tokens": 40000})
        self.assertGreater(ledger.status()["daily"]["spent"], .06)
        self.assertEqual(ledger.status()["daily"]["remaining"], 0)
        with self.assertRaises(BudgetError):
            self.reserve(ledger)

    def test_unknown_model_is_blocked_without_leaking_its_value(self):
        ledger = self.ledger()
        with self.assertRaises(BudgetError) as failed:
            self.reserve(ledger, "private-key-sentinel")
        self.assertEqual(failed.exception.status, 503)
        self.assertNotIn("private-key-sentinel", str(failed.exception))
        self.assertEqual(ledger.status()["daily"]["reserved"], 0)

    def test_ledger_persists_cost_metadata_without_request_contents(self):
        ledger = self.ledger()
        ledger.reserve(HAIKU, "private-system-sentinel", [{"role": "user", "content": "private-user-sentinel"}])
        with closing(sqlite3.connect(self.database)) as connection:
            rows = connection.execute("SELECT * FROM ai_usage_ledger").fetchall()
            schema = connection.execute("SELECT sql FROM sqlite_master WHERE name='ai_usage_ledger'").fetchone()[0]
        saved = json.dumps(rows)
        self.assertNotIn("private-system-sentinel", saved)
        self.assertNotIn("private-user-sentinel", saved)
        self.assertNotIn("api_key", schema)


if __name__ == "__main__":
    unittest.main()
