"""Exercise real account cookies, isolated portfolios and sale history over local HTTP."""

from http.cookiejar import CookieJar
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener
import uuid

from portfolio import add_position, list_positions, update_goal
import server


PASSWORD = "test-password-123"


def market(symbol, period, **_):
    now = int(time.time())
    return {"symbol": symbol, "name": "Company " + symbol, "exchange": "NASDAQ", "instrumentType": "EQUITY",
            "range": period, "currency": "USD", "price": 120, "previousClose": 118,
            "marketTime": now, "fetchedAt": now, "timezone": "America/New_York", "stale": False,
            "source": "Explicit test fixture", "points": [{"time": now - 86400, "close": 118}, {"time": now, "close": 120}]}


class TestProvider:
    def __init__(self, model):
        self.model = model
        self.calls = []

    def status(self):
        return {"configured": True, "model": self.model, "message": "Explicit test provider"}

    def generate(self, system, messages):
        self.calls.append((system, messages))
        text = "Hold — " + messages[-1]["content"]
        native = [{"type": "text", "text": text, "citations": [{
            "type": "web_search_result_location", "url": "https://example.com/report",
            "title": "Test report", "encrypted_index": "test-reference"}]}]
        return {"blocks": [{"text": text, "citations": [{"url": "https://example.com/report", "title": "Test report"}]}],
                "messages": [{"role": "assistant", "content": native}], "model": self.model,
                "warnings": [], "usage": {"input_tokens": 10, "output_tokens": 20}}


class QuietHandler(server.AssetTrackerHandler):
    def log_message(self, *_):
        pass


class AccountSaleHttpTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.database = Path(self.directory.name) / "legacy.sqlite3"
        add_position({"symbol": "AAPL", "quantity": "8", "averagePrice": "100", "currency": "USD"},
                     {"symbol": "AAPL", "name": "Apple", "exchange": "NASDAQ", "instrumentType": "EQUITY"},
                     self.database)
        update_goal("AAPL", "Original long-term goal", self.database)
        self.http = server.AssetTrackerServer(("127.0.0.1", 0), QuietHandler)
        self.http.database = self.database
        self.http.analysis_provider = TestProvider("claude-haiku-5-5")
        self.http.chat_provider = TestProvider("claude-sonnet-5-5")
        self.http.ai_chart_provider = market
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.http.server_port}"
        self.anonymous = self.client()
        self.addCleanup(self.stop)

    def stop(self):
        self.http.shutdown()
        self.http.server_close()
        self.thread.join()
        self.directory.cleanup()

    @staticmethod
    def client():
        jar = CookieJar()
        return build_opener(HTTPCookieProcessor(jar)), jar

    def request(self, client, path, method="GET", body=None, headers=None):
        request = Request(self.base + path, method=method,
                          data=json.dumps(body).encode() if body is not None else None,
                          headers={"Content-Type": "application/json", **(headers or {})})
        try:
            response = client[0].open(request, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            return response.status, json.load(response), dict(response.headers)

    def register(self, username="Alice"):
        client = self.client()
        status, result, headers = self.request(client, "/api/auth/register", "POST",
                                              {"username": username, "password": PASSWORD})
        self.assertEqual(status, 201)
        return client, result, headers

    def positions(self, client):
        status, result, _ = self.request(client, "/api/positions")
        self.assertEqual(status, 200)
        return result["positions"]

    @staticmethod
    def sale(**changes):
        return {"requestId": str(uuid.uuid4()), "symbol": "AAPL", "quantity": "2", "price": "120",
                "fees": "5", "soldAt": "2026-12-01", **changes}

    def wait_ready(self, client, path):
        end = time.monotonic() + 4
        while time.monotonic() < end:
            status, state, _ = self.request(client, path)
            self.assertEqual(status, 200)
            if path.startswith("/api/chat"):
                if state["messages"] and not state["pendingRequestId"]:
                    return state
            elif state["progress"]["ready"] == state["progress"]["total"]:
                return state
            time.sleep(.02)
        self.fail("Background test job did not finish")

    def test_logged_out_private_apis_are_blocked_before_work(self):
        status, session, _ = self.request(self.anonymous, "/api/auth/session")
        self.assertEqual(status, 200)
        self.assertIsNone(session["user"])
        self.assertTrue(session["needsSetup"])
        paths = ["/api/positions", "/api/chart?symbol=AAPL&range=1mo", "/api/search?q=Apple",
                 "/api/analyses", "/api/chat?scope=portfolio", "/api/sales"]
        with patch.object(server, "get_chart") as chart, patch.object(server, "search_stocks") as search:
            for path in paths:
                with self.subTest(path=path):
                    self.assertEqual(self.request(self.anonymous, path)[0], 401)
            for path, method, body in [("/api/sales", "POST", self.sale()),
                                       ("/api/analyses", "POST", {}),
                                       ("/api/chat", "POST", {}),
                                       ("/api/positions/AAPL/goal", "PUT", {"investmentGoal": "Changed"})]:
                self.assertEqual(self.request(self.anonymous, path, method, body)[0], 401)
            chart.assert_not_called()
            search.assert_not_called()
        self.assertEqual(self.http.analysis_provider.calls, [])
        self.assertEqual(list_positions(self.database)[0]["quantity"], "8")

    def test_first_registration_imports_legacy_and_uses_private_cookie(self):
        alice, result, headers = self.register()
        self.assertTrue(result["importedLegacy"])
        self.assertEqual(result["user"]["username"], "Alice")
        self.assertEqual(set(result["user"]), {"id", "username"})
        self.assertNotIn("token", result)
        self.assertNotIn(PASSWORD, json.dumps(result))
        cookie = headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertEqual(len(list(alice[1])), 1)
        raw_token = list(alice[1])[0].value
        self.assertNotIn(raw_token, json.dumps(result))
        holding = self.positions(alice)[0]
        self.assertEqual((holding["quantity"], holding["averagePrice"], holding["investmentGoal"]),
                         ("8", "100", "Original long-term goal"))
        bob, bob_result, _ = self.register("Bob")
        self.assertFalse(bob_result["importedLegacy"])
        self.assertEqual(self.positions(bob), [])
        self.assertNotEqual(self.http.account_store.database_for(result["user"]["id"]),
                            self.http.account_store.database_for(bob_result["user"]["id"]))

    def test_partial_full_sales_and_rebuy_keep_profit_history(self):
        alice, _, _ = self.register()
        payload = self.sale()
        status, first, _ = self.request(alice, "/api/sales", "POST", payload)
        self.assertEqual(status, 201)
        self.assertEqual(first["sale"]["realizedProfit"], "35")
        self.assertEqual(first["position"]["quantity"], "6")
        self.assertEqual(self.request(alice, "/api/sales", "POST", payload)[1], first)
        self.assertEqual(self.positions(alice)[0]["quantity"], "6")
        status, final, _ = self.request(alice, "/api/sales", "POST", self.sale(quantity="6", price="90", fees="0"))
        self.assertEqual(status, 201)
        self.assertEqual(final["sale"]["realizedProfit"], "-60")
        self.assertIsNone(final["position"])
        self.assertEqual(self.positions(alice), [])
        with patch.object(server, "get_chart", side_effect=market):
            self.assertEqual(self.request(alice, "/api/positions", "POST",
                                         {"symbol": "AAPL", "quantity": "3", "averagePrice": "80", "currency": "USD"})[0], 201)
        self.assertEqual(self.positions(alice)[0]["quantity"], "3")
        status, history, _ = self.request(alice, "/api/sales")
        self.assertEqual(status, 200)
        self.assertEqual(len(history["sales"]), 2)
        self.assertEqual({row["realizedProfit"] for row in history["sales"]}, {"35", "-60"})
        self.assertEqual(list_positions(self.database)[0]["quantity"], "8")

    def test_other_account_cannot_replay_or_read_a_sale_it_does_not_own(self):
        alice, _, _ = self.register()
        payload = self.sale()
        self.assertEqual(self.request(alice, "/api/sales", "POST", payload)[0], 201)
        bob, _, _ = self.register("Bob")
        self.assertEqual(self.request(bob, "/api/sales")[1]["sales"], [])
        self.assertEqual(self.request(bob, "/api/sales", "POST", payload)[0], 404)
        self.assertEqual(self.positions(bob), [])
        self.assertEqual(self.positions(alice)[0]["quantity"], "6")
        with patch.object(server, "get_chart", side_effect=market):
            self.request(bob, "/api/positions", "POST",
                         {"symbol": "AAPL", "quantity": "3", "averagePrice": "10", "currency": "USD"})
        # IDs are private to each account; this records Bob's own cost basis, not Alice's result.
        status, own_sale, _ = self.request(bob, "/api/sales", "POST", payload)
        self.assertEqual(status, 201)
        self.assertEqual(own_sale["sale"]["realizedProfit"], "215")
        self.assertEqual(self.positions(bob)[0]["quantity"], "1")
        self.assertEqual(self.request(alice, "/api/sales")[1]["sales"][0]["realizedProfit"], "35")

    def test_logout_revokes_old_cookie_and_login_restores_only_that_account(self):
        alice, registered, _ = self.register()
        self.request(alice, "/api/sales", "POST", self.sale())
        original_cookie = "; ".join(cookie.name + "=" + cookie.value for cookie in alice[1])
        status, result, headers = self.request(alice, "/api/auth/logout", "POST", {})
        self.assertEqual((status, result), (200, {"user": None}))
        self.assertIn("Max-Age=0", headers["Set-Cookie"])
        self.assertEqual(self.request(alice, "/api/positions")[0], 401)
        self.assertEqual(self.request(self.anonymous, "/api/positions", headers={"Cookie": original_cookie})[0], 401)
        self.assertEqual(self.request(alice, "/api/auth/login", "POST", {"username": "Alice", "password": "wrong-password"})[0], 401)
        status, result, _ = self.request(alice, "/api/auth/login", "POST", {"username": "aLiCe", "password": PASSWORD})
        self.assertEqual(status, 200)
        self.assertEqual(result["user"], registered["user"])
        self.assertEqual(self.positions(alice)[0]["quantity"], "6")
        self.assertEqual(len(self.request(alice, "/api/sales")[1]["sales"]), 1)

    def test_goals_analysis_and_chat_are_private_but_budget_and_gate_are_shared(self):
        alice, alice_user, _ = self.register()
        bob, bob_user, _ = self.register("Bob")
        with patch.object(server, "get_chart", side_effect=market):
            self.request(bob, "/api/positions", "POST",
                         {"symbol": "AAPL", "quantity": "3", "averagePrice": "10", "currency": "USD"})
        for client, goal in [(alice, "Alice private goal"), (bob, "Bob private goal")]:
            self.assertEqual(self.request(client, "/api/positions/AAPL/goal", "PUT", {"investmentGoal": goal})[0], 200)
            self.wait_ready(client, "/api/analyses")
        alice_analyses = self.request(alice, "/api/analyses")[1]
        bob_analyses = self.request(bob, "/api/analyses")[1]
        self.assertIn("Alice private goal", json.dumps(alice_analyses))
        self.assertNotIn("Bob private goal", json.dumps(alice_analyses))
        self.assertIn("Bob private goal", json.dumps(bob_analyses))
        self.assertNotIn("Alice private goal", json.dumps(bob_analyses))
        for client, message in [(alice, "Alice private conversation"), (bob, "Bob private conversation")]:
            self.assertEqual(self.request(client, "/api/chat", "POST", {
                "scope": "stock", "symbol": "AAPL", "message": message, "requestId": str(uuid.uuid4())})[0], 202)
            self.wait_ready(client, "/api/chat?scope=stock&symbol=AAPL")
        alice_chat = self.request(alice, "/api/chat?scope=stock&symbol=AAPL")[1]
        bob_chat = self.request(bob, "/api/chat?scope=stock&symbol=AAPL")[1]
        self.assertIn("Alice private conversation", json.dumps(alice_chat))
        self.assertNotIn("Bob private conversation", json.dumps(alice_chat))
        self.assertIn("Bob private conversation", json.dumps(bob_chat))
        self.assertNotIn("Alice private conversation", json.dumps(bob_chat))
        alice_service = self.http.ai_services[alice_user["user"]["id"]]
        bob_service = self.http.ai_services[bob_user["user"]["id"]]
        self.assertIsNot(alice_service, bob_service)
        self.assertNotEqual(alice_service.database, bob_service.database)
        self.assertIs(alice_service.budget, bob_service.budget)
        self.assertIs(alice_service.provider_gate, bob_service.provider_gate)
        self.assertIs(alice_service.provider_gate, self.http.ai_gate)

    def test_cross_origin_and_invalid_sales_do_not_mutate_private_holdings(self):
        evil = {"Origin": "https://unrelated.example"}
        self.assertEqual(self.request(self.anonymous, "/api/auth/register", "POST",
                                     {"username": "Intruder", "password": PASSWORD}, evil)[0], 403)
        self.assertTrue(self.request(self.anonymous, "/api/auth/session")[1]["needsSetup"])
        alice, _, _ = self.register()
        self.assertEqual(self.request(alice, "/api/sales", "POST", self.sale(), evil)[0], 403)
        for payload, expected in [(self.sale(quantity="9"), 409), (self.sale(price="-1"), 400),
                                  ({**self.sale(), "currency": "EUR"}, 400), (self.sale(requestId="bad"), 400)]:
            self.assertEqual(self.request(alice, "/api/sales", "POST", payload)[0], expected)
        self.assertEqual(self.positions(alice)[0]["quantity"], "8")
        self.assertEqual(self.request(alice, "/api/sales")[1]["sales"], [])


if __name__ == "__main__":
    unittest.main()
