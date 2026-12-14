"""Prove that a backend-only test credential never enters public or stored data."""

from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import uuid

from ai_provider import ClaudeProvider
from ai_service import AIService
from portfolio import add_position
import server
from http_auth import sign_in_fixture


TEST_KEY = "sentinel-test-key-backend-only"


class FakeSDK:
    """Capture authentication separately from the model's actual request input."""

    def __init__(self):
        self.authentication = []
        self.requests = []
        self.fail = False

    def Anthropic(self, **authentication):
        self.authentication.append(authentication)
        return SimpleNamespace(messages=SimpleNamespace(create=self.create), close=lambda: None)

    def create(self, **request):
        self.requests.append(deepcopy(request))
        if self.fail:
            # Simulate an unsafe SDK exception without involving a real credential.
            raise RuntimeError("Private SDK request included " + TEST_KEY)
        return SimpleNamespace(
            content=[{"type": "text", "text": "Hold — The new orders support the existing position.", "citations": [{
                "type": "web_search_result_location", "url": "https://example.com/filing",
                "title": "Explicit test filing", "encrypted_index": "test-index",
            }]}],
            stop_reason="end_turn", model="claude-sonnet-5-5",
            usage={"input_tokens": 10, "output_tokens": 20},
        )


def market_data(symbol, period):
    return {"symbol": symbol, "name": "Apple", "exchange": "NASDAQ", "currency": "USD", "price": 110,
            "marketTime": 1700000000, "fetchedAt": 1700000001, "source": "Test fixture", "stale": False,
            "points": [{"time": 1690000000, "close": 100}, {"time": 1700000000, "close": 110}]}


class QuietHandler(server.AssetTrackerHandler):
    def log_message(self, *_):
        pass


class KeyBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.database = Path(self.directory.name) / "test.sqlite3"
        add_position({"symbol": "AAPL", "quantity": "2", "averagePrice": "100", "currency": "USD"},
                     {"symbol": "AAPL", "name": "Apple", "exchange": "NASDAQ", "instrumentType": "EQUITY"},
                     self.database)
        self.sdk = FakeSDK()
        self.sdk_patch = patch("ai_provider.import_module", return_value=self.sdk)
        self.sdk_patch.start()
        self.addCleanup(self.sdk_patch.stop)
        provider = ClaudeProvider(api_key=TEST_KEY, model="claude-sonnet-5-5")
        self.http = server.AssetTrackerServer(("127.0.0.1", 0), QuietHandler)
        self.http.database = self.database
        self.cookie, user, self.database = sign_in_fixture(self.http)
        self.service = AIService(self.database, market_data, provider=provider)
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

    def request(self, path, body=None):
        encoded = json.dumps(body).encode() if body is not None else None
        request = Request(self.base + path, data=encoded, headers={"Content-Type": "application/json", "Cookie": self.cookie})
        try:
            response = urlopen(request, timeout=3)
        except HTTPError as error:
            response = error
        with response:
            raw = response.read().decode("utf-8")
            self.assertNotIn(TEST_KEY, raw)
            return response.status, raw

    def state(self, path, body=None):
        status, raw = self.request(path, body)
        return status, json.loads(raw)

    def wait_terminal(self, path):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            status, state = self.state(path)
            self.assertEqual(status, 200)
            if path == "/api/analyses":
                if all(entry["status"] in {"ready", "error"} for entry in state["analyses"]):
                    return state
            elif state["messages"] and not state["pendingRequestId"]:
                return state
            time.sleep(.02)
        self.fail("The isolated credential-boundary job did not finish")

    def assert_private_storage_and_model_input(self):
        with closing(sqlite3.connect(self.database)) as connection:
            for table in ("positions", "ai_analyses", "ai_chat_requests"):
                rows = connection.execute(f"SELECT * FROM {table}").fetchall()
                self.assertNotIn(TEST_KEY, json.dumps(rows))
        self.assertTrue(self.sdk.authentication)
        self.assertTrue(all(call["api_key"] == TEST_KEY for call in self.sdk.authentication))
        self.assertNotIn(TEST_KEY, json.dumps(self.sdk.requests))

    def test_successful_analysis_and_chat_keep_key_only_in_sdk_authentication(self):
        self.assertTrue(self.state("/api/analyses")[1]["configuration"]["configured"])
        self.assertEqual(self.state("/api/analyses", {})[0], 202)
        analyses = self.wait_terminal("/api/analyses")
        self.assertEqual(analyses["analyses"][0]["status"], "ready")
        message = {"scope": "stock", "symbol": "AAPL", "message": "Challenge this thesis.",
                   "requestId": str(uuid.uuid4())}
        self.assertEqual(self.state("/api/chat", message)[0], 202)
        conversation = self.wait_terminal("/api/chat?scope=stock&symbol=AAPL")
        self.assertEqual(conversation["messages"][-1]["status"], "ready")
        self.assertEqual(self.state("/api/chat?scope=portfolio")[0], 200)
        self.assert_private_storage_and_model_input()

    def test_provider_errors_are_redacted_before_http_or_sqlite_storage(self):
        self.sdk.fail = True
        self.assertEqual(self.state("/api/analyses", {})[0], 202)
        assessment = self.wait_terminal("/api/analyses")["analyses"][0]
        self.assertEqual(assessment["status"], "error")
        self.assertNotIn("Private SDK request", assessment["error"])
        message = {"scope": "portfolio", "message": "Compare my holdings.", "requestId": str(uuid.uuid4())}
        self.assertEqual(self.state("/api/chat", message)[0], 202)
        reply = self.wait_terminal("/api/chat?scope=portfolio")["messages"][-1]
        self.assertEqual(reply["status"], "error")
        self.assertNotIn("Private SDK request", reply["error"])
        # Invalid HTTP requests also return fixed public errors, not request context.
        self.assertEqual(self.state("/api/chat", {"scope": "unknown"})[0], 400)
        self.assert_private_storage_and_model_input()

    def test_private_files_cannot_be_downloaded_and_public_assets_have_no_key(self):
        private_paths = ["/.env", "/.env.local", "/ai_provider.py", "/prompts.py", "/requirements.txt",
                         "/data/market_cache.sqlite3", "/../ai_provider.py", "/%2eenv", "/.env?download=1"]
        for path in private_paths:
            with self.subTest(path=path):
                self.assertEqual(self.request(path)[0], 404)
        for path in server.STATIC_FILES:
            with self.subTest(public_asset=path):
                self.assertEqual(self.request(path)[0], 200)


if __name__ == "__main__":
    unittest.main()
