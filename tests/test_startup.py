"""Check local startup and server reuse without opening a browser."""

from contextlib import contextmanager, redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler
import io
import json
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import tempfile
from pathlib import Path

import server


class OtherAppHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b'{"app": "another-app"}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


@contextmanager
def running_server(handler):
    http = server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    try:
        yield http.server_port
    finally:
        http.shutdown()
        http.server_close()
        thread.join()


class StartupTests(unittest.TestCase):
    def test_health_endpoint_identifies_asset_tracker(self):
        with running_server(server.AssetTrackerHandler) as port:
            with urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(json.load(response), {"app": "asset-tracker", "build": server.CODE_BUILD})
            self.assertTrue(server.tracker_is_running(port))

    def test_open_reuses_existing_tracker_without_binding_again(self):
        with running_server(server.AssetTrackerHandler) as port:
            with patch("sys.argv", ["server.py", "--open", "--port", str(port)]), \
                    patch.object(server, "AssetTrackerServer") as create_server, \
                    patch.object(server.webbrowser, "open") as open_browser, \
                    redirect_stdout(io.StringIO()) as output:
                server.main()
            create_server.assert_not_called()
            open_browser.assert_called_once_with(f"http://localhost:{port}")
            self.assertIn("already running", output.getvalue())

    def test_occupied_other_app_port_fails_without_opening_browser(self):
        real_server = server.AssetTrackerServer

        def guarded_server(*args, **kwargs):
            http = real_server(*args, **kwargs)
            # An unexpected second successful bind must fail the test, not hang it.
            http.serve_forever = lambda: self.fail("An occupied port was bound a second time.")
            return http

        with running_server(OtherAppHandler) as port:
            self.assertFalse(server.tracker_is_running(port))
            with patch("sys.argv", ["server.py", "--open", "--port", str(port)]), \
                    patch.object(server, "AssetTrackerServer", side_effect=guarded_server), \
                    patch.object(server.webbrowser, "open") as open_browser, \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as errors:
                with self.assertRaises(SystemExit) as exited:
                    server.main()
            self.assertEqual(exited.exception.code, 1)
            open_browser.assert_not_called()
            self.assertIn("Unable to start Asset Tracker", errors.getvalue())


    def shutdown_status(self, port, token):
        request = Request(f"http://127.0.0.1:{port}/api/shutdown", data=b"", method="POST",
                          headers={server.SHUTDOWN_HEADER: token} if token is not None else {})
        try:
            with urlopen(request, timeout=2) as response:
                return response.status
        except HTTPError as error:
            return error.code

    def test_shutdown_needs_the_private_token(self):
        http = server.AssetTrackerServer(("127.0.0.1", 0), server.AssetTrackerHandler)
        http.shutdown_token = "secret-token"
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            port = http.server_port
            self.assertEqual(self.shutdown_status(port, None), 404)
            self.assertEqual(self.shutdown_status(port, "wrong"), 404)
            self.assertTrue(server.tracker_is_running(port))
            self.assertEqual(self.shutdown_status(port, "secret-token"), 200)
            thread.join(5)
            self.assertFalse(thread.is_alive())
        finally:
            http.server_close()

    def test_hosted_server_never_accepts_shutdown(self):
        http = server.AssetTrackerServer(("127.0.0.1", 0), server.AssetTrackerHandler)
        http.shutdown_token = "secret-token"
        http.public_origin = "https://tracker.example.com"
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            self.assertEqual(self.shutdown_status(http.server_port, "secret-token"), 404)
        finally:
            http.shutdown()
            http.server_close()
            thread.join()

    def test_open_replaces_tracker_running_older_code(self):
        http = server.AssetTrackerServer(("127.0.0.1", 0), server.AssetTrackerHandler)
        http.shutdown_token = "old-token"
        http.build = "older-build"
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        port = http.server_port
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, f".server-{port}.token").write_text("old-token", encoding="utf-8")
            started = []

            def fake_server(*args, **kwargs):
                started.append(args)
                raise OSError("stop after replacing")

            try:
                with patch.object(server, "DATABASE", Path(folder) / "market_cache.sqlite3"), \
                        patch("sys.argv", ["server.py", "--open", "--port", str(port)]), \
                        patch.object(server, "AssetTrackerServer", side_effect=fake_server), \
                        patch.object(server.webbrowser, "open") as open_browser, \
                        redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit):
                        server.main()
                thread.join(5)
                self.assertFalse(thread.is_alive(), "The outdated server should have stopped.")
                self.assertEqual(len(started), 1, "A new server should be started on the freed port.")
                self.assertIn("older version", output.getvalue())
                open_browser.assert_not_called()
            finally:
                if thread.is_alive():
                    http.shutdown()
                    thread.join()
                http.server_close()

    def test_open_explains_when_older_tracker_cannot_be_stopped(self):
        with running_server(server.AssetTrackerHandler) as port, tempfile.TemporaryDirectory() as folder:
            with patch.object(server, "running_tracker", return_value={"app": "asset-tracker", "build": "older-build"}), \
                    patch.object(server, "DATABASE", Path(folder) / "market_cache.sqlite3"), \
                    patch("sys.argv", ["server.py", "--open", "--port", str(port)]), \
                    patch.object(server, "AssetTrackerServer") as create_server, \
                    patch.object(server.webbrowser, "open") as open_browser, \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as errors:
                with self.assertRaises(SystemExit) as exited:
                    server.main()
            self.assertEqual(exited.exception.code, 1)
            create_server.assert_not_called()
            open_browser.assert_not_called()
            self.assertIn("Close its window", errors.getvalue())


    def test_no_browser_reuses_running_tracker_quietly(self):
        with running_server(server.AssetTrackerHandler) as port:
            with patch("sys.argv", ["server.py", "--open", "--no-browser", "--port", str(port)]), \
                    patch.object(server, "AssetTrackerServer") as create_server, \
                    patch.object(server.webbrowser, "open") as open_browser, \
                    redirect_stdout(io.StringIO()) as output:
                server.main()
            create_server.assert_not_called()
            open_browser.assert_not_called()
            self.assertIn("already running", output.getvalue())

    def test_no_browser_requires_open(self):
        with patch("sys.argv", ["server.py", "--no-browser"]), redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as exited:
                server.main()
        self.assertEqual(exited.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
