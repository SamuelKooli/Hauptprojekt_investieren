"""Validate and store portfolio positions without rounding money through floats."""

from contextlib import closing
from decimal import Decimal, localcontext
from pathlib import Path
import re
import sqlite3
import time
import uuid


MAX_POSITIONS = 30
SYMBOL_PATTERN = re.compile(r"[A-Z0-9][A-Z0-9.\-]{0,29}", re.ASCII)
DECIMAL_PATTERN = re.compile(r"(?:[0-9]+(?:\.[0-9]{0,8})?|\.[0-9]{1,8})", re.ASCII)


class PortfolioError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def normalize_symbol(value):
    if not isinstance(value, str) or not value.isascii():
        raise PortfolioError("Enter a valid stock symbol.")
    symbol = value.strip().upper()
    if not SYMBOL_PATTERN.fullmatch(symbol):
        raise PortfolioError("Enter a stock symbol of up to 30 letters, numbers, dots or hyphens.")
    return symbol


def decimal_text(value):
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def parse_decimal(value, label, allow_zero=False):
    if not isinstance(value, str) or len(value) > 40 or not DECIMAL_PATTERN.fullmatch(value.strip()):
        raise PortfolioError(f"{label} must be a decimal number with up to 8 decimal places.")
    number = Decimal(value.strip())
    if number > Decimal("1000000000000") or (number == 0 and not allow_zero):
        minimum = "zero or greater" if allow_zero else "greater than zero"
        raise PortfolioError(f"{label} must be {minimum} and no more than 1,000,000,000,000.")
    return decimal_text(number)


def validate_position(payload):
    fields = {"symbol", "quantity", "averagePrice", "currency"}
    if not isinstance(payload, dict) or set(payload) != fields:
        raise PortfolioError("Provide a symbol, quantity, averagePrice and purchase currency.")
    currency = payload["currency"]
    if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency, re.ASCII):
        raise PortfolioError("Use a three-letter uppercase purchase currency, such as USD or CHF.")
    return {
        "symbol": normalize_symbol(payload["symbol"]),
        "quantity": parse_decimal(payload["quantity"], "Quantity"),
        "averagePrice": parse_decimal(payload["averagePrice"], "Average purchase price", allow_zero=True),
        "currency": currency,
    }


def validate_revision(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value, re.ASCII):
        raise PortfolioError("Reload your portfolio and provide its current position revision.")
    return value


def open_positions(database):
    database = Path(database)
    database.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database, timeout=5)
    connection.row_factory = sqlite3.Row
    connection.execute(
        "CREATE TABLE IF NOT EXISTS positions ("
        "symbol TEXT PRIMARY KEY, name TEXT NOT NULL, exchange TEXT NOT NULL, "
        "quantity TEXT NOT NULL, average_price TEXT NOT NULL, currency TEXT NOT NULL, "
        "created_at INTEGER NOT NULL, investment_goal TEXT NOT NULL DEFAULT '', "
        "goal_version INTEGER NOT NULL DEFAULT 0, revision TEXT NOT NULL DEFAULT '')"
    )
    # Upgrade existing portfolios without rebuilding the table or changing purchases.
    columns = {row[1] for row in connection.execute("PRAGMA table_info(positions)")}
    if not {"investment_goal", "goal_version", "revision"}.issubset(columns) or connection.execute(
        "SELECT 1 FROM positions WHERE revision = '' LIMIT 1"
    ).fetchone():
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            # Another request may have completed the upgrade while this one waited.
            columns = {row[1] for row in connection.execute("PRAGMA table_info(positions)")}
            if "investment_goal" not in columns:
                connection.execute("ALTER TABLE positions ADD COLUMN investment_goal TEXT NOT NULL DEFAULT ''")
            if "goal_version" not in columns:
                connection.execute("ALTER TABLE positions ADD COLUMN goal_version INTEGER NOT NULL DEFAULT 0")
            if "revision" not in columns:
                connection.execute("ALTER TABLE positions ADD COLUMN revision TEXT NOT NULL DEFAULT ''")
            # Each old holding gets its own token. Removing and buying the same
            # symbol again must never make an obsolete edit valid a second time.
            connection.execute("UPDATE positions SET revision = lower(hex(randomblob(16))) WHERE revision = ''")
    return connection


def serialize_position(row):
    # Two allowed 21-digit decimals can produce more than Decimal's default
    # 28 significant digits. A local context keeps their product exact.
    with localcontext() as context:
        context.prec = 60
        cost_basis = Decimal(row["quantity"]) * Decimal(row["average_price"])
    return {
        "symbol": row["symbol"], "name": row["name"], "exchange": row["exchange"],
        "quantity": row["quantity"], "averagePrice": row["average_price"],
        "currency": row["currency"], "costBasis": decimal_text(cost_basis),
        "createdAt": row["created_at"],
        "investmentGoal": row["investment_goal"], "goalVersion": row["goal_version"],
        "revision": row["revision"],
    }


def list_positions(database):
    with closing(open_positions(database)) as connection:
        rows = connection.execute("SELECT * FROM positions ORDER BY created_at, rowid").fetchall()
    return [serialize_position(row) for row in rows]


def update_goal(symbol, goal, database):
    symbol = normalize_symbol(symbol)
    if not isinstance(goal, str) or len(goal.strip()) > 500:
        raise PortfolioError("Enter an investment goal of up to 500 characters.")
    goal = goal.strip()
    with closing(open_positions(database)) as connection:
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM positions WHERE symbol = ?", (symbol,)).fetchone()
            if row is None:
                raise PortfolioError("This stock is not in your portfolio.", status=404)
            if row["investment_goal"] != goal:
                connection.execute(
                    "UPDATE positions SET investment_goal = ?, goal_version = goal_version + 1, revision = ? WHERE symbol = ?",
                    (goal, uuid.uuid4().hex, symbol),
                )
            row = connection.execute("SELECT * FROM positions WHERE symbol = ?", (symbol,)).fetchone()
    return serialize_position(row)


def update_position(symbol, payload, database):
    """Correct a holding without inventing a purchase or a realized sale."""
    symbol = normalize_symbol(symbol)
    if not isinstance(payload, dict) or set(payload) != {"quantity", "averagePrice", "currency", "revision"}:
        raise PortfolioError("Provide quantity, averagePrice, currency and the current position revision.")
    revision = validate_revision(payload["revision"])
    position = validate_position({
        "symbol": symbol, "quantity": payload["quantity"],
        "averagePrice": payload["averagePrice"], "currency": payload["currency"],
    })
    with closing(open_positions(database)) as connection:
        with connection:
            # The revision check shares the write lock with the correction. A
            # sale or another tab cannot change the holding between those steps.
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM positions WHERE symbol = ?", (symbol,)).fetchone()
            if row is None:
                raise PortfolioError("This stock is not in your portfolio.", status=404)
            if row["revision"] != revision:
                raise PortfolioError("This position changed. Reload your portfolio before editing it.", status=409)
            connection.execute(
                "UPDATE positions SET quantity = ?, average_price = ?, currency = ?, revision = ? WHERE symbol = ?",
                (position["quantity"], position["averagePrice"], position["currency"], uuid.uuid4().hex, symbol),
            )
            row = connection.execute("SELECT * FROM positions WHERE symbol = ?", (symbol,)).fetchone()
    return serialize_position(row)


def remove_position(symbol, payload, database):
    """Remove an incorrect holding while keeping all sale and AI history."""
    symbol = normalize_symbol(symbol)
    if not isinstance(payload, dict) or set(payload) != {"revision"}:
        raise PortfolioError("Provide the current position revision.")
    revision = validate_revision(payload["revision"])
    with closing(open_positions(database)) as connection:
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT revision FROM positions WHERE symbol = ?", (symbol,)).fetchone()
            if row is None:
                raise PortfolioError("This stock is not in your portfolio.", status=404)
            if row["revision"] != revision:
                raise PortfolioError("This position changed. Reload your portfolio before removing it.", status=409)
            connection.execute("DELETE FROM positions WHERE symbol = ?", (symbol,))
    return symbol


def add_position(payload, quote, database):
    position = validate_position(payload)
    if quote.get("symbol") != position["symbol"] or quote.get("instrumentType") != "EQUITY":
        raise PortfolioError("Only verified stock listings can be added to this portfolio.")
    if not isinstance(quote.get("name"), str) or not quote["name"].strip():
        raise PortfolioError("The provider could not verify this company's name.", status=502)
    with closing(open_positions(database)) as connection:
        # The duplicate check, capacity check and insert share one write lock.
        # Concurrent requests therefore cannot create a 31st position.
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            if connection.execute("SELECT 1 FROM positions WHERE symbol = ?", (position["symbol"],)).fetchone():
                raise PortfolioError("This stock is already in your portfolio.", status=409)
            count = connection.execute("SELECT COUNT(*) FROM positions").fetchone()[0]
            if count >= MAX_POSITIONS:
                raise PortfolioError("Your portfolio can contain up to 30 stocks.", status=409)
            connection.execute(
                "INSERT INTO positions (symbol, name, exchange, quantity, average_price, currency, created_at, revision) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (position["symbol"], quote["name"].strip(), quote.get("exchange") or "Unknown exchange",
                 position["quantity"], position["averagePrice"], position["currency"], int(time.time()), uuid.uuid4().hex),
            )
            row = connection.execute("SELECT * FROM positions WHERE symbol = ?", (position["symbol"],)).fetchone()
    return serialize_position(row)
