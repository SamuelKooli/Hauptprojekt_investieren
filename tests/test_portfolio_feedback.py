"""Verify the Home response with real account tables and no model or network calls."""

from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import uuid

from ai_service import AIService
from portfolio import add_position
from prompts import PROMPT_VERSION
from transactions import record_sale


class PortfolioFeedbackTests(unittest.TestCase):
    day = "2026-03-20"

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "account.sqlite3"
        self.provider = Mock()
        self.provider.status.return_value = {"configured": True, "model": "test", "message": "Ready"}
        self.now = self.timestamp(self.day)
        self.service = AIService(self.database, Mock(), self.provider, clock=lambda: self.now)
        self.addCleanup(self.service.close)

    @staticmethod
    def timestamp(day):
        return datetime.fromisoformat(day + "T13:00:00+00:00").timestamp()

    def add(self, symbol):
        return add_position({"symbol": symbol, "quantity": "2", "averagePrice": "25", "currency": "USD"},
                            {"symbol": symbol, "name": symbol, "exchange": "Test", "instrumentType": "EQUITY"},
                            self.database)

    def save(self, position, day, tip, *, move=0, quote_day=None, stale=False, event=None, goal="", key=None):
        symbol = position["symbol"]
        timestamp = self.timestamp(day)
        if key is None:
            key = self.service._identity(position) if day == self.day else f"{symbol}-{day}"
        payload = {"cacheKey": key, "symbol": symbol, "recommendation": tip, "rationale": "Margins improved.",
                   "day": day, "marketSnapshot": {"changePercent": move, "marketTime": self.timestamp(quote_day or day),
                                                  "source": "Yahoo Finance", "stale": stale}}
        if event:
            payload["development"] = event
        with closing(self.service._connect()) as db, db:
            db.execute("""
                INSERT INTO ai_analyses
                    (cache_key, symbol, day, goal_version, goal, model, prompt_version,
                     status, payload, created_at, updated_at)
                VALUES (?, ?, ?, 0, ?, 'test', ?, 'ready', ?, ?, ?)
            """, (key, symbol, day, goal, PROMPT_VERSION, json.dumps(payload), timestamp, timestamp))

    def home(self):
        result = self.service.get_analyses()["portfolioFeedback"]
        self.provider.generate.assert_not_called()
        return result

    def test_single_consensus_mixed_and_partial(self):
        first = self.add("AAA")
        self.save(first, self.day, "Sell")
        self.assertEqual(self.home()["recommendation"], "Sell")
        self.assertEqual(self.home()["reason"], "Margins improved.")
        second = self.add("BBB")
        partial = self.home()
        self.assertEqual(partial["status"], "partial")
        self.assertIsNone(partial["recommendation"])
        self.save(second, self.day, "Sell")
        self.assertEqual(self.home()["recommendation"], "Sell")
        self.save(self.add("CCC"), self.day, "Hold")
        mixed = self.home()
        self.assertEqual(mixed["headline"], "Mixed outlook")
        self.assertIsNone(mixed["recommendation"])

    def test_news_and_an_earlier_recommendation_change_survive_a_quiet_next_day(self):
        first, second = self.add("AAA"), self.add("BBB")
        event = {"day": "2026-03-19", "text": "The company cut its dividend.",
                 "sourceLabel": "Dividend release", "sourceUrl": "https://example.com/dividend"}
        self.save(first, "2026-03-18", "Buy")
        self.save(first, "2026-03-19", "Sell", event=event)
        self.save(first, self.day, "Sell", event=event, move=-3)
        self.save(second, self.day, "Buy", move=1.5)
        changes = self.home()["changes"]
        self.assertEqual([item["sourceLabel"] for item in changes], ["Yahoo Finance", "Dividend release", "Research"])
        self.assertEqual(changes[1]["day"], "2026-03-19")
        self.assertEqual(changes[1]["sourceUrl"], event["sourceUrl"])
        self.assertIn("from Buy to Sell", changes[2]["text"])

    def test_price_moves_are_ranked_by_size_and_use_the_observation_date(self):
        for symbol, move in [("AAA", 12), ("BBB", -18), ("CCC", 2), ("DDD", 5)]:
            self.save(self.add(symbol), self.day, "Hold", move=move, quote_day="2026-03-18")
        changes = self.home()["changes"]
        self.assertEqual([change["symbol"] for change in changes], ["BBB", "AAA", "DDD"])
        self.assertTrue(all(change["day"] == "2026-03-18" for change in changes))
        self.assertEqual(changes[0]["text"], "Shares were down 18.0% from the previous close.")

    def test_ignores_stale_quotes_old_news_and_incomparable_recommendations(self):
        first = self.add("AAA")
        self.save(first, "2026-03-19", "Buy", goal="Different goal")
        self.save(first, self.day, "Sell", move=9, stale=True)
        self.save(self.add("BBB"), self.day, "Hold", move=9, quote_day="2026-02-20",
                  event={"day": "2026-02-20", "text": "Old release.", "sourceLabel": "IR",
                         "sourceUrl": "https://example.com/old"})
        self.assertEqual(self.home()["changes"], [])

    def test_full_sale_remains_in_feedback_with_no_open_holdings(self):
        self.add("AAA")
        with patch("transactions.time.time", return_value=self.now):
            record_sale({"requestId": str(uuid.uuid4()), "symbol": "AAA", "quantity": "2", "price": "30",
                         "fees": "0", "soldAt": self.day}, self.database)
        feedback = self.home()
        self.assertEqual(feedback["status"], "empty")
        self.assertIsNone(feedback["recommendation"])
        self.assertEqual(feedback["changes"][0]["text"], "Closed the position by selling 2 shares.")

    def test_late_obsolete_goal_report_cannot_replace_todays_changes(self):
        first = self.add("AAA")
        self.save(first, "2026-03-19", "Hold")
        self.save(first, self.day, "Sell")
        self.save(first, self.day, "Buy", move=15, key="previous-goal", goal="Previous goal")
        result = self.home()
        self.assertEqual(result["recommendation"], "Sell")
        self.assertEqual([item["text"] for item in result["changes"]], ["Recommendation changed from Hold to Sell."])
