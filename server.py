"""Serve Asset Tracker and cache Yahoo Finance responses in SQLite."""

import argparse
import hashlib
import hmac
import secrets
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.cookies import CookieError, SimpleCookie
import json
import math
import os
from pathlib import Path
import re
import socket
import sqlite3
import threading
import time
import webbrowser
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit
from urllib.request import Request, urlopen

from portfolio import PortfolioError, add_position, list_positions, normalize_symbol, remove_position, update_goal, update_position, validate_position
from ai_service import AIError, AIService
from ai_budget import BudgetLedger
import ai_provider
from ai_provider import ClaudeProvider
from accounts import AccountError, AccountStore
from transactions import list_sales, record_sale
from search_matching import matched_word, search_rank, search_text, swap_queries


ROOT = Path(__file__).resolve().parent
DATABASE = ROOT / "data" / "market_cache.sqlite3"


def code_fingerprint():
    """Identify the Python code this process loaded. Pages are read per request,
    but routes and the static file list only change when the server restarts."""
    digest = hashlib.sha256()
    for path in sorted(ROOT.glob("*.py")):
        digest.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()[:16]


CODE_BUILD = code_fingerprint()
SHUTDOWN_HEADER = "X-Asset-Tracker-Shutdown"


def shutdown_token_path(port):
    # The token stays in the private data folder: a web page cannot read it,
    # so only a local program started by the user can stop the server.
    return DATABASE.parent / f".server-{port}.token"
INTERVALS = {"1d": "5m", "1mo": "1d", "6mo": "1d", "1y": "1d"}
STATIC_FILES = {
    "/": ("index.html", "text/html"),
    "/index.html": ("index.html", "text/html"),
    "/styles.css": ("styles.css", "text/css"),
    "/script.js": ("script.js", "text/javascript"),
    "/motion.js": ("motion.js", "text/javascript"),
    "/portfolio.js": ("portfolio.js", "text/javascript"),
    "/stock-search.js": ("stock-search.js", "text/javascript"),
    "/assistant.js": ("assistant.js", "text/javascript"),
    "/accounts.js": ("accounts.js", "text/javascript"),
    "/sales.js": ("sales.js", "text/javascript"),
    "/holdings.js": ("holdings.js", "text/javascript"),
    "/launcher.js": ("launcher.js", "text/javascript"),
}
# A fixed set of locks coalesces requests without growing for every new symbol.
FETCH_LOCKS = [threading.Lock() for _ in range(32)]
SEARCH_CACHE = OrderedDict()
SEARCH_LOCK = threading.Lock()
AI_SERVICE_LOCK = threading.Lock()
ACCOUNT_STORE_LOCK = threading.Lock()


class MarketDataError(Exception):
    """The provider could not supply a usable quote and chart."""


class ClaudeSettings:
    """A verified replacement key lives only in this server process."""

    def __init__(self):
        self.api_key = None
        self.update_lock = threading.Lock()


def finite_number(value):
    """Reject missing values, booleans and non-standard JSON numbers."""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return value
    return None


def normalize_chart(raw, symbol, period, fetched_at):
    """Keep the real timestamps and prices; never invent missing observations."""
    try:
        result = raw["chart"]["result"][0]
        meta = result["meta"]
        timestamps = result["timestamp"]
        closes = result["indicators"]["quote"][0]["close"]
        price = finite_number(meta.get("regularMarketPrice"))
        market_time = finite_number(meta.get("regularMarketTime"))
        currency = meta.get("currency")
        if meta.get("symbol") != symbol or price is None or market_time is None or not currency:
            raise ValueError("Missing quote metadata")

        # A dictionary removes duplicate timestamps while preserving the last value.
        prices = {}
        for timestamp, close in zip(timestamps, closes):
            timestamp, close = finite_number(timestamp), finite_number(close)
            if timestamp is not None and close is not None:
                prices[int(timestamp)] = close
        points = [{"time": timestamp, "close": close} for timestamp, close in sorted(prices.items())]
        if len(points) < 2:
            raise ValueError("Insufficient chart observations")

        previous_close = finite_number(meta.get("previousClose"))
        if previous_close is None and period != "1d":
            # chartPreviousClose refers to the start of the selected range, not
            # yesterday. Daily history can instead supply the prior session close.
            offset = finite_number(meta.get("gmtoffset"))
            if offset is not None:
                exchange_zone = timezone(timedelta(seconds=offset))
                quote_date = datetime.fromtimestamp(market_time, exchange_zone).date()
                earlier = [point["close"] for point in points
                           if datetime.fromtimestamp(point["time"], exchange_zone).date() < quote_date]
                if earlier:
                    previous_close = earlier[-1]

        # Yahoo quotes some exchanges in minor units. Convert quote and history
        # together so a British pence price cannot be displayed as pounds.
        minor_units = {"GBp": "GBP", "GBX": "GBP", "ZAc": "ZAR"}
        if currency in minor_units:
            currency = minor_units[currency]
            price /= 100
            previous_close = previous_close / 100 if previous_close is not None else None
            points = [{"time": point["time"], "close": point["close"] / 100} for point in points]

        change = price - previous_close if previous_close is not None else None
        change_percent = change / previous_close * 100 if previous_close else None
        return {
            "symbol": symbol,
            "name": meta.get("longName") or meta.get("shortName") or symbol,
            "instrumentType": meta.get("instrumentType"),
            "range": period,
            "currency": currency,
            "exchange": meta.get("fullExchangeName") or meta.get("exchangeName") or "Unknown exchange",
            "timezone": meta.get("exchangeTimezoneName") or "UTC",
            "price": price,
            "previousClose": previous_close,
            "change": change,
            "changePercent": change_percent,
            "marketTime": int(market_time),
            "points": points,
            "fetchedAt": int(fetched_at),
            "source": "Yahoo Finance",
        }
    except (KeyError, IndexError, TypeError, ValueError, OverflowError) as error:
        raise MarketDataError("Yahoo Finance returned incomplete market data.") from error


def fetch_market_data(symbol, period):
    """Use Yahoo's public chart endpoint for both the latest quote and history."""
    query = urlencode({"range": period, "interval": INTERVALS[period], "includePrePost": "false"})
    for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
        request = Request(
            f"https://{host}/v8/finance/chart/{quote(symbol, safe='')}?{query}",
            headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"},
        )
        try:
            with urlopen(request, timeout=8) as response:
                raw = json.load(response)
            return normalize_chart(raw, symbol, period, time.time())
        except (HTTPError, URLError, TimeoutError, OSError, ValueError, MarketDataError):
            # The second Yahoo host is only tried after the first one fails.
            continue
    raise MarketDataError("Market data is temporarily unavailable. Please try again shortly.")


def normalize_search(raw, query=""):
    if not isinstance(raw, dict) or not isinstance(raw.get("quotes"), list):
        raise MarketDataError("The stock search provider returned an incomplete response.")
    results = []
    seen = set()
    for item in raw["quotes"]:
        if not isinstance(item, dict) or item.get("quoteType") != "EQUITY":
            continue
        try:
            symbol = normalize_symbol(item.get("symbol"))
        except PortfolioError:
            continue
        if symbol in seen:
            continue
        name = item.get("longname") or item.get("shortname") or symbol
        exchange = item.get("exchDisp") or item.get("exchange") or "Unknown exchange"
        if not isinstance(name, str) or not isinstance(exchange, str):
            continue
        results.append({"symbol": symbol, "name": name, "exchange": exchange})
        seen.add(symbol)
    comparison = search_text(query)
    if comparison:
        for result in results:
            if search_rank(result, comparison) == 4:
                result["matchedQuery"] = matched_word(result, comparison)
        # Python's stable sort preserves Yahoo's order when relevance is equal.
        results.sort(key=lambda result: search_rank(result, comparison))
    return results[:8]


def fetch_search_response(query, fuzzy, deadline):
    parameters = urlencode({"q": query, "quotesCount": 25, "newsCount": 0,
                            "enableFuzzyQuery": str(fuzzy).lower()})
    for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        request = Request(f"https://{host}/v1/finance/search?{parameters}",
                          headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
        try:
            with urlopen(request, timeout=min(2, remaining)) as response:
                raw = json.load(response)
            if not isinstance(raw, dict) or not isinstance(raw.get("quotes"), list):
                raise MarketDataError("The search provider returned an incomplete response.")
            return raw
        except (HTTPError, URLError, TimeoutError, OSError, ValueError, MarketDataError):
            continue
    raise MarketDataError("Stock search is temporarily unavailable. Please try again shortly.")


def remember_search(query, results):
    with SEARCH_LOCK:
        key = query.casefold()
        SEARCH_CACHE[key] = (time.time(), [dict(result) for result in results])
        SEARCH_CACHE.move_to_end(key)
        while len(SEARCH_CACHE) > 64:
            SEARCH_CACHE.popitem(last=False)


def corrected_search_results(query, direct, deadline):
    variants = swap_queries(query)
    corrected = []
    successful_probes = 0
    with ThreadPoolExecutor(max_workers=3) as pool:
        for offset in range(0, len(variants), 3):
            if time.monotonic() >= deadline:
                break
            batch = variants[offset:offset + 3]
            pending = [pool.submit(fetch_search_response, variant, False, deadline) for variant in batch]
            for variant, future in zip(batch, pending):
                try:
                    raw = future.result(timeout=max(0, deadline - time.monotonic()))
                    matches = normalize_search(raw, variant)
                    successful_probes += 1
                except (MarketDataError, TimeoutError):
                    continue
                if matches:
                    # Cache the literal lookup separately before attaching the
                    # original typo's label. Correctly typed queries stay clean.
                    remember_search(variant, matches)
                    # A literal provider lookup also recognizes real aliases:
                    # "Google" legitimately returns canonical "Alphabet Inc.".
                    confident = [result for result in matches if search_rank(result, search_text(variant)) <= 3]
                    same_company = [result for result in matches
                                    if search_text(result["name"]) == search_text(matches[0]["name"])]
                    for result in confident or same_company:
                        corrected.append((search_rank(result, search_text(variant)),
                                          {**result, "matchedQuery": variant}))
            if corrected:
                break
    if not successful_probes and not direct and variants:
        raise MarketDataError("Stock search could not verify similar matches. Please try again.")
    corrected.sort(key=lambda item: item[0])
    # Once a correction is verified, unrelated original fuzzy hits only add
    # noise. Keep convincing direct matches first, including any exact ticker.
    retained = [result for result in direct if search_rank(result, search_text(query)) <= 4] if corrected else direct
    merged = []
    seen = set()
    for result in [*retained, *[item[1] for item in corrected]]:
        if result["symbol"] not in seen:
            merged.append(result)
            seen.add(result["symbol"])
    return merged[:8]


def search_stocks(query):
    query = query.strip() if isinstance(query, str) else ""
    if not 1 <= len(query) <= 80 or any(ord(character) < 32 for character in query):
        raise PortfolioError("Enter a stock name or symbol between 1 and 80 characters.")
    key = query.casefold()
    with SEARCH_LOCK:
        cached = SEARCH_CACHE.get(key)
        if cached and time.time() - cached[0] < 60:
            SEARCH_CACHE.move_to_end(key)
            return [dict(result) for result in cached[1]]
    # One deadline covers the original request and every correction batch.
    deadline = time.monotonic() + 6
    results = normalize_search(fetch_search_response(query, True, deadline), query)
    if not any(search_rank(result, search_text(query)) <= 4 for result in results):
        results = corrected_search_results(query, results, deadline)
    remember_search(query, results)
    return results


def open_cache(database):
    database = Path(database)
    database.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database, timeout=5)
    connection.execute(
        "CREATE TABLE IF NOT EXISTS market_cache ("
        "symbol TEXT NOT NULL, period TEXT NOT NULL, payload TEXT NOT NULL, "
        "fetched_at INTEGER NOT NULL, PRIMARY KEY (symbol, period))"
    )
    return connection


def valid_cached_chart(payload, symbol, period, fetched_at):
    """Discard damaged or outdated cache formats before returning them to the UI."""
    if not isinstance(payload, dict) or payload.get("symbol") != symbol or payload.get("range") != period:
        return False
    try:
        for field in ("price", "marketTime", "fetchedAt"):
            if finite_number(payload.get(field)) is None:
                return False
        if payload["fetchedAt"] != fetched_at or finite_number(fetched_at) is None:
            return False
        for field in ("currency", "timezone", "name"):
            if not isinstance(payload.get(field), str) or not payload[field].strip():
                return False
        points = payload.get("points")
        if not isinstance(points, list) or len(points) < 2:
            return False
        previous_time = -math.inf
        for point in points:
            if not isinstance(point, dict):
                return False
            timestamp = finite_number(point.get("time"))
            if timestamp is None or timestamp <= previous_time or finite_number(point.get("close")) is None:
                return False
            previous_time = timestamp
        return True
    except (TypeError, OverflowError):
        return False


def get_chart(symbol, period, database=DATABASE, require_identity=False):
    """Reuse a fresh response, or keep an explicitly marked stale one on failure."""
    symbol = normalize_symbol(symbol)
    if period not in INTERVALS:
        raise PortfolioError("Choose a supported chart range.")
    with FETCH_LOCKS[hash((symbol, period)) % len(FETCH_LOCKS)]:
        with closing(open_cache(database)) as connection:
            row = connection.execute(
                "SELECT payload, fetched_at FROM market_cache WHERE symbol = ? AND period = ?",
                (symbol, period),
            ).fetchone()
            cached = None
            if row:
                try:
                    cached = json.loads(row[0])
                    if not valid_cached_chart(cached, symbol, period, row[1]):
                        cached = None
                    elif require_identity and not cached.get("instrumentType"):
                        cached = None
                except (ValueError, TypeError):
                    pass
            lifetime = 60 if period == "1d" else 300
            if cached and 0 <= time.time() - row[1] < lifetime:
                return {**cached, "cached": True, "stale": False}

            try:
                payload = fetch_market_data(symbol, period)
            except MarketDataError:
                if cached:
                    return {**cached, "cached": True, "stale": True}
                raise

            connection.execute(
                "INSERT INTO market_cache (symbol, period, payload, fetched_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(symbol, period) DO UPDATE SET payload = excluded.payload, "
                "fetched_at = excluded.fetched_at",
                (symbol, period, json.dumps(payload, allow_nan=False), payload["fetchedAt"]),
            )
            connection.commit()
            return {**payload, "cached": False, "stale": False}


class AssetTrackerServer(ThreadingHTTPServer):
    public_origin = None
    # Windows otherwise allows two HTTP servers to bind the same port.
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def server_close(self):
        for service in getattr(self, "ai_services", {}).values():
            service.close()
        super().server_close()


class AssetTrackerHandler(BaseHTTPRequestHandler):
    def log_request(self, code="-", size="-"):
        # A mistaken query string on the key endpoint must not reach the console.
        if getattr(self, "path", "").partition("?")[0] == "/api/settings/claude":
            self.log_message('"%s /api/settings/claude" %s %s', self.command, code, size)
        else:
            super().log_request(code, size)

    def send_body(self, status, content_type, body, headers=None):
        if status >= 400:
            self.discard_rejected_body()
        self.send_response(status)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if content_type == "text/html":
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", "script-src 'self'; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def discard_rejected_body(self):
        # Unread POST bytes can reset a Windows socket before its HTTP error arrives.
        if self.command not in {"POST", "PUT", "DELETE"}:
            return
        try:
            remaining = int(self.headers.get("Content-Length", "0")) - getattr(self, "body_bytes_read", 0)
        except ValueError:
            return
        if remaining <= 0:
            return
        timeout = self.connection.gettimeout()
        try:
            # Keep malformed or oversized clients from making the rejection block.
            self.connection.settimeout(.2)
            self.rfile.read(min(remaining, 65536))
        except OSError:
            pass
        finally:
            self.connection.settimeout(timeout)

    def read_body(self, length):
        body = self.rfile.read(length)
        self.body_bytes_read = len(body)
        return body

    def send_json(self, status, payload, headers=None):
        self.send_body(status, "application/json", json.dumps(payload, allow_nan=False).encode("utf-8"), headers)

    def account_store(self):
        with ACCOUNT_STORE_LOCK:
            if not hasattr(self.server, "account_store"):
                self.server.account_store = AccountStore(getattr(self.server, "database", DATABASE),
                                                        import_legacy=not self.public_origin)
        return self.server.account_store

    @property
    def public_origin(self):
        return getattr(self.server, "public_origin", None)

    def session_cookie_name(self):
        if self.public_origin:
            return "__Host-asset_tracker_session"
        return f"asset_tracker_session_{self.server.server_port}"

    def session_token(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
            value = cookie.get(self.session_cookie_name())
            return value.value if value else ""
        except CookieError:
            return ""

    def current_user(self):
        if not hasattr(self, "request_user"):
            self.request_user = self.account_store().authenticate(self.session_token())
        return self.request_user

    def private_database(self):
        user = self.current_user()
        if user is None:
            raise AccountError("Please log in to use your portfolio.", status=401)
        return self.account_store().database_for(user["id"])

    def require_login(self):
        try:
            self.check_request_origin()
            self.private_database()
            return True
        except (AccountError, PortfolioError) as error:
            self.send_json(error.status, {"error": str(error)})
        except (sqlite3.Error, OSError):
            self.send_json(500, {"error": "The account database could not be accessed."})
        return False

    def cookie_header(self, token="", max_age=7 * 86400):
        cookie = SimpleCookie()
        cookie[self.session_cookie_name()] = token
        item = cookie[self.session_cookie_name()]
        item["path"] = "/"
        item["httponly"] = True
        item["samesite"] = "Strict"
        item["max-age"] = max_age
        if self.public_origin:
            item["secure"] = True
        return item.OutputString()

    def serve_auth(self, method, request):
        try:
            self.check_request_origin()
            if request.query:
                raise AccountError("Authentication endpoints take no query parameters.")
            store = self.account_store()
            if method == "GET" and request.path == "/api/auth/session":
                self.send_json(200, {"user": self.current_user(),
                                     "needsSetup": not self.public_origin and store.needs_setup()})
                return
            payload = self.read_json(limit=8192)
            if request.path == "/api/auth/logout":
                if payload:
                    raise AccountError("Logout takes an empty JSON object.")
                store.logout(self.session_token())
                self.send_json(200, {"user": None}, {"Set-Cookie": self.cookie_header(max_age=0)})
                return
            if set(payload) != {"username", "password"}:
                raise AccountError("Provide a username and password.")
            if request.path == "/api/auth/register":
                result = store.register(payload["username"], payload["password"])
                status = 201
            else:
                result = store.login(payload["username"], payload["password"])
                status = 200
            self.send_json(status, {"user": result["user"], "importedLegacy": result.get("importedLegacy", False)},
                           {"Set-Cookie": self.cookie_header(result["token"])})
        except (AccountError, PortfolioError) as error:
            self.send_json(error.status, {"error": str(error)})
        except (sqlite3.Error, OSError):
            self.send_json(500, {"error": "The account could not be accessed. Please try again."})

    def do_GET(self):
        request = urlsplit(self.path)
        if request.path == "/api/auth/session":
            self.serve_auth("GET", request)
            return
        if request.path.startswith("/api/") and request.path != "/api/health" and not self.require_login():
            return
        if request.path == "/api/health":
            self.send_json(200, {"app": "asset-tracker", "build": getattr(self.server, "build", CODE_BUILD)})
        elif request.path == "/api/chart":
            self.serve_chart(request.query)
        elif request.path == "/api/search":
            self.serve_search(request.query)
        elif request.path == "/api/positions":
            try:
                database = self.private_database()
                self.send_json(200, {"positions": list_positions(database)})
            except (sqlite3.Error, OSError):
                self.send_json(500, {"error": "The portfolio database could not be accessed."})
        elif request.path in {"/api/analyses", "/api/chat"}:
            self.serve_ai("GET", request)
        elif request.path == "/api/settings/claude":
            self.serve_claude_settings("GET", request)
        elif request.path == "/api/sales":
            try:
                if request.query:
                    raise PortfolioError("Sale history takes no query parameters.")
                self.send_json(200, {"sales": list_sales(self.private_database())})
            except PortfolioError as error:
                self.send_json(error.status, {"error": str(error)})
            except (sqlite3.Error, OSError):
                self.send_json(500, {"error": "The sale history could not be accessed."})
        elif request.path in STATIC_FILES:
            filename, content_type = STATIC_FILES[request.path]
            try:
                self.send_body(200, content_type, (ROOT / filename).read_bytes())
            except FileNotFoundError:
                self.send_json(404, {"error": "Page not found."})
        else:
            # Only the public frontend files are served. The database stays private.
            self.send_json(404, {"error": "Page not found."})

    def serve_chart(self, query):
        parameters = parse_qs(query, keep_blank_values=True)
        if set(parameters) - {"symbol", "range"} or any(len(values) != 1 for values in parameters.values()):
            self.send_json(400, {"error": "Use one symbol and one range parameter."})
            return
        try:
            symbol = normalize_symbol(parameters.get("symbol", ["AAPL"])[0])
        except PortfolioError as error:
            self.send_json(error.status, {"error": str(error)})
            return
        period = parameters.get("range", ["1mo"])[0]
        if period not in INTERVALS:
            self.send_json(400, {"error": "Choose a supported stock and chart range."})
            return
        try:
            database = getattr(self.server, "database", DATABASE)
            self.send_json(200, get_chart(symbol, period, database=database))
        except MarketDataError as error:
            self.send_json(502, {"error": str(error)})
        except (sqlite3.Error, OSError):
            self.send_json(500, {"error": "The local market cache could not be accessed."})

    def serve_search(self, query):
        parameters = parse_qs(query, keep_blank_values=True)
        if set(parameters) != {"q"} or len(parameters["q"]) != 1:
            self.send_json(400, {"error": "Provide one stock search query using q."})
            return
        try:
            self.send_json(200, {"results": search_stocks(parameters["q"][0])})
        except PortfolioError as error:
            self.send_json(error.status, {"error": str(error)})
        except MarketDataError as error:
            self.send_json(502, {"error": str(error)})

    def serve_shutdown(self):
        token = getattr(self.server, "shutdown_token", None)
        supplied = self.headers.get(SHUTDOWN_HEADER, "")
        if self.public_origin or not token or not hmac.compare_digest(supplied.encode(), token.encode()):
            self.send_json(404, {"error": "Page not found."})
            return
        self.send_json(200, {"stopping": True})
        # shutdown() waits for serve_forever, so it must run outside this request thread.
        threading.Thread(target=self.server.shutdown, daemon=True).start()

    def do_POST(self):
        request = urlsplit(self.path)
        if request.path == "/api/shutdown":
            self.serve_shutdown()
            return
        if request.path in {"/api/auth/register", "/api/auth/login", "/api/auth/logout"}:
            self.serve_auth("POST", request)
            return
        if request.path.startswith("/api/") and not self.require_login():
            return
        if request.path == "/api/settings/claude":
            self.serve_claude_settings("POST", request)
            return
        if request.path in {"/api/analyses", "/api/chat"}:
            self.serve_ai("POST", request)
            return
        if request.path == "/api/sales":
            try:
                self.check_request_origin()
                if request.query:
                    raise PortfolioError("Send sale details in the JSON body.")
                result = record_sale(self.read_json(limit=8192), self.private_database())
                self.send_json(201, result)
            except PortfolioError as error:
                self.send_json(error.status, {"error": str(error)})
            except (sqlite3.Error, OSError):
                self.send_json(500, {"error": "The sale could not be recorded. Please retry with the same request ID."})
            return
        if request.path != "/api/positions":
            self.send_json(404, {"error": "Page not found."})
            return
        if self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
            self.send_json(415, {"error": "Send the position as application/json."})
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self.send_json(400, {"error": "A valid Content-Length header is required."})
            return
        if not 0 < length <= 8192:
            self.send_json(413 if length > 8192 else 400, {"error": "The position request must be between 1 and 8192 bytes."})
            return
        try:
            self.connection.settimeout(10)
            payload = json.loads(self.read_body(length).decode("utf-8"))
            position = validate_position(payload)
            database = self.private_database()
            chart = get_chart(position["symbol"], "1mo", database=getattr(self.server, "database", DATABASE), require_identity=True)
            result = add_position(position, chart, database)
            self.send_json(201, {"position": result})
        except PortfolioError as error:
            self.send_json(error.status, {"error": str(error)})
        except (ValueError, UnicodeDecodeError):
            self.send_json(400, {"error": "Send a valid JSON position."})
        except MarketDataError as error:
            self.send_json(502, {"error": str(error)})
        except (sqlite3.Error, OSError):
            self.send_json(500, {"error": "The portfolio could not be saved. Please try again."})

    def claude_settings(self):
        with AI_SERVICE_LOCK:
            if not hasattr(self.server, "claude_settings"):
                self.server.claude_settings = ClaudeSettings()
            return self.server.claude_settings

    def serve_claude_settings(self, method, request):
        try:
            self.check_request_origin()
            user = self.current_user()
            if user is None:
                raise AccountError("Please log in to manage Claude settings.", 401)
            if request.query:
                raise PortfolioError("Claude settings take no query parameters.")
            can_manage = not self.public_origin and self.account_store().is_owner(user["id"])
            if method == "GET":
                self.send_json(200, {"canManage": can_manage})
                return
            if not can_manage:
                if self.public_origin:
                    raise AccountError("Claude keys for this site are managed by its host.", 403)
                raise AccountError("Only the first account can update this installation's Claude key.", 403)
            payload = self.read_json(limit=8192)
            if set(payload) != {"apiKey"} or not isinstance(payload["apiKey"], str):
                raise PortfolioError("Provide the Anthropic API key in the apiKey field.")
            api_key = payload["apiKey"]
            if not 1 <= len(api_key) <= 1024 or any(not 33 <= ord(character) <= 126 for character in api_key):
                raise PortfolioError("Enter a valid Anthropic API key without spaces or line breaks.")
            settings = self.claude_settings()
            if not settings.update_lock.acquire(blocking=False):
                raise PortfolioError("Another Claude key check is running. Please wait and try again.", 409)
            try:
                # This also protects injected verifiers from accidentally sending
                # a browser-entered secret through backend authentication overrides.
                ai_provider.check_web_key_environment()
                verifier = getattr(self.server, "claude_key_verifier", None) or ai_provider.verify_web_key
                verifier(api_key)
                # Network checks never hold the AI service lock. Publish only a
                # successful key, refreshing old and future account providers together.
                with AI_SERVICE_LOCK:
                    providers = [getattr(self.server, "analysis_provider", None),
                                 getattr(self.server, "chat_provider", None)]
                    for service in getattr(self.server, "ai_services", {}).values():
                        providers.extend((service.analysis_provider, service.chat_provider))
                    for provider in providers:
                        if isinstance(provider, ClaudeProvider):
                            provider.api_key = api_key
                    settings.api_key = api_key
            finally:
                settings.update_lock.release()
            self.send_json(200, {"updated": True})
        except (AccountError, PortfolioError) as error:
            self.send_json(error.status, {"error": str(error)})
        except ai_provider.WebKeyError as error:
            self.send_json(error.status, {"error": str(error)})
        except Exception:
            # Unknown SDK or verifier exceptions may contain credentials. Never
            # return their text, headers or upstream bodies to the browser or logs.
            self.send_json(502, {"error": "The Claude key could not be verified. Check your connection and Anthropic API account, then try again."})

    def ai_service(self):
        # Private AI histories use the account's database. Pricing and limits stay shared.
        user = self.current_user()
        database = self.private_database()
        settings = self.claude_settings()
        with AI_SERVICE_LOCK:
            if not hasattr(self.server, "ai_services"):
                self.server.ai_services = {}
            if user["id"] not in self.server.ai_services:
                cache_database = getattr(self.server, "database", DATABASE)
                if not hasattr(self.server, "shared_ai_budget"):
                    self.server.shared_ai_budget = BudgetLedger(cache_database)
                    self.server.ai_gate = threading.BoundedSemaphore(2)
                budget = self.server.shared_ai_budget
                analysis = getattr(self.server, "analysis_provider", None) or ClaudeProvider(
                    api_key=settings.api_key, purpose="analysis", budget=budget, hosted=bool(self.public_origin))
                chat = getattr(self.server, "chat_provider", None) or ClaudeProvider(
                    api_key=settings.api_key, purpose="chat", budget=budget, hosted=bool(self.public_origin))
                get_market = getattr(self.server, "ai_chart_provider", None) or (
                    lambda symbol, period: get_chart(symbol, period, database=cache_database))
                self.server.ai_services[user["id"]] = AIService(
                    database, get_market, analysis_provider=analysis,
                    chat_provider=chat, budget=budget, provider_gate=self.server.ai_gate)
        return self.server.ai_services[user["id"]]

    def check_request_origin(self):
        """Validate browser API requests against the operator's configured address."""
        public = self.public_origin
        if public:
            hosts = {urlsplit(public).netloc}
            origins = {public}
        else:
            port = self.server.server_port
            hosts = {f"localhost:{port}", f"127.0.0.1:{port}"}
            origins = {f"http://{host}" for host in hosts}
        host_headers = self.headers.get_all("Host", [])
        if len(host_headers) != 1 or host_headers[0].lower() not in hosts:
            message = "Use this site's configured address." if public else "Use this service through its localhost address."
            raise PortfolioError(message, status=403)
        # A browser sends Origin on same-origin writes. Proxies must preserve the
        # original Host; arbitrary forwarded headers cannot authorize an origin.
        origin_headers = self.headers.get_all("Origin", [])
        if origin_headers:
            if len(origin_headers) == 1 and origin_headers[0] in origins:
                return
            raise PortfolioError("This request must come from Asset Tracker.", status=403)
        if public and self.command in {"POST", "PUT", "DELETE"}:
            raise PortfolioError("This request must come from Asset Tracker.", status=403)

    def read_json(self, limit=32768):
        if self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
            raise PortfolioError("Send the request as application/json.", status=415)
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError as error:
            raise PortfolioError("A valid Content-Length header is required.") from error
        if not 0 < length <= limit:
            raise PortfolioError(f"The request must be between 1 and {limit} bytes.", status=413 if length > limit else 400)
        try:
            self.connection.settimeout(10)
            payload = json.loads(self.read_body(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError, OSError) as error:
            raise PortfolioError("Send a valid JSON request.") from error
        if not isinstance(payload, dict):
            raise PortfolioError("Send a JSON object.")
        return payload

    def serve_ai(self, method, request):
        try:
            self.check_request_origin()
            parameters = parse_qs(request.query, keep_blank_values=True)
            if any(len(values) != 1 for values in parameters.values()):
                raise PortfolioError("Use each query parameter only once.")
            if method == "GET" and request.path == "/api/chat":
                if set(parameters) - {"scope", "symbol"} or "scope" not in parameters:
                    raise PortfolioError("Choose a chat scope and, for a stock, its symbol.")
                result = self.ai_service().get_chat(parameters["scope"][0], parameters.get("symbol", [None])[0])
            elif method == "GET":
                if parameters:
                    raise PortfolioError("The analysis list takes no query parameters.")
                result = self.ai_service().get_analyses()
            else:
                if request.query:
                    raise PortfolioError("Send AI request options in the JSON body.")
                payload = self.read_json()
                if request.path == "/api/analyses":
                    if set(payload) - {"symbols", "retry"} or not isinstance(payload.get("retry", False), bool):
                        raise PortfolioError("Provide optional symbols and a boolean retry flag.")
                    result = self.ai_service().ensure_analyses(payload.get("symbols"), payload.get("retry", False))
                else:
                    result = self.ai_service().send_chat(payload)
            self.send_json(200 if method == "GET" else 202, result)
        except (PortfolioError, AIError) as error:
            self.send_json(error.status, {"error": str(error)})
        except (sqlite3.Error, OSError):
            self.send_json(500, {"error": "The AI workspace could not be accessed. Please try again."})

    def do_PUT(self):
        request = urlsplit(self.path)
        if request.path.startswith("/api/") and not self.require_login():
            return
        position_match = re.fullmatch(r"/api/positions/([^/]+)", request.path)
        if position_match:
            self.serve_position_change("PUT", request, unquote(position_match[1]))
            return
        match = re.fullmatch(r"/api/positions/([^/]+)/goal", request.path)
        if not match:
            self.send_json(404, {"error": "Page not found."})
            return
        try:
            self.check_request_origin()
            if request.query:
                raise PortfolioError("The goal endpoint takes no query parameters.")
            payload = self.read_json(limit=8192)
            if set(payload) != {"investmentGoal"}:
                raise PortfolioError("Provide an investmentGoal field.")
            database = self.private_database()
            position = update_goal(unquote(match[1]), payload["investmentGoal"], database)
            self.ai_service().ensure_analyses([position["symbol"]])
            self.send_json(200, {"position": position})
        except (PortfolioError, AIError) as error:
            self.send_json(error.status, {"error": str(error)})
        except (sqlite3.Error, OSError):
            self.send_json(500, {"error": "The investment goal could not be saved. Please try again."})


    def do_DELETE(self):
        request = urlsplit(self.path)
        if request.path.startswith("/api/") and not self.require_login():
            return
        match = re.fullmatch(r"/api/positions/([^/]+)", request.path)
        if not match:
            self.send_json(404, {"error": "Page not found."})
            return
        self.serve_position_change("DELETE", request, unquote(match[1]))

    def serve_position_change(self, method, request, symbol):
        try:
            self.check_request_origin()
            if request.query:
                raise PortfolioError("Send the position revision and correction in the JSON body.")
            payload = self.read_json(limit=8192)
            database = self.private_database()
            if method == "PUT":
                self.send_json(200, {"position": update_position(symbol, payload, database)})
            else:
                self.send_json(200, {"removed": remove_position(symbol, payload, database)})
        except PortfolioError as error:
            self.send_json(error.status, {"error": str(error)})
        except (sqlite3.Error, OSError):
            self.send_json(500, {"error": "The position could not be changed. Reload your portfolio and try again."})


def running_tracker(port):
    """Return the health reply of an Asset Tracker on this port, or None for anything else."""
    try:
        with urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1) as response:
            reply = json.load(response)
            return reply if reply.get("app") == "asset-tracker" else None
    except (OSError, ValueError, AttributeError):
        return None


def tracker_is_running(port):
    """Recognize our server before reusing a port that could belong to another app."""
    return running_tracker(port) is not None


def stop_outdated_tracker(port):
    """Ask an older local server to stop, using the token only it and this user can read."""
    try:
        token = shutdown_token_path(port).read_text(encoding="utf-8").strip()
    except OSError:
        return False
    request = Request(f"http://127.0.0.1:{port}/api/shutdown", data=b"", method="POST",
                      headers={SHUTDOWN_HEADER: token})
    try:
        with urlopen(request, timeout=3):
            pass
    except (OSError, ValueError):
        return False
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if not tracker_is_running(port):
            return True
        time.sleep(.2)
    return False


def hosted_settings():
    """Use one public HTTPS address behind the server's reverse proxy."""
    origin = os.environ.get("ASSET_TRACKER_PUBLIC_ORIGIN")
    if not origin:
        raise ValueError("Set ASSET_TRACKER_PUBLIC_ORIGIN to the site's public HTTPS address.")
    parts = urlsplit(origin)
    hostname = parts.hostname or ""
    dns_label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    if (parts.scheme != "https" or "." not in hostname or len(hostname) > 253
            or not all(re.fullmatch(dns_label, label) for label in hostname.split("."))
            or any(character in origin for character in "@?#\\") or any(character.isspace() for character in origin)
            or parts.path not in ("", "/") or parts.netloc.endswith(":")):
        raise ValueError("Set ASSET_TRACKER_PUBLIC_ORIGIN to an HTTPS origin such as https://tracker.example.com.")
    port = parts.port
    if port == 0:
        raise ValueError("The public HTTPS port must be between 1 and 65535.")
    origin = "https://" + hostname + (f":{port}" if port and port != 443 else "")

    volume = os.environ.get("ASSET_TRACKER_DATA_DIR")
    if not volume or not Path(volume).is_absolute():
        raise ValueError("Set ASSET_TRACKER_DATA_DIR to an absolute directory for hosted account data.")
    directory = Path(volume).resolve()
    if directory == ROOT or directory.is_relative_to(DATABASE.parent.resolve()):
        raise ValueError("Use a separate data directory for the hosted site.")
    directory.mkdir(parents=True, exist_ok=True)
    return origin, directory / "market_cache.sqlite3"


def main():
    parser = argparse.ArgumentParser(description="Run Asset Tracker.")
    parser.add_argument("--port", type=int)
    parser.add_argument("--hosted", action="store_true", help="Serve a separate installation behind an HTTPS proxy.")
    parser.add_argument("--open", action="store_true", dest="open_browser",
                        help="Open the page in your default browser; reuse a running Asset Tracker.")
    parser.add_argument("--no-browser", action="store_true",
                        help="With --open: reuse or replace a running server, but leave the browser alone "
                             "(used by the assettracker:// start button, whose page switches over by itself).")
    arguments = parser.parse_args()
    if arguments.hosted and arguments.open_browser:
        parser.error("--open is for the local server.")
    if arguments.no_browser and not arguments.open_browser:
        parser.error("--no-browser is used together with --open.")
    show_page = arguments.open_browser and not arguments.no_browser
    port = arguments.port
    public_origin = None
    database = DATABASE
    try:
        if arguments.hosted:
            public_origin, database = hosted_settings()
            if port is None:
                port = int(os.environ.get("PORT", "8000"))
        if port is None:
            port = 8000
        if not 0 <= port <= 65535 or (arguments.hosted and port == 0):
            raise ValueError("Choose a valid listening port.")
    except (OSError, ValueError) as error:
        parser.exit(1, f"Unable to start Asset Tracker: {error}\n")
    url = public_origin or f"http://localhost:{port}"
    running = running_tracker(port) if arguments.open_browser else None
    if running and running.get("build") == CODE_BUILD:
        print(f"Asset Tracker is already running at {url}", flush=True)
        if show_page:
            webbrowser.open(url)
        return
    if running:
        # The running server loaded older code. Replace it so new files and routes work.
        print("An older version of Asset Tracker is running. Restarting it…", flush=True)
        if not stop_outdated_tracker(port):
            parser.exit(1, "An older Asset Tracker is still running and could not be stopped automatically.\n"
                           "Close its window (or press Ctrl+C in it), then start Asset Tracker again.\n")
    try:
        # A reverse proxy on the same machine handles public HTTPS.
        server = AssetTrackerServer(("127.0.0.1", port), AssetTrackerHandler)
        server.database = database
        server.public_origin = public_origin
    except (OSError, OverflowError) as error:
        parser.exit(1, f"Unable to start Asset Tracker: {error}\n")
    if port == 0:
        url = f"http://localhost:{server.server_port}"
    token_path = None
    if not public_origin:
        server.shutdown_token = secrets.token_urlsafe(32)
        token_path = shutdown_token_path(server.server_port)
        try:
            token_path.parent.mkdir(parents=True, exist_ok=True)
            token_path.write_text(server.shutdown_token, encoding="utf-8")
        except OSError:
            token_path = None
    print(f"Asset Tracker is running at {url}", flush=True)
    print("Press Ctrl+C to stop.", flush=True)
    try:
        if show_page:
            webbrowser.open(url)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        if token_path:
            try:
                if token_path.read_text(encoding="utf-8") == server.shutdown_token:
                    token_path.unlink()
            except OSError:
                pass


if __name__ == "__main__":
    main()
