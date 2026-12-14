"""Exercise real persistence and HTTP contracts using temporary databases."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import portfolio
import server
from test_market_data import yahoo_response
from http_auth import sign_in_fixture


def position(symbol="TSLA", **changes):
    return {"symbol": symbol, "quantity": "1.25", "averagePrice": "123.45", "currency": "CHF", **changes}


def company(symbol="TSLA", **changes):
    return {"symbol": symbol, "name": "Verified company", "exchange": "Verified exchange",
            "instrumentType": "EQUITY", **changes}


class PortfolioTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "cache.sqlite3"

    def test_fractional_position_persists_without_currency_conversion(self):
        self.assertEqual(portfolio.list_positions(self.database), [])
        result = portfolio.add_position(position(), company(), self.database)
        self.assertEqual(result["costBasis"], "154.3125")
        self.assertEqual(result["currency"], "CHF")
        self.assertEqual(result["name"], "Verified company")
        self.assertEqual(portfolio.list_positions(self.database), [result])
        with closing(sqlite3.connect(self.database)) as connection:
            self.assertEqual(connection.execute("SELECT typeof(quantity), typeof(average_price) FROM positions").fetchone(),
                             ("text", "text"))

    def test_tiny_and_large_cost_basis_products_keep_every_digit(self):
        for symbol, value, expected in [
            ("SMALL", "0.00000001", "0.0000000000000001"),
            ("LARGE", "999999999999.99999999", "999999999999999999980000.0000000000000001"),
        ]:
            result = portfolio.add_position(position(symbol, quantity=value, averagePrice=value),
                                            company(symbol), self.database)
            self.assertEqual(result["costBasis"], expected)

    def test_invalid_decimal_and_currency_inputs_are_rejected(self):
        invalid_quantities = [True, 1, 1.2, "0", "-1", "NaN", "Infinity", "1e3", "1.123456789", "1000000000001"]
        for quantity in invalid_quantities:
            with self.subTest(quantity=quantity), self.assertRaises(portfolio.PortfolioError):
                portfolio.validate_position(position(quantity=quantity))
        for field, value in [("averagePrice", "-0.1"), ("averagePrice", False), ("currency", "usd"),
                             ("currency", "US1"), ("currency", "ＵＳＤ"), ("symbol", "BTC/USD")]:
            with self.subTest(field=field, value=value), self.assertRaises(portfolio.PortfolioError):
                portfolio.validate_position(position(**{field: value}))
        self.assertEqual(portfolio.validate_position(position(averagePrice="0"))["averagePrice"], "0")

    def test_duplicate_and_non_stock_listing_are_rejected(self):
        portfolio.add_position(position(), company(), self.database)
        with self.assertRaises(portfolio.PortfolioError) as duplicate:
            portfolio.add_position(position(), company(), self.database)
        self.assertEqual(duplicate.exception.status, 409)
        with self.assertRaises(portfolio.PortfolioError):
            portfolio.add_position(position("ETF"), company("ETF", instrumentType="ETF"), self.database)
        self.assertEqual(len(portfolio.list_positions(self.database)), 1)

    def test_concurrent_additions_cannot_exceed_thirty(self):
        for index in range(29):
            symbol = f"STOCK{index}"
            portfolio.add_position(position(symbol), company(symbol), self.database)

        def add(index):
            symbol = f"EXTRA{index}"
            try:
                portfolio.add_position(position(symbol), company(symbol), self.database)
                return 201
            except portfolio.PortfolioError as error:
                return error.status

        with ThreadPoolExecutor(max_workers=6) as pool:
            statuses = list(pool.map(add, range(6)))
        self.assertEqual(statuses.count(201), 1)
        self.assertEqual(statuses.count(409), 5)
        self.assertEqual(len(portfolio.list_positions(self.database)), 30)


class SearchAndChartTests(unittest.TestCase):
    def test_search_filters_non_equities_invalid_symbols_and_duplicates(self):
        quotes = [{"symbol": "TSLA", "longname": "Tesla, Inc.", "exchDisp": "NASDAQ", "quoteType": "EQUITY"}]
        quotes += [{"symbol": "TSLA", "quoteType": "EQUITY"},
                   {"symbol": "BTC-USD", "quoteType": "CRYPTOCURRENCY"},
                   {"symbol": "SPY", "quoteType": "ETF"},
                   {"symbol": "INDEX", "quoteType": "INDEX"},
                   {"symbol": "BAD/URL", "quoteType": "EQUITY"}]
        quotes += [{"symbol": f"STOCK{index}", "quoteType": "EQUITY"} for index in range(12)]
        results = server.normalize_search({"quotes": quotes})
        self.assertEqual(len(results), 8)
        self.assertEqual(results[0], {"symbol": "TSLA", "name": "Tesla, Inc.", "exchange": "NASDAQ"})
        self.assertEqual(len({result["symbol"] for result in results}), 8)

    def test_search_failure_is_not_an_empty_fake_success(self):
        with patch.object(server, "urlopen", side_effect=URLError("Unavailable")):
            with self.assertRaises(server.MarketDataError):
                server.search_stocks("uncached-test-company")

    def test_minor_units_scale_quote_previous_close_and_chart_together(self):
        for currency, expected_currency in [("GBp", "GBP"), ("GBX", "GBP"), ("ZAc", "ZAR")]:
            raw = yahoo_response()
            raw["chart"]["result"][0]["meta"]["currency"] = currency
            result = server.normalize_chart(raw, "AAPL", "1mo", 123)
            self.assertEqual(result["currency"], expected_currency)
            self.assertAlmostEqual(result["price"], 1.1)
            self.assertEqual(result["previousClose"], 1)
            self.assertEqual(result["points"][0]["close"], .95)
            self.assertAlmostEqual(result["changePercent"], 10)

    def test_dynamic_symbol_cache_and_missing_identity_refetch(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "cache.sqlite3"
            raw = yahoo_response()
            raw["chart"]["result"][0]["meta"].update(symbol="NESN.SW", longName="Nestlé S.A.")
            payload = server.normalize_chart(raw, "NESN.SW", "1mo", time.time())
            with patch.object(server, "fetch_market_data", return_value=payload):
                server.get_chart("NESN.SW", "1mo", database)
            verified = {**payload, "instrumentType": "EQUITY"}
            with patch.object(server, "fetch_market_data", return_value=verified) as fetch:
                result = server.get_chart("NESN.SW", "1mo", database, require_identity=True)
            self.assertFalse(result["cached"])
            fetch.assert_called_once()


class QuietHandler(server.AssetTrackerHandler):
    def log_message(self, *_):
        pass


class PortfolioHttpTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.database = Path(self.directory.name) / "temporary.sqlite3"
        self.http = server.AssetTrackerServer(("127.0.0.1", 0), QuietHandler)
        self.http.database = self.database
        self.legacy_database = self.database
        self.cookie, _, self.database = sign_in_fixture(self.http)
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.http.server_port}"
        self.addCleanup(self.stop_server)

    def stop_server(self):
        self.http.shutdown()
        self.http.server_close()
        self.thread.join()
        self.directory.cleanup()

    def request(self, path, body=None, content_type="application/json"):
        request = Request(self.base + path, data=body, headers={"Content-Type": content_type, "Cookie": self.cookie})
        try:
            response = urlopen(request, timeout=3)
        except HTTPError as error:
            response = error
        with response:
            return response.status, json.load(response)

    def test_create_and_reload_uses_temporary_database_and_provider_identity(self):
        self.assertEqual(self.request("/api/positions"), (200, {"positions": []}))
        with patch.object(server, "get_chart", return_value=company()) as chart:
            status, data = self.request("/api/positions", json.dumps(position()).encode())
            self.assertEqual(status, 201)
            chart.assert_called_once_with("TSLA", "1mo", database=self.legacy_database, require_identity=True)
            self.assertEqual(data["position"]["name"], "Verified company")
            duplicate, _ = self.request("/api/positions", json.dumps(position()).encode())
            self.assertEqual(duplicate, 409)
        self.assertEqual(self.request("/api/positions")[1]["positions"], [data["position"]])

    def test_api_validation_rejects_bad_requests_before_provider_calls(self):
        with patch.object(server, "get_chart") as chart:
            for path in ["/api/chart?symbol=../file", "/api/chart?range=bad", "/api/search?q=",
                         "/api/search?q=" + "a" * 81, "/api/search?q=x&q=y"]:
                self.assertEqual(self.request(path)[0], 400)
            self.assertEqual(self.request("/api/positions", b"not json")[0], 400)
            self.assertEqual(self.request("/api/positions", b"{}", "text/plain")[0], 415)
            self.assertEqual(self.request("/api/positions", b"x" * 8193)[0], 413)
            self.assertEqual(self.request("/api/positions", json.dumps(position(quantity=True)).encode())[0], 400)
            chart.assert_not_called()


if __name__ == "__main__":
    unittest.main()
