"""Protect manual holding corrections without changing recorded sale history."""

from contextlib import closing
from decimal import Decimal
from http.cookiejar import CookieJar
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener
import uuid

from portfolio import list_positions
import server
from test_accounts_sales_http import PASSWORD, QuietHandler, TestProvider, market


class PositionCorrectionHttpTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.database = Path(self.directory.name) / "legacy.sqlite3"
        # This is the actual schema before holding revisions were introduced.
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.execute("""
                CREATE TABLE positions (
                    symbol TEXT PRIMARY KEY, name TEXT NOT NULL, exchange TEXT NOT NULL,
                    quantity TEXT NOT NULL, average_price TEXT NOT NULL, currency TEXT NOT NULL,
                    created_at INTEGER NOT NULL, investment_goal TEXT NOT NULL DEFAULT '',
                    goal_version INTEGER NOT NULL DEFAULT 0)
            """)
            connection.execute("INSERT INTO positions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                               ("AAPL", "Apple", "NASDAQ", "8", "100", "USD", 1640995200,
                                "Hold for retirement", 3))
        self.http = server.AssetTrackerServer(("127.0.0.1", 0), QuietHandler)
        self.http.database = self.database
        self.http.analysis_provider = TestProvider("fake-analysis-model")
        self.http.chat_provider = TestProvider("fake-chat-model")
        self.http.ai_chart_provider = market
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.http.server_port}"
        self.addCleanup(self.stop)
        self.anonymous = self.client()
        self.alice, self.registration = self.register("Alice")

    def stop(self):
        self.http.shutdown()
        self.http.server_close()
        self.thread.join()
        self.directory.cleanup()

    @staticmethod
    def client():
        return build_opener(HTTPCookieProcessor(CookieJar()))

    def request(self, client, path, method="GET", body=None, headers=None):
        request = Request(self.base + path, method=method,
                          data=json.dumps(body).encode() if body is not None else None,
                          headers={"Content-Type": "application/json", **(headers or {})})
        try:
            response = client.open(request, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            return response.status, json.load(response)

    def register(self, username):
        client = self.client()
        status, result = self.request(client, "/api/auth/register", "POST",
                                      {"username": username, "password": PASSWORD})
        self.assertEqual(status, 201)
        return client, result

    def positions(self, client=None):
        status, result = self.request(client or self.alice, "/api/positions")
        self.assertEqual(status, 200)
        return result["positions"]

    def history(self, client=None):
        status, result = self.request(client or self.alice, "/api/sales")
        self.assertEqual(status, 200)
        return result["sales"]

    def correction(self, holding, **changes):
        return {key: holding[key] for key in ("quantity", "averagePrice", "currency", "revision")} | changes

    def edit(self, holding, **changes):
        return self.request(self.alice, "/api/positions/AAPL", "PUT", self.correction(holding, **changes))

    def sell(self, holding, **changes):
        payload = {"requestId": str(uuid.uuid4()), "symbol": "AAPL", "quantity": "2",
                   "price": "120", "fees": "5", "soldAt": "2026-01-01",
                   "revision": holding["revision"], **changes}
        return payload, self.request(self.alice, "/api/sales", "POST", payload)

    def readd(self, client=None):
        with patch.object(server, "get_chart", side_effect=market):
            return self.request(client or self.alice, "/api/positions", "POST",
                                {"symbol": "AAPL", "quantity": "3", "averagePrice": "80", "currency": "CHF"})

    def test_corrected_values_are_exact_and_preserve_the_investment_goal(self):
        original = self.positions()[0]
        status, result = self.edit(original, quantity="7.12500001", averagePrice="90.12345678", currency="CHF")
        self.assertEqual(status, 200)
        corrected = result["position"]
        self.assertEqual((corrected["quantity"], corrected["averagePrice"], corrected["currency"]),
                         ("7.12500001", "90.12345678", "CHF"))
        self.assertEqual(Decimal(corrected["costBasis"]), Decimal("7.12500001") * Decimal("90.12345678"))
        for key in ("symbol", "name", "exchange", "createdAt", "investmentGoal", "goalVersion"):
            self.assertEqual(corrected[key], original[key], key)
        self.assertNotEqual(corrected["revision"], original["revision"])
        self.assertEqual(self.positions(), [corrected])
        self.assertEqual(self.history(), [])
        # Persistence is checked against the actual private database, not just the response.
        private_database = self.http.account_store.database_for(self.registration["user"]["id"])
        self.assertEqual(list_positions(private_database), [corrected])

    def test_edits_and_removal_preserve_old_profit_without_recording_a_sale(self):
        _, (status, sale) = self.sell(self.positions()[0])
        self.assertEqual(status, 201)
        self.assertEqual(sale["sale"]["realizedProfit"], "35")
        history = self.history()
        status, result = self.edit(sale["position"], quantity="4.5", averagePrice="44.1", currency="EUR")
        self.assertEqual(status, 200)
        self.assertEqual(self.history(), history)
        status, removed = self.request(self.alice, "/api/positions/AAPL", "DELETE",
                                       {"revision": result["position"]["revision"]})
        self.assertEqual((status, removed), (200, {"removed": "AAPL"}))
        self.assertEqual(self.positions(), [])
        self.assertEqual(self.history(), history)
        self.assertEqual((history[0]["currency"], history[0]["averageCost"], history[0]["allocatedCost"]),
                         ("USD", "100", "200"))

    def test_sales_and_corrections_reject_outdated_edit_or_remove_forms(self):
        original = self.positions()[0]
        _, (status, sale) = self.sell(original)
        self.assertEqual(status, 201)
        self.assertNotEqual(sale["position"]["revision"], original["revision"])
        self.assertEqual(self.edit(original, quantity="9")[0], 409)
        self.assertEqual(self.request(self.alice, "/api/positions/AAPL", "DELETE",
                                      {"revision": original["revision"]})[0], 409)
        status, updated = self.edit(sale["position"], quantity="5")
        self.assertEqual(status, 200)
        self.assertEqual(self.edit(sale["position"], averagePrice="500")[0], 409)
        self.assertEqual(self.positions(), [updated["position"]])
        self.assertEqual(len(self.history()), 1)

    def test_removing_and_readding_a_symbol_does_not_revive_an_old_revision(self):
        original = self.positions()[0]
        self.assertEqual(self.request(self.alice, "/api/positions/AAPL", "DELETE",
                                      {"revision": original["revision"]})[0], 200)
        self.assertEqual(self.edit(original)[0], 404)
        status, added = self.readd()
        self.assertEqual(status, 201)
        self.assertNotEqual(added["position"]["revision"], original["revision"])
        self.assertEqual(self.edit(original, quantity="99")[0], 409)
        self.assertEqual(self.request(self.alice, "/api/positions/AAPL", "DELETE",
                                      {"revision": original["revision"]})[0], 409)
        self.assertEqual(self.positions(), [added["position"]])
        self.assertEqual(self.history(), [])

    def test_stale_sale_cannot_use_corrected_currency_and_original_retry_is_safe(self):
        original = self.positions()[0]
        payload, (status, sale) = self.sell(original)
        self.assertEqual(status, 201)
        status, corrected = self.edit(sale["position"], currency="CHF", averagePrice="80")
        self.assertEqual(status, 200)
        # A retry returns the original USD snapshot, even after later corrections.
        self.assertEqual(self.request(self.alice, "/api/sales", "POST", payload), (201, sale))
        _, stale = self.sell(sale["position"])
        self.assertEqual(stale[0], 409)
        self.assertEqual(self.positions(), [corrected["position"]])
        self.assertEqual(self.history(), [sale["sale"]])
        self.assertEqual((sale["sale"]["currency"], sale["sale"]["realizedProfit"]), ("USD", "35"))

    def test_invalid_correction_payloads_do_not_change_holdings_or_history(self):
        original = self.positions()[0]
        payload = self.correction(original)
        invalid_edits = [None, [], {}, {key: value for key, value in payload.items() if key != "revision"},
                         payload | {"quantity": "0"}, payload | {"quantity": True},
                         payload | {"averagePrice": "-1"}, payload | {"quantity": "1.000000001"},
                         payload | {"quantity": "1000000000001"}, payload | {"currency": "usd"},
                         payload | {"revision": "invalid"}, payload | {"symbol": "MSFT"}]
        for invalid in invalid_edits:
            with self.subTest(payload=invalid):
                self.assertEqual(self.request(self.alice, "/api/positions/AAPL", "PUT", invalid)[0], 400)
        for invalid in ({}, {"revision": "invalid"}, {"revision": original["revision"], "quantity": "8"}):
            with self.subTest(delete=invalid):
                self.assertEqual(self.request(self.alice, "/api/positions/AAPL", "DELETE", invalid)[0], 400)
        self.assertEqual(self.positions(), [original])
        self.assertEqual(self.history(), [])

    def test_authentication_origin_and_account_ownership_protect_corrections(self):
        original = self.positions()[0]
        for method, payload in (("PUT", self.correction(original)), ("DELETE", {"revision": original["revision"]})):
            with self.subTest(method=method):
                self.assertEqual(self.request(self.anonymous, "/api/positions/AAPL", method, payload)[0], 401)
                self.assertEqual(self.request(self.alice, "/api/positions/AAPL", method, payload,
                                              {"Origin": "https://unrelated.example"})[0], 403)
        bob, _ = self.register("Bob")
        self.assertEqual(self.request(bob, "/api/positions/AAPL", "PUT", self.correction(original))[0], 404)
        self.assertEqual(self.request(bob, "/api/positions/AAPL", "DELETE", {"revision": original["revision"]})[0], 404)
        status, added = self.readd(bob)
        self.assertEqual(status, 201)
        self.assertEqual(self.request(bob, "/api/positions/AAPL", "PUT", self.correction(original))[0], 409)
        self.assertEqual(self.request(bob, "/api/positions/AAPL", "DELETE", {"revision": original["revision"]})[0], 409)
        self.assertEqual(self.positions(), [original])
        self.assertEqual(self.positions(bob), [added["position"]])
        self.assertEqual(self.history(), [])
        self.assertEqual(self.history(bob), [])

    def test_legacy_migration_adds_stable_opaque_revisions_without_losing_values(self):
        self.assertTrue(self.registration["importedLegacy"])
        migrated = self.positions()[0]
        self.assertIsInstance(migrated["revision"], str)
        self.assertTrue(migrated["revision"])
        self.assertEqual((migrated["quantity"], migrated["averagePrice"], migrated["currency"],
                          migrated["createdAt"], migrated["investmentGoal"], migrated["goalVersion"]),
                         ("8", "100", "USD", 1640995200, "Hold for retirement", 3))
        self.assertEqual(self.positions(), [migrated])
        # Import upgrades only the private copy, retaining the original legacy database.
        with closing(sqlite3.connect(self.database)) as connection:
            self.assertNotIn("revision", {row[1] for row in connection.execute("PRAGMA table_info(positions)")})
        oldest_database = Path(self.directory.name) / "before_goals.sqlite3"
        with closing(sqlite3.connect(oldest_database)) as connection, connection:
            connection.execute("CREATE TABLE positions (symbol TEXT PRIMARY KEY, name TEXT, exchange TEXT, "
                               "quantity TEXT, average_price TEXT, currency TEXT, created_at INTEGER)")
            connection.execute("INSERT INTO positions VALUES ('MSFT', 'Microsoft', 'NASDAQ', '2', '50', 'USD', 123)")
        upgraded = list_positions(oldest_database)[0]
        self.assertTrue(upgraded["revision"])
        self.assertEqual((upgraded["quantity"], upgraded["averagePrice"], upgraded["investmentGoal"], upgraded["goalVersion"]),
                         ("2", "50", "", 0))
        self.assertEqual(list_positions(oldest_database), [upgraded])


if __name__ == "__main__":
    unittest.main()
