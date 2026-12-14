"""Exercise the local AI HTTP endpoints without calling a model or market service."""

import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
import uuid
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from ai_service import AIService
from portfolio import add_position
import server
from http_auth import sign_in_fixture


class FakeProvider:
    def __init__(self):
        self.calls = []

    def status(self):
        return {"configured": True, "model": "test-model", "message": ""}

    def generate(self, system, messages):
        self.calls.append((system, messages))
        text = "Hold — This is an explicit test fixture."
        return {"blocks": [{"text": text, "citations": [{"url": "https://example.com/filing", "title": "Test filing"}]}],
                "messages": [{"role": "assistant", "content": [{"type": "text", "text": text}]}],
                "model": "test-model", "usage": {}, "warnings": []}


def quote(symbol, period):
    return {"symbol": symbol, "name": "Test company", "exchange": "NASDAQ", "currency": "USD", "price": 110,
            "marketTime": 1700000000, "fetchedAt": 1700000001, "source": "Test fixture", "stale": False,
            "points": [{"time": 1690000000, "close": 100}, {"time": 1700000000, "close": 110}]}


class QuietHandler(server.AssetTrackerHandler):
    def log_message(self, *_):
        pass


class AIHttpTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.database = Path(self.directory.name) / "test.sqlite3"
        add_position({"symbol": "AAPL", "quantity": "2", "averagePrice": "100", "currency": "USD"},
                     {"symbol": "AAPL", "name": "Apple", "exchange": "NASDAQ", "instrumentType": "EQUITY"},
                     self.database)
        self.provider = FakeProvider()
        self.http = server.AssetTrackerServer(("127.0.0.1", 0), QuietHandler)
        self.http.database = self.database
        self.cookie, user, self.database = sign_in_fixture(self.http)
        self.service = AIService(self.database, quote, self.provider)
        self.http.ai_services = {user["id"]: self.service}
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.http.server_port}"
        self.addCleanup(self.stop)

    def stop(self):
        self.http.shutdown()
        self.http.server_close()
        self.thread.join()
        self.directory.cleanup()

    def request(self, path, method="GET", body=None, headers=None):
        encoded = json.dumps(body).encode() if body is not None else None
        request = Request(self.base + path, data=encoded, method=method,
                          headers={"Content-Type": "application/json", "Cookie": self.cookie, **(headers or {})})
        try:
            response = urlopen(request, timeout=3)
        except HTTPError as error:
            response = error
        with response:
            return response.status, json.load(response)

    def wait_ready(self, path):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            status, state = self.request(path)
            self.assertEqual(status, 200)
            if path.startswith("/api/chat"):
                if state["messages"] and not state["pendingRequestId"]:
                    return state
            elif state["progress"]["ready"] == state["progress"]["total"]:
                return state
            time.sleep(.02)
        self.fail("Background test job did not finish")

    def test_assessment_is_queued_and_reused_on_next_load(self):
        self.assertEqual(self.request("/api/analyses", "POST", {})[0], 202)
        result = self.wait_ready("/api/analyses")
        self.assertEqual(result["analyses"][0]["symbol"], "AAPL")
        self.assertTrue(result["analyses"][0]["analysis"]["blocks"])
        self.assertEqual(result["analyses"][0]["analysis"]["recommendation"], "Hold")
        self.request("/api/analyses", "POST", {})
        self.assertEqual(len(self.provider.calls), 1)

    def test_explicit_goal_save_persists_and_refreshes_only_that_stock(self):
        status, result = self.request("/api/positions/AAPL/goal", "PUT", {"investmentGoal": "Hold for three years"})
        self.assertEqual(status, 200)
        self.assertEqual(result["position"]["goalVersion"], 1)
        analysis = self.wait_ready("/api/analyses")["analyses"][0]
        self.assertEqual(analysis["analysis"]["goal"], "Hold for three years")
        self.assertEqual(self.request("/api/positions")[1]["positions"][0]["investmentGoal"], "Hold for three years")

    def test_chat_survives_reload_and_duplicate_submission(self):
        body = {"scope": "stock", "symbol": "AAPL", "message": "Challenge my thesis.", "requestId": str(uuid.uuid4())}
        self.assertEqual(self.request("/api/chat", "POST", body)[0], 202)
        state = self.wait_ready("/api/chat?scope=stock&symbol=AAPL")
        self.assertEqual([message["role"] for message in state["messages"]], ["user", "assistant"])
        self.assertEqual(self.request("/api/chat", "POST", body)[0], 202)
        self.assertEqual(len(self.provider.calls), 1)
        self.assertEqual(self.request("/api/chat?scope=portfolio")[1]["messages"], [])
        self.assertEqual(self.request("/api/positions")[1]["positions"][0]["investmentGoal"], "")

    def test_invalid_or_cross_origin_requests_never_call_the_provider(self):
        requests = [
            ("/api/analyses", "POST", {}, {"Origin": "https://unrelated.example"}, 403),
            ("/api/analyses", "POST", {}, {"Host": "unrelated.example"}, 403),
            ("/api/analyses", "POST", {"symbols": ["MSFT"]}, None, 404),
            ("/api/analyses", "POST", {"retry": "true"}, None, 400),
            ("/api/chat?scope=stock&symbol=AAPL&symbol=MSFT", "GET", None, None, 400),
            ("/api/chat", "POST", {"scope": "stock", "symbol": "AAPL", "message": "Hi", "requestId": "bad"}, None, 400),
            ("/api/positions/AAPL/goal", "PUT", {"investmentGoal": "x" * 501}, None, 400),
        ]
        for path, method, body, headers, expected in requests:
            with self.subTest(path=path, expected=expected):
                self.assertEqual(self.request(path, method, body, headers)[0], expected)
        self.assertEqual(self.provider.calls, [])


if __name__ == "__main__":
    unittest.main()
