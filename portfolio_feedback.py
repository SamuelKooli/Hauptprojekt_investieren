"""Build the daily portfolio view from this account's research, quotes and sales."""

from datetime import date, datetime, timedelta
import json
import math
from urllib.parse import quote


RECOMMENDATIONS = ("Buy", "Hold", "Sell")


def portfolio_outlook(analyses, current, configured):
    total, reviewed = len(analyses), len(current)
    if not total:
        return "empty", None, "No open positions", "Add a stock to start receiving portfolio feedback."
    if reviewed < total:
        if reviewed:
            return "partial", None, "Review incomplete", f"Current research covers {reviewed} of {total} holdings."
        if any(item["status"] in ("running", "queued") for item in analyses):
            return "pending", None, "Review in progress", "Your holdings are being evaluated."
        if not configured or any(item["status"] == "error" for item in analyses):
            return "unavailable", None, "Review unavailable", "Open Research to check the status of your stock reports."
        return "pending", None, "Awaiting research", "Today's stock reports are not available yet."

    calls = {item["analysis"]["recommendation"] for item in current}
    if len(calls) > 1:
        return "ready", None, "Mixed outlook", "Today's stock recommendations differ across your holdings."
    recommendation = calls.pop()
    if total == 1:
        report = current[0]["analysis"]
        reason = report.get("rationale") or f"Today's research on your only holding, {current[0]['symbol']}, supports {recommendation}."
    else:
        reason = f"Research on all {total} holdings agrees on {recommendation}."
    return "ready", recommendation, "Portfolio outlook", reason


def recent_reports(connection, first_day, last_day, current_keys):
    # Fetch only the fields used on Home, including the last completed revision per day.
    return connection.execute("""
        WITH daily AS (
            SELECT a.*, ROW_NUMBER() OVER (
                PARTITION BY a.symbol, a.day ORDER BY a.created_at DESC, a.rowid DESC
            ) AS revision_rank
            FROM ai_analyses a JOIN positions p ON p.symbol = a.symbol
            WHERE a.status = 'ready' AND a.day BETWEEN ? AND ? AND json_valid(a.payload)
              AND (a.day < ? OR a.cache_key IN (SELECT value FROM json_each(?)))
        )
        SELECT symbol, day, cache_key, goal, goal_version, model, prompt_version,
               json_extract(payload, '$.recommendation') AS tip,
               json_extract(payload, '$.development') AS event,
               json_extract(payload, '$.marketSnapshot.changePercent') AS move,
               json_extract(payload, '$.marketSnapshot.marketTime') AS quote_time,
               json_extract(payload, '$.marketSnapshot.source') AS source,
               json_extract(payload, '$.marketSnapshot.stale') AS stale,
               json_extract(payload, '$.marketSnapshot.unavailable') AS unavailable
        FROM daily WHERE revision_rank = 1 ORDER BY symbol, day
    """, (first_day, last_day, last_day, json.dumps(current_keys)))


def portfolio_changes(connection, current, day, timezone):
    earliest = date.fromisoformat(day) - timedelta(days=6)
    first_day = earliest.isoformat()
    candidates = {}

    def add(date_label, priority, symbol, text, source, url=None, magnitude=0, record_id=None):
        if isinstance(date_label, str) and first_day <= date_label <= day:
            change = {"symbol": symbol, "text": text, "day": date_label, "sourceLabel": source, "sourceUrl": url}
            # A filing or a closing quote may appear in several consecutive reports.
            identity = (symbol, date_label, priority, record_id or url or text)
            candidates[identity] = (date_label, priority, magnitude, change)

    current_keys = [item["analysis"]["cacheKey"] for item in current]
    previous_views = {}
    # Read a preceding week to find a comparable opinion before the displayed window.
    baseline = (earliest - timedelta(days=7)).isoformat()
    for row in recent_reports(connection, baseline, day, current_keys):
        symbol, tip = row["symbol"], row["tip"]
        settings = (row["goal"], row["goal_version"], row["model"], row["prompt_version"])
        prior_settings, prior_tip = previous_views.get(symbol, (None, None))
        changed = tip in RECOMMENDATIONS and prior_tip in RECOMMENDATIONS and tip != prior_tip
        if prior_settings == settings and changed:
            add(row["day"], 3, symbol, f"Recommendation changed from {prior_tip} to {tip}.", "Research")
        previous_views[symbol] = (settings, tip)
        if row["day"] < first_day:
            continue
        if row["event"]:
            event = json.loads(row["event"])
            add(event["day"], 4, symbol, event["text"], event["sourceLabel"], event["sourceUrl"])
        move, timestamp = row["move"], row["quote_time"]
        if row["stale"] or row["unavailable"] or type(move) not in (int, float):
            continue
        if not math.isfinite(move) or abs(move) < 2 or type(timestamp) not in (int, float):
            continue
        try:
            quote_day = datetime.fromtimestamp(timestamp, timezone).date().isoformat()
        except (OSError, OverflowError, ValueError):
            continue
        direction = "up" if move > 0 else "down"
        add(quote_day, 1, symbol, f"Shares were {direction} {abs(move):.1f}% from the previous close.",
            row["source"] or "Market data",
            f"https://finance.yahoo.com/quote/{quote(symbol, safe='')}/" if row["source"] == "Yahoo Finance" else None,
            magnitude=abs(move))

    sales = connection.execute("""
        SELECT request_id, symbol, quantity, trade_date, remaining_quantity FROM sales
        WHERE trade_date BETWEEN ? AND ? ORDER BY trade_date DESC, recorded_at DESC, rowid DESC LIMIT 3
    """, (first_day, day))
    for sale in sales:
        unit = "share" if sale["quantity"] == "1" else "shares"
        action = "Closed the position by selling" if sale["remaining_quantity"] == "0" else "Sold"
        add(sale["trade_date"], 2, sale["symbol"], f"{action} {sale['quantity']} {unit}.", "Sale history",
            record_id=sale["request_id"])

    # Recent dates first. On the same day surface sourced developments and changed
    # opinions before transactions and price moves. Break quote ties by size.
    ranked = sorted(candidates.values(), key=lambda candidate: candidate[:3], reverse=True)
    return [change for _, _, _, change in ranked[:3]]


def build_portfolio_feedback(connection, analyses, day, timezone, configured):
    current = [item for item in analyses if item["status"] == "ready" and not item["outdated"]
               and item["analysis"] and item["analysis"].get("day") == day
               and item["analysis"].get("recommendation") in RECOMMENDATIONS]
    status, tip, headline, reason = portfolio_outlook(analyses, current, configured)
    changes = portfolio_changes(connection, current, day, timezone) if day else []
    return {"day": day, "status": status, "recommendation": tip, "headline": headline,
            "reason": reason, "changes": changes}
