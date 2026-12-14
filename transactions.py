"""Record actual stock sales and retain their realized results for later statistics."""

from contextlib import closing
from datetime import date, datetime
from decimal import Decimal, localcontext
import json
import re
import time
import uuid
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from portfolio import PortfolioError, decimal_text, normalize_symbol, open_positions, parse_decimal, serialize_position, validate_revision


SALE_FIELDS = {"requestId", "symbol", "quantity", "price", "fees", "soldAt"}


def validate_sale(payload):
    if not isinstance(payload, dict) or set(payload) not in (SALE_FIELDS, SALE_FIELDS | {"revision"}):
        raise PortfolioError("Provide requestId, symbol, quantity, price, fees and soldAt for the sale.")
    request_id = payload["requestId"]
    try:
        if not isinstance(request_id, str) or len(request_id) > 40:
            raise ValueError()
        request_id = str(uuid.UUID(request_id))
    except ValueError:
        raise PortfolioError("Use a UUID as the sale requestId.") from None

    trade_date = payload["soldAt"]
    try:
        if not isinstance(trade_date, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", trade_date):
            raise ValueError()
        parsed_date = date.fromisoformat(trade_date)
    except ValueError:
        raise PortfolioError("Enter the sale date as a valid YYYY-MM-DD date.") from None
    try:
        today = datetime.fromtimestamp(time.time(), ZoneInfo("Europe/Zurich")).date()
    except ZoneInfoNotFoundError:
        raise PortfolioError("Install the project dependencies to validate the sale date in Zurich time.", status=503) from None
    if parsed_date > today:
        raise PortfolioError("The sale date cannot be in the future.")

    sale = {
        "requestId": request_id, "symbol": normalize_symbol(payload["symbol"]),
        "quantity": parse_decimal(payload["quantity"], "Sale quantity"),
        "price": parse_decimal(payload["price"], "Sale price", allow_zero=True),
        "fees": parse_decimal(payload["fees"], "Sale fees", allow_zero=True),
        "soldAt": trade_date,
    }
    if "revision" in payload:
        sale["revision"] = validate_revision(payload["revision"])
    return sale


def open_sales(database):
    connection = open_positions(database)
    try:
        with connection:
            # There is no foreign key to positions: closing a holding must retain its history.
            connection.execute("""
                CREATE TABLE IF NOT EXISTS sales (
                    request_id TEXT PRIMARY KEY, symbol TEXT NOT NULL,
                    name TEXT NOT NULL, exchange TEXT NOT NULL,
                    quantity TEXT NOT NULL, unit_price TEXT NOT NULL, fees TEXT NOT NULL,
                    currency TEXT NOT NULL, trade_date TEXT NOT NULL, recorded_at INTEGER NOT NULL,
                    allocated_cost TEXT NOT NULL, gross_proceeds TEXT NOT NULL,
                    net_proceeds TEXT NOT NULL, realized_profit TEXT NOT NULL,
                    realized_percent TEXT, remaining_quantity TEXT NOT NULL, average_cost TEXT NOT NULL,
                    request_payload TEXT NOT NULL, position_payload TEXT
                )
            """)
            connection.execute("CREATE INDEX IF NOT EXISTS sales_date ON sales(trade_date, recorded_at)")
        return connection
    except Exception:
        connection.close()
        raise


def serialize_sale(row):
    return {
        "requestId": row["request_id"], "symbol": row["symbol"], "name": row["name"],
        "exchange": row["exchange"], "quantity": row["quantity"], "unitPrice": row["unit_price"],
        "fees": row["fees"], "currency": row["currency"], "tradeDate": row["trade_date"],
        "recordedAt": row["recorded_at"], "allocatedCost": row["allocated_cost"],
        "grossProceeds": row["gross_proceeds"], "netProceeds": row["net_proceeds"],
        "realizedProfit": row["realized_profit"], "realizedPercent": row["realized_percent"],
        "remainingQuantity": row["remaining_quantity"], "averageCost": row["average_cost"],
    }


def list_sales(database):
    with closing(open_sales(database)) as connection:
        rows = connection.execute(
            "SELECT * FROM sales ORDER BY trade_date DESC, recorded_at DESC, rowid DESC"
        ).fetchall()
    return [serialize_sale(row) for row in rows]


def record_sale(payload, database):
    """Reduce a holding once and preserve the original sale response for safe retries.

    Execution price and fees use the holding's purchase currency. A replay returns
    its original position snapshot; callers should reload current holdings afterward.
    """
    sale = validate_sale(payload)
    request_payload = json.dumps(sale, ensure_ascii=False, sort_keys=True)
    with closing(open_sales(database)) as connection:
        with connection:
            # Oversell validation, history insertion and holding change share one lock.
            connection.execute("BEGIN IMMEDIATE")
            previous = connection.execute(
                "SELECT * FROM sales WHERE request_id = ?", (sale["requestId"],)
            ).fetchone()
            if previous is not None:
                if previous["request_payload"] != request_payload:
                    raise PortfolioError("This sale requestId already belongs to a different sale.", status=409)
                position = json.loads(previous["position_payload"]) if previous["position_payload"] else None
                return {"sale": serialize_sale(previous), "position": position}

            position = connection.execute(
                "SELECT * FROM positions WHERE symbol = ?", (sale["symbol"],)
            ).fetchone()
            if position is None:
                raise PortfolioError("This stock is not in your portfolio.", status=404)
            if "revision" in sale and sale["revision"] != position["revision"]:
                raise PortfolioError("Position changed. Reopen Record sale before submitting again.", status=409)

            with localcontext() as context:
                # Products of the supported decimal inputs stay exact at this precision.
                context.prec = 60
                quantity = Decimal(sale["quantity"])
                held_quantity = Decimal(position["quantity"])
                if quantity > held_quantity:
                    raise PortfolioError("You cannot sell more shares than you own.", status=409)
                average_cost = Decimal(position["average_price"])
                remaining = held_quantity - quantity
                allocated_cost = quantity * average_cost
                gross_proceeds = quantity * Decimal(sale["price"])
                net_proceeds = gross_proceeds - Decimal(sale["fees"])
                realized_profit = net_proceeds - allocated_cost
                realized_percent = realized_profit / allocated_cost * 100 if allocated_cost else None

            if remaining == 0:
                connection.execute("DELETE FROM positions WHERE symbol = ?", (sale["symbol"],))
                updated_position = None
            else:
                connection.execute("UPDATE positions SET quantity = ?, revision = ? WHERE symbol = ?",
                                   (decimal_text(remaining), uuid.uuid4().hex, sale["symbol"]))
                updated_position = serialize_position(connection.execute(
                    "SELECT * FROM positions WHERE symbol = ?", (sale["symbol"],)
                ).fetchone())

            # Snapshots are immutable even if this listing is bought again later.
            connection.execute(
                "INSERT INTO sales (request_id, symbol, name, exchange, quantity, unit_price, fees, currency, "
                "trade_date, recorded_at, allocated_cost, gross_proceeds, net_proceeds, realized_profit, "
                "realized_percent, remaining_quantity, average_cost, request_payload, position_payload) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (sale["requestId"], sale["symbol"], position["name"], position["exchange"], sale["quantity"],
                 sale["price"], sale["fees"], position["currency"], sale["soldAt"], int(time.time()),
                 decimal_text(allocated_cost), decimal_text(gross_proceeds), decimal_text(net_proceeds),
                 decimal_text(realized_profit), decimal_text(realized_percent) if realized_percent is not None else None,
                 decimal_text(remaining), position["average_price"], request_payload,
                 json.dumps(updated_position, ensure_ascii=False) if updated_position is not None else None),
            )
            row = connection.execute("SELECT * FROM sales WHERE request_id = ?", (sale["requestId"],)).fetchone()
    return {"sale": serialize_sale(row), "position": updated_position}
