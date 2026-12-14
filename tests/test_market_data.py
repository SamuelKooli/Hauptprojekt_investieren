"""Check price normalization and the SQLite cache without network requests."""

import copy
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

import server


def yahoo_response():
    return {"chart": {"result": [{
        "meta": {
            "symbol": "AAPL", "currency": "USD", "regularMarketPrice": 110,
            "regularMarketTime": 1717421400, "previousClose": 100,
            "chartPreviousClose": 50, "gmtoffset": -14400,
            "exchangeTimezoneName": "America/New_York", "exchangeName": "NMS",
        },
        "timestamp": [1717075800, 1717162200, 1717421400],
        "indicators": {"quote": [{"close": [95, 100, 110]}]},
    }]}}


class NormalizationTests(unittest.TestCase):
    def test_missing_and_nonfinite_observations_are_not_fabricated(self):
        raw = yahoo_response()
        chart = raw["chart"]["result"][0]
        chart["timestamp"] = [4, 2, 1, 3, 5, 6, 4]
        chart["indicators"]["quote"][0]["close"] = [104, 102, None, float("nan"), float("inf"), True, 105]
        result = server.normalize_chart(raw, "AAPL", "1d", 123)
        self.assertEqual(result["points"], [{"time": 2, "close": 102}, {"time": 4, "close": 105}])
        json.dumps(result, allow_nan=False)

    def test_daily_change_uses_previous_session_not_range_start(self):
        raw = yahoo_response()
        del raw["chart"]["result"][0]["meta"]["previousClose"]
        result = server.normalize_chart(raw, "AAPL", "1mo", 123)
        self.assertEqual(result["previousClose"], 100)
        self.assertEqual(result["change"], 10)
        self.assertEqual(result["changePercent"], 10)

    def test_missing_previous_close_is_not_replaced_by_range_start(self):
        raw = yahoo_response()
        del raw["chart"]["result"][0]["meta"]["previousClose"]
        result = server.normalize_chart(raw, "AAPL", "1d", 123)
        self.assertIsNone(result["change"])
        self.assertIsNone(result["changePercent"])

    def test_missing_price_or_chart_raises_provider_error(self):
        for field in ("regularMarketPrice", "regularMarketTime", "currency"):
            raw = yahoo_response()
            del raw["chart"]["result"][0]["meta"][field]
            with self.subTest(field=field), self.assertRaises(server.MarketDataError):
                server.normalize_chart(raw, "AAPL", "1mo", 123)
        with self.assertRaises(server.MarketDataError):
            server.normalize_chart({"chart": {"result": None}}, "AAPL", "1mo", 123)


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "cache.sqlite3"
        self.payload = server.normalize_chart(yahoo_response(), "AAPL", "1mo", time.time())

    def test_second_request_reuses_real_cached_response(self):
        with patch.object(server, "fetch_market_data", return_value=self.payload) as fetch:
            first = server.get_chart("AAPL", "1mo", self.database)
            second = server.get_chart("AAPL", "1mo", self.database)
        self.assertFalse(first["cached"])
        self.assertTrue(second["cached"])
        self.assertFalse(second["stale"])
        self.assertEqual(first["points"], second["points"])
        fetch.assert_called_once_with("AAPL", "1mo")

    def test_provider_failure_preserves_old_data_and_marks_it_stale(self):
        old_payload = copy.deepcopy(self.payload)
        old_payload["fetchedAt"] -= 1000
        with patch.object(server, "fetch_market_data", return_value=old_payload):
            server.get_chart("AAPL", "1mo", self.database)
        with patch.object(server, "fetch_market_data", side_effect=server.MarketDataError("Unavailable")):
            result = server.get_chart("AAPL", "1mo", self.database)
        self.assertTrue(result["cached"])
        self.assertTrue(result["stale"])
        self.assertEqual(result["fetchedAt"], old_payload["fetchedAt"])

    def test_provider_failure_without_cache_raises(self):
        with patch.object(server, "fetch_market_data", side_effect=server.MarketDataError("Unavailable")):
            with self.assertRaises(server.MarketDataError):
                server.get_chart("AAPL", "1mo", self.database)

    def test_broken_cached_json_is_refetched(self):
        with patch.object(server, "fetch_market_data", return_value=self.payload):
            server.get_chart("AAPL", "1mo", self.database)
        with closing(sqlite3.connect(self.database)) as connection:
            connection.execute("UPDATE market_cache SET payload = ?", ("not json",))
            connection.commit()
        with patch.object(server, "fetch_market_data", return_value=self.payload) as fetch:
            result = server.get_chart("AAPL", "1mo", self.database)
        self.assertFalse(result["cached"])
        fetch.assert_called_once()

    def assert_invalid_payload_is_refetched(self, payload):
        with patch.object(server, "fetch_market_data", return_value=self.payload):
            server.get_chart("AAPL", "1mo", self.database)
        with closing(sqlite3.connect(self.database)) as connection:
            connection.execute("UPDATE market_cache SET payload = ?", (json.dumps(payload),))
            connection.commit()
        with patch.object(server, "fetch_market_data", return_value=self.payload) as fetch:
            result = server.get_chart("AAPL", "1mo", self.database)
        self.assertFalse(result["cached"])
        self.assertEqual(result["symbol"], "AAPL")
        fetch.assert_called_once_with("AAPL", "1mo")

    def test_malformed_cached_metadata_is_refetched(self):
        for field, value in [("price", None), ("marketTime", True), ("currency", ""),
                             ("timezone", None), ("fetchedAt", self.payload["fetchedAt"] - 1)]:
            payload = {**self.payload, field: value}
            with self.subTest(field=field):
                self.assert_invalid_payload_is_refetched(payload)
        self.assert_invalid_payload_is_refetched({"price": 110})

    def test_mismatched_cached_stock_or_range_is_refetched(self):
        for field, value in [("symbol", "MSFT"), ("range", "1y")]:
            with self.subTest(field=field):
                self.assert_invalid_payload_is_refetched({**self.payload, field: value})

    def test_invalid_cached_chart_points_are_refetched(self):
        invalid_points = [
            [{"time": 1, "close": 100}],
            [{"time": 2, "close": 100}, {"time": 1, "close": 101}],
            [{"time": 1, "close": 100}, {"time": 1, "close": 101}],
            [{"time": 1, "close": 100}, {"time": 2, "close": float("nan")}],
        ]
        for points in invalid_points:
            with self.subTest(points=points):
                self.assert_invalid_payload_is_refetched({**self.payload, "points": points})


if __name__ == "__main__":
    unittest.main()
