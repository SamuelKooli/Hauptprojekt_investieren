"""Persist a conservative local USD budget before sending requests to Claude.

This is an estimated spending guard, not Anthropic's billing authority. Web-tool
input sizes, price changes and an already-running request can make the final bill
differ. Set the account/workspace spend limit in the Claude Console as well.
"""

from contextlib import closing
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR
import json
import os
from pathlib import Path
import sqlite3
import time
import uuid
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


UNSET = object()
MICROS_PER_USD = Decimal("1000000")
MAX_INTEGER = 2 ** 63 - 1
# USD per million tokens, checked against Anthropic's December 2026 list prices.
# Haiku deliberately uses its higher context price even for smaller requests.
MODEL_RATES = {
    "claude-haiku-5-5": (Decimal("0.50"), Decimal("2.50")),
    "claude-sonnet-5-5": (Decimal("2.00"), Decimal("10.00")),
}
SEARCH_MICROS = 10000  # $0.01 per successful web search.
RESEARCH_TOKEN_ALLOWANCE = 24000


class BudgetError(Exception):
    def __init__(self, message, status=429):
        super().__init__(message)
        self.status = status


def _limit_micros(value):
    """An empty setting disables one period; zero intentionally blocks all use."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError()
    try:
        text = str(value).strip()
        if not text:
            return None
        if len(text) > 100:
            raise ValueError()
        number = Decimal(text)
        if not number.is_finite() or number < 0 or number > Decimal(MAX_INTEGER) / MICROS_PER_USD:
            raise ValueError()
        micros = int((number * MICROS_PER_USD).to_integral_value(rounding=ROUND_FLOOR))
        if micros > MAX_INTEGER:
            raise ValueError()
        return micros
    except (InvalidOperation, OverflowError, TypeError):
        raise ValueError() from None


def _usd(micros):
    return float(Decimal(micros) / MICROS_PER_USD) if micros is not None else None


def _token_count(value):
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 10 ** 12:
        raise ValueError()
    return value


class BudgetLedger:
    def __init__(self, database, daily_limit=UNSET, monthly_limit=UNSET, clock=time.time):
        self.database = Path(database)
        self.clock = clock
        self.error = None
        self.daily_limit = None
        self.monthly_limit = None
        try:
            daily = os.environ.get("AI_DAILY_BUDGET_USD", "1.00") if daily_limit is UNSET else daily_limit
            monthly = os.environ.get("AI_MONTHLY_BUDGET_USD", "10.00") if monthly_limit is UNSET else monthly_limit
            self.daily_limit = _limit_micros(daily)
            self.monthly_limit = _limit_micros(monthly)
            if self.daily_limit is None and self.monthly_limit is None:
                raise ValueError()
        except ValueError:
            self.error = "AI budget settings are invalid. Use non-negative USD limits and keep at least one limit enabled."
        try:
            self.timezone = ZoneInfo("Europe/Zurich")
        except ZoneInfoNotFoundError:
            self.timezone = None
            self.error = "Install the project dependencies to load Zurich time-zone data for the AI budget."
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection, connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS ai_usage_ledger (
                    ticket TEXT PRIMARY KEY, model TEXT NOT NULL,
                    day TEXT NOT NULL, month TEXT NOT NULL, status TEXT NOT NULL,
                    reserved_microusd INTEGER NOT NULL, charged_microusd INTEGER,
                    created_at REAL NOT NULL, updated_at REAL NOT NULL
                )
            """)
            connection.execute("CREATE INDEX IF NOT EXISTS ai_usage_day ON ai_usage_ledger(day)")
            connection.execute("CREATE INDEX IF NOT EXISTS ai_usage_month ON ai_usage_ledger(month)")
        # Pending records deliberately survive restart. A disconnected request can
        # still be billed, so restarting the app must never release its allowance.

    def _connect(self):
        connection = sqlite3.connect(self.database, timeout=5)
        connection.row_factory = sqlite3.Row
        return connection

    def _periods(self):
        if self.timezone is None:
            raise BudgetError(self.error, 503)
        day = datetime.fromtimestamp(self.clock(), self.timezone).date().isoformat()
        return day, day[:7]

    def _assert_configured(self):
        if self.error:
            raise BudgetError(self.error, 503)

    @staticmethod
    def _totals(connection, column, period):
        # column is always the internal literal "day" or "month".
        row = connection.execute(
            f"SELECT COALESCE(SUM(CASE WHEN status = 'reserved' THEN 0 ELSE charged_microusd END), 0) AS spent, "
            f"COALESCE(SUM(CASE WHEN status = 'reserved' THEN reserved_microusd ELSE 0 END), 0) AS reserved "
            f"FROM ai_usage_ledger WHERE {column} = ?", (period,),
        ).fetchone()
        return row["spent"], row["reserved"]

    @staticmethod
    def _summary(limit, spent, reserved):
        return {"limit": _usd(limit), "spent": _usd(spent), "reserved": _usd(reserved),
                "remaining": _usd(max(0, limit - spent - reserved)) if limit is not None else None}

    def status(self):
        if self.timezone is None:
            daily = self._summary(self.daily_limit, 0, 0)
            monthly = self._summary(self.monthly_limit, 0, 0)
            daily["remaining"] = monthly["remaining"] = None
        else:
            day, month = self._periods()
            with closing(self._connect()) as connection, connection:
                connection.execute("BEGIN")
                daily = self._summary(self.daily_limit, *self._totals(connection, "day", day))
                monthly = self._summary(self.monthly_limit, *self._totals(connection, "month", month))
        return {"currency": "USD", "estimated": True, "daily": daily, "monthly": monthly, "error": self.error}

    @staticmethod
    def _rates(model):
        if not isinstance(model, str) or model not in MODEL_RATES:
            raise BudgetError("No local budget price is configured for this model. Use a supported Haiku or Sonnet model.", 503)
        return MODEL_RATES[model]

    def _estimate(self, model, system, messages, max_tokens, max_searches):
        input_rate, output_rate = self._rates(model)
        try:
            output_tokens = _token_count(max_tokens)
            searches = _token_count(max_searches)
            encoded = json.dumps({"system": system, "messages": messages}, ensure_ascii=False,
                                 allow_nan=False).encode("utf-8")
        except (ValueError, TypeError, OverflowError):
            raise BudgetError("This AI request could not be estimated safely.", 400) from None
        # Bytes intentionally overestimate ordinary text tokens. Search contents
        # arrive later, so their fixed allowance remains an estimate, not a cap.
        input_tokens = len(encoded) + (RESEARCH_TOKEN_ALLOWANCE if searches else 0)
        cost = Decimal(input_tokens) * input_rate + Decimal(output_tokens) * output_rate + searches * SEARCH_MICROS
        micros = int(cost.to_integral_value(rounding=ROUND_CEILING))
        if micros > MAX_INTEGER:
            raise BudgetError("This AI request is too large for the local budget.")
        return micros

    def reserve(self, model, system, messages, max_tokens=4096, max_searches=3):
        self._assert_configured()
        amount = self._estimate(model, system, messages, max_tokens, max_searches)
        day, month = self._periods()
        ticket = str(uuid.uuid4())
        with closing(self._connect()) as connection, connection:
            # The check and insert share a database write lock, including across
            # different worker threads or local server processes.
            connection.execute("BEGIN IMMEDIATE")
            for name, period, limit in (("daily", day, self.daily_limit), ("monthly", month, self.monthly_limit)):
                if limit is None:
                    continue
                spent, reserved = self._totals(connection, "day" if name == "daily" else "month", period)
                if spent + reserved + amount > limit:
                    raise BudgetError(f"The local {name} AI budget has insufficient remaining allowance for this request. "
                                      "Wait for the next period or adjust the backend budget setting.")
            now = self.clock()
            connection.execute(
                "INSERT INTO ai_usage_ledger (ticket, model, day, month, status, reserved_microusd, "
                "charged_microusd, created_at, updated_at) VALUES (?, ?, ?, ?, 'reserved', ?, NULL, ?, ?)",
                (ticket, model, day, month, amount, now, now),
            )
        return ticket

    def _reported_cost(self, model, usage):
        """Use reported usage; keep the reservation when a cost cannot be derived."""
        input_rate, output_rate = self._rates(model)
        if not isinstance(usage, dict):
            return None
        try:
            inputs = _token_count(usage.get("input_tokens"))
            outputs = _token_count(usage.get("output_tokens"))
            cache_write = _token_count(usage.get("cache_creation_input_tokens") or 0)
            cache_read = _token_count(usage.get("cache_read_input_tokens") or 0)
            tools = usage.get("server_tool_use")
            if tools is not None and not isinstance(tools, dict):
                return None
            searches = _token_count(tools.get("web_search_requests", 0)) if tools else 0
            if usage.get("speed") not in (None, "standard") or usage.get("service_tier") not in (None, "standard", "batch"):
                return None
            # 2x covers a one-hour cache write; charging cache reads at the base
            # rate is conservative. Neither request uses premium fast mode.
            cost = Decimal(inputs + cache_write * 2 + cache_read) * input_rate + Decimal(outputs) * output_rate
            cost += searches * SEARCH_MICROS
            if usage.get("inference_geo") not in (None, "global"):
                cost *= Decimal("1.10")
            micros = int(cost.to_integral_value(rounding=ROUND_CEILING))
            return micros if micros <= MAX_INTEGER else None
        except (ValueError, TypeError, OverflowError):
            return None

    @staticmethod
    def _record(row):
        return {"ticket": row["ticket"], "model": row["model"], "status": row["status"],
                "reserved": _usd(row["reserved_microusd"]), "charged": _usd(row["charged_microusd"])}

    def settle(self, ticket, usage):
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM ai_usage_ledger WHERE ticket = ?", (ticket,)).fetchone()
            if row is None:
                raise BudgetError("This AI budget reservation could not be found.", 503)
            if row["status"] != "settled":
                charged = self._reported_cost(row["model"], usage)
                state = "settled" if charged is not None else "uncertain"
                if charged is None:
                    charged = row["reserved_microusd"]
                connection.execute("UPDATE ai_usage_ledger SET status = ?, charged_microusd = ?, updated_at = ? WHERE ticket = ?",
                                   (state, charged, self.clock(), ticket))
                row = connection.execute("SELECT * FROM ai_usage_ledger WHERE ticket = ?", (ticket,)).fetchone()
        return self._record(row)

    def fail(self, ticket):
        # A timeout/disconnect can still be billed. Do not refund an uncertain call.
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM ai_usage_ledger WHERE ticket = ?", (ticket,)).fetchone()
            if row is None:
                raise BudgetError("This AI budget reservation could not be found.", 503)
            if row["status"] == "reserved":
                connection.execute("UPDATE ai_usage_ledger SET status = 'uncertain', charged_microusd = reserved_microusd, "
                                   "updated_at = ? WHERE ticket = ?", (self.clock(), ticket))
                row = connection.execute("SELECT * FROM ai_usage_ledger WHERE ticket = ?", (ticket,)).fetchone()
        return self._record(row)
