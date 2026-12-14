"""Check local startup and server reuse without opening a browser."""

from contextlib import contextmanager, redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler
import io
import json
import threading
import unittest
from unittest.mock import patch
from urllib.request import urlopen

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
                self.assertEqual(json.load(response), {"app": "asset-tracker"})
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


if __name__ == "__main__":
    unittest.main()
