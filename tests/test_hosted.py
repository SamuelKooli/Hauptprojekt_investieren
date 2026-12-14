"""Exercise the hosted entry point using only loopback sockets and temporary storage."""

from contextlib import closing, contextmanager, redirect_stderr, redirect_stdout
from http.client import HTTPConnection
from http.cookies import SimpleCookie
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

import server
from test_accounts_sales_http import PASSWORD, QuietHandler


ORIGIN = "https://school.example.org"
HOST = "school.example.org"


@contextmanager
def serving(database):
    with server.AssetTrackerServer(("127.0.0.1", 0), QuietHandler) as http:
        http.public_origin = ORIGIN
        http.database = database
        thread = threading.Thread(target=http.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
        thread.start()
        try:
            yield http
        finally:
            http.shutdown()
            thread.join()


def request(http, path, *, payload=None, headers=None):
    # The proxy would normally deliver this Host and Origin after terminating TLS.
    connection = HTTPConnection("127.0.0.1", http.server_port, timeout=3)
    try:
        method = "POST" if payload is not None else "GET"
        request_headers = {"Host": HOST, "Content-Type": "application/json", **(headers or {})}
        connection.request(method, path, body=json.dumps(payload) if payload is not None else None,
                           headers=request_headers)
        response = connection.getresponse()
        return response.status, json.load(response), response.getheader("Set-Cookie")
    finally:
        connection.close()


class HostedModeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.volume = Path(temporary.name).resolve()
        self.database = self.volume / "market_cache.sqlite3"

    def test_hosted_startup_uses_configured_origin_port_and_storage(self):
        with patch.dict(os.environ, {"ASSET_TRACKER_PUBLIC_ORIGIN": ORIGIN, "PORT": "9182",
                                     "ASSET_TRACKER_DATA_DIR": str(self.volume)}, clear=True), \
                patch("sys.argv", ["server.py", "--hosted"]), \
                patch.object(server, "AssetTrackerServer") as constructor, redirect_stdout(io.StringIO()):
            server.main()
        self.assertEqual(constructor.call_args.args[0], ("127.0.0.1", 9182))
        app = constructor.return_value
        self.assertEqual(app.public_origin, ORIGIN)
        self.assertEqual(app.database, self.database)
        app.serve_forever.assert_called_once()

    def test_hosted_startup_requires_https_origin_and_separate_storage(self):
        cases = [
            {"ASSET_TRACKER_PUBLIC_ORIGIN": ORIGIN},
            {"ASSET_TRACKER_DATA_DIR": str(self.volume)},
            {"ASSET_TRACKER_PUBLIC_ORIGIN": "http://" + HOST, "ASSET_TRACKER_DATA_DIR": str(self.volume)},
            {"ASSET_TRACKER_PUBLIC_ORIGIN": ORIGIN, "ASSET_TRACKER_DATA_DIR": str(server.DATABASE.parent)},
        ]
        for environment in cases:
            with self.subTest(environment=environment), patch.dict(os.environ, environment, clear=True), \
                    patch("sys.argv", ["server.py", "--hosted"]), \
                    patch.object(server, "AssetTrackerServer") as constructor, redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    server.main()
                constructor.assert_not_called()

    def test_existing_local_start_is_unchanged_in_a_host_environment(self):
        with patch.dict(os.environ, {"PORT": "9182", "ASSET_TRACKER_PUBLIC_ORIGIN": ORIGIN,
                                     "ASSET_TRACKER_DATA_DIR": str(self.volume)}, clear=True), \
                patch("sys.argv", ["server.py"]), \
                patch.object(server, "AssetTrackerServer") as constructor, redirect_stdout(io.StringIO()):
            server.main()
        self.assertEqual(constructor.call_args.args[0], ("127.0.0.1", 8000))

    def test_only_the_exact_public_origin_and_host_can_register(self):
        with serving(self.database) as http:
            denied = [
                {},
                {"Origin": "http://" + HOST},
                {"Origin": ORIGIN + ".other.example"},
                {"Host": "different.example", "Origin": ORIGIN, "X-Forwarded-Host": HOST},
                {"Host": f"localhost:{http.server_port}", "Origin": ORIGIN},
            ]
            for headers in denied:
                with self.subTest(headers=headers):
                    status, _, _ = request(http, "/api/auth/register", headers=headers,
                                           payload={"username": "student", "password": PASSWORD})
                    self.assertEqual(status, 403)
            status, _, _ = request(http, "/api/auth/register", headers={"Origin": ORIGIN},
                                   payload={"username": "student", "password": PASSWORD})
            self.assertEqual(status, 201)

    def test_session_and_account_survive_restart_and_first_user_cannot_set_a_shared_key(self):
        # A first visitor must never inherit existing data from the shared cache.
        with closing(sqlite3.connect(self.database)) as cache, cache:
            cache.execute("CREATE TABLE legacy_marker (value TEXT)")
        with serving(self.database) as http:
            status, result, header = request(http, "/api/auth/register", headers={"Origin": ORIGIN},
                                             payload={"username": "student", "password": PASSWORD})
            self.assertEqual(status, 201)
            user = result["user"]
            cookie = SimpleCookie(header)["__Host-asset_tracker_session"]
            self.assertTrue(cookie["secure"])
            self.assertTrue(cookie["httponly"])
            self.assertEqual(cookie["samesite"], "Strict")
            self.assertEqual(cookie["path"], "/")
            self.assertEqual(cookie["domain"], "")
            self.assertTrue((self.volume / "accounts.sqlite3").is_file())
            personal = self.volume / "users" / (user["id"] + ".sqlite3")
            self.assertTrue(personal.is_file())
            with closing(sqlite3.connect(personal)) as account:
                marker = account.execute("SELECT name FROM sqlite_master WHERE name='legacy_marker'").fetchone()
                self.assertIsNone(marker)
        with serving(self.database) as restarted:
            headers = {"Cookie": cookie.key + "=" + cookie.value, "Origin": ORIGIN}
            status, session, _ = request(restarted, "/api/auth/session", headers=headers)
            self.assertEqual(status, 200)
            self.assertEqual(session["user"], user)
            status, settings, _ = request(restarted, "/api/settings/claude", headers=headers)
            self.assertEqual(status, 200)
            self.assertIs(settings["canManage"], False)
            with patch.object(server.ai_provider, "verify_web_key") as verifier:
                status, _, _ = request(restarted, "/api/settings/claude",
                                       payload={"apiKey": "unusable-test-value"}, headers=headers)
                self.assertEqual(status, 403)
                verifier.assert_not_called()
