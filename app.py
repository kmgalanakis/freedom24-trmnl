"""Freedom24 portfolio summary for TRMNL Terminus.

Signs a Tradernet API request (getPositionJson) and serves a JSON summary of
the portfolio on the LAN: totals, profit or loss, and one row per holding.
Standard library only.

Endpoints
  GET /portfolio  -> totals, P/L, holdings and a two-week history in BASE_CURRENCY (see README.md)
  GET /raw        -> the untouched Freedom24 response (only when DEBUG=1)
"""

import datetime
import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PUBLIC_KEY = os.environ.get("F24_PUBLIC_KEY", "")
PRIVATE_KEY = os.environ.get("F24_PRIVATE_KEY", "")
API_URL = os.environ.get("F24_API_URL", "https://freedom24.com/api")
CURRENCY = os.environ.get("BASE_CURRENCY", "USD")
CACHE_SECONDS = int(os.environ.get("CACHE_SECONDS", "300"))
DEBUG = os.environ.get("DEBUG", "0") == "1"
PORT = int(os.environ.get("PORT", "8090"))
HISTORY_DAYS = int(os.environ.get("HISTORY_DAYS", "14"))
MAX_HISTORY_DAYS = 92  # longest range a ?days= request may ask for
HISTORY_CACHE_SECONDS = 3600  # past daily closes do not change during the day

_cache = {"at": 0.0, "raw": None, "error": None}
_closes_cache = {"at": 0.0, "key": None, "closes": {}}


def call(cmd, params=None):
    """POST a signed Tradernet v3 command and return the decoded JSON."""
    payload = json.dumps(params or {}, separators=(",", ":"))
    timestamp = str(int(time.time()))
    signature = hmac.new(
        PRIVATE_KEY.encode(), (payload + timestamp).encode(), hashlib.sha256
    ).hexdigest()
    request = urllib.request.Request(
        f"{API_URL}/{cmd}",
        data=payload.encode(),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "User-Agent": "freedom24-trmnl/1.0",  # Cloudflare blocks the default Python-urllib agent (error 1010)
            "X-NtApi-PublicKey": PUBLIC_KEY,
            "X-NtApi-Timestamp": timestamp,
            "X-NtApi-Sig": signature,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        # Freedom24 explains a refusal in a JSON body, for example
        # {"error": "Api key has expired"}. Pass that text on instead of only the status.
        try:
            detail = json.loads(exc.read().decode()).get("error")
        except Exception:
            detail = None
        if detail:
            raise RuntimeError(f"Freedom24 {exc.code}: {detail}") from exc
        raise


def num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def fetch_quotes(tickers):
    """Return live quotes as {ticker: quote} from getStockQuotesJson.

    getPositionJson is a snapshot that Freedom24 computes overnight, so its
    prices do not move during trading hours. The quotes supply live prices.
    """
    if not tickers:
        return {}
    response = call("getStockQuotesJson", {"tickers": ",".join(tickers)})
    rows = (response.get("result") or {}).get("q") or [] if isinstance(response, dict) else []
    return {row.get("c"): row for row in rows if isinstance(row, dict) and row.get("c")}


def fetch_closes(tickers):
    """Return daily closes as {ticker: {"YYYY-MM-DD": close}} from getHloc.

    Each candle is [high, low, open, close]. Its timestamp is 21:00 UTC, which
    is midnight Moscow time on the candle's trading day, so the trading day is
    the timestamp plus 3 hours. Weekend candles are skipped: some exchanges
    return flat Saturday and Sunday rows.
    """
    key = ",".join(sorted(tickers))
    if key and _closes_cache["key"] == key and time.time() - _closes_cache["at"] < HISTORY_CACHE_SECONDS:
        return _closes_cache["closes"]
    now = datetime.datetime.now()
    # Fetch the longest allowed range once, so every ?days= value is served from the cache.
    since = now - datetime.timedelta(days=max(HISTORY_DAYS, MAX_HISTORY_DAYS) + 7)
    stamp = "%d.%m.%Y %H:%M"
    response = call("getHloc", {
        "id": key,
        "count": -1,
        "timeframe": 1440,
        "date_from": since.strftime(stamp),
        "date_to": now.strftime(stamp),
        "intervalMode": "ClosedRay",
    })
    candles = response.get("hloc") or {}
    times = response.get("xSeries") or {}
    closes = {}
    for ticker, rows in candles.items():
        for ts, row in zip(times.get(ticker) or [], rows):
            day = (datetime.datetime.fromtimestamp(ts, datetime.timezone.utc)
                   + datetime.timedelta(hours=3)).date()
            if day.weekday() < 5 and isinstance(row, list) and len(row) >= 4 and num(row[3]):
                closes.setdefault(ticker, {})[day.isoformat()] = num(row[3])
    _closes_cache.update(at=time.time(), key=key, closes=closes)
    return closes


def fetch_raw():
    """Return getPositionJson plus live quotes and daily closes, cached for CACHE_SECONDS.

    The quotes are stored in the response under the extra key "quotes", and the
    daily closes under "closes". If either call fails, its key is empty: the
    snapshot prices are used, and the history is left out.
    """
    if time.time() - _cache["at"] < CACHE_SECONDS and (_cache["raw"] or _cache["error"]):
        return _cache["raw"], _cache["error"]
    try:
        raw = call("getPositionJson")
        error = raw.get("errMsg") or raw.get("error") if isinstance(raw, dict) else None
    except Exception as exc:  # network, HTTP or JSON errors
        raw, error = None, str(exc) if isinstance(exc, RuntimeError) else f"{type(exc).__name__}: {exc}"
    if isinstance(raw, dict) and not error:
        positions = ((raw.get("result") or {}).get("ps") or {}).get("pos") or []
        try:
            raw["quotes"] = fetch_quotes([p.get("i") for p in positions if p.get("i")])
        except Exception:  # keep the snapshot prices when quotes fail
            raw["quotes"] = {}
        try:
            raw["closes"] = fetch_closes([p.get("i") for p in positions if p.get("i")])
        except Exception:  # leave the history out when the candles fail
            raw["closes"] = {}
    _cache.update(at=time.time(), raw=raw, error=error)
    return raw, error


def summarize(raw, days=None):
    """Total value and day change in BASE_CURRENCY.

    currval is each row's rate against one shared internal currency, not a
    rate to BASE_CURRENCY. pos[] and acc[] carry different currval values for
    the same currency, so each list is converted with its own BASE_CURRENCY
    rate, and rows already in BASE_CURRENCY are never converted.
    """
    result = raw.get("result", raw) if isinstance(raw, dict) else {}
    portfolio = result.get("ps", result) if isinstance(result, dict) else {}
    positions = portfolio.get("pos") or []
    accounts = portfolio.get("acc") or []

    def base_rate(rows):
        return next(
            (num(r.get("currval")) for r in rows if r.get("curr") == CURRENCY), None
        )

    acc_base = base_rate(accounts)
    pos_base = base_rate(positions) or acc_base
    if not acc_base:
        return {"error": f"no {CURRENCY} row in acc[] to convert with"}

    def factor(row, base):
        if row.get("curr") == CURRENCY:
            return 1.0
        return (num(row.get("currval")) or base) / base

    def pct(part, whole):
        return round(part / whole * 100, 2) if whole else 0.0

    quotes = raw.get("quotes") or {} if isinstance(raw, dict) else {}

    holdings = []
    units = []  # (ticker, quantity in BASE_CURRENCY units, current price) for the history
    invested = cost = change = 0.0
    live = 0
    for p in positions:
        qty = num(p.get("q")) or 0.0
        price = num(p.get("mkt_price"))
        close = num(p.get("close_price"))
        # Prefer the live quote: ltp is the last trade, ClosePrice the previous close.
        quote = quotes.get(p.get("i")) or {}
        if num(quote.get("ltp")):
            price = num(quote.get("ltp"))
            close = num(quote.get("ClosePrice")) or close
            live += 1
        # Freedom24 computes its own P/L (profit_close) from q × price, so the
        # value uses it too. market_value is only a fallback; it differs slightly.
        value = qty * price if price is not None else num(p.get("market_value"))
        if value is None:
            continue
        f = factor(p, pos_base)
        # s is the position's cost basis (q × average price) in its own currency.
        row_cost = (num(p.get("s")) or 0.0) * f
        row_change = qty * (price - close) * f if price is not None and close else 0.0
        invested += value * f
        cost += row_cost
        change += row_change
        units.append((p.get("i"), qty * f, price))
        holdings.append({
            "ticker": p.get("i") or "",
            "name": p.get("name") or "",
            "qty": qty,
            "price": price,
            "price_currency": p.get("curr") or "",
            "value": round(value * f, 2),
            "day_change": round(row_change, 2),
            "day_change_pct": pct(price - close, close) if price is not None and close else 0.0,
            "pl": round(value * f - row_cost, 2),
            # None for positions with no cost basis, such as free promotional shares.
            "pl_pct": pct(value * f - row_cost, row_cost) if row_cost else None,
        })

    cash = sum((num(a.get("s")) or 0.0) * factor(a, acc_base) for a in accounts)
    total = invested + cash
    previous = total - change
    holdings.sort(key=lambda h: h["value"], reverse=True)
    for h in holdings:
        h["weight"] = pct(h["value"], total)
    history = build_history(raw.get("closes") or {}, units, cash, total, days or HISTORY_DAYS)
    by_ticker = history.pop("history_by_ticker", {})
    for h in holdings:
        h["history_change_pct"] = by_ticker.get(h["ticker"])

    return {
        "total": round(total, 2),
        "day_change": round(change, 2),
        "day_change_pct": pct(change, previous),
        "invested": round(invested, 2),
        "cash": round(cash, 2),
        "cost": round(cost, 2),
        "pl": round(invested - cost, 2),
        "pl_pct": pct(invested - cost, cost),
        "currency": CURRENCY,
        "positions": len(holdings),
        "live_prices": live,
        "holdings": holdings,
        **history,
        "error": None,
    }


def range_labels(period):
    """Words for a range of period days: ("2 weeks", "2-week", "2W") or ("30 days", "30-day", "30D")."""
    if period % 7 == 0:
        weeks = period // 7
        return (f"{weeks} week" + ("s" if weeks > 1 else ""), f"{weeks}-week", f"{weeks}W")
    return (f"{period} days", f"{period}-day", f"{period}D")


def build_history(closes, units, cash, total, period):
    """Portfolio value at each weekday close of the last period days, plus now.

    Each past value is today's holdings priced at that day's close, plus today's
    cash. It ignores trades and deposits inside the window, so it shows how the
    current portfolio performed, not the account balance on each day.
    A missing close, such as a market holiday, repeats the last known close.
    """
    if not closes or not units:
        return {"history": []}
    today = datetime.date.today()
    days = [today - datetime.timedelta(days=n) for n in range(period, 0, -1)]
    days = [d for d in days if d.weekday() < 5]

    def close_on(ticker, day, fallback):
        series = closes.get(ticker) or {}
        known = [d for d in series if d <= day.isoformat()]
        if known:
            return series[max(known)]
        return series[min(series)] if series else fallback

    points = []
    for day in days:
        value = cash + sum(q * (close_on(t, day, price) or 0.0) for t, q, price in units)
        points.append({"date": day.isoformat(), "label": day.strftime("%a %d"), "value": round(value, 2)})
    points.append({"date": today.isoformat(), "label": "Now", "value": round(total, 2)})

    values = [p["value"] for p in points]
    low, high = min(values), max(values)
    span = (high - low) or 1.0
    for i, point in enumerate(points):
        point["change"] = round(point["value"] - points[i - 1]["value"], 2) if i else 0.0
        # x and y place the point in a 0–1000 by 0–100 SVG viewBox, with 8% padding.
        point["x"] = round(i * 1000 / (len(points) - 1), 1) if len(points) > 1 else 500.0
        point["y"] = round(92 - (point["value"] - low) / span * 84, 1)
    # tick marks the points whose date the chart labels: about 6, always the first and last.
    step = max(1, -(-(len(points) - 1) // 5))
    ticks = set(range(0, len(points), step))
    if len(points) - 1 - max(ticks) < step / 2:
        ticks.discard(max(ticks))
    ticks.update({0, len(points) - 1})
    for i, point in enumerate(points):
        point["tick"] = i in ticks
    biggest = max(abs(p["change"]) for p in points) or 1.0
    for point in points:
        # bar is the size of the day's change, 0–100, relative to the biggest daily move.
        point["bar"] = round(abs(point["change"]) / biggest * 100, 1)
    by_ticker = {}
    for ticker, _, price in units:
        start = close_on(ticker, days[0], price) if days else None
        if ticker and start and price is not None:
            by_ticker[ticker] = round((price - start) / start * 100, 2)
    first = values[0]
    label, adjective, short = range_labels(period)
    return {
        "history": points,
        "history_by_ticker": by_ticker,
        "history_days": period,
        "history_label": label,
        "history_adjective": adjective,
        "history_short": short,
        "history_change": round(values[-1] - first, 2),
        "history_change_pct": round((values[-1] - first) / first * 100, 2) if first else 0.0,
        "history_high": round(high, 2),
        "history_low": round(low, 2),
    }


class Handler(BaseHTTPRequestHandler):
    def _send(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path, _, query = self.path.partition("?")
        params = urllib.parse.parse_qs(query)
        try:
            days = int(params.get("days", [HISTORY_DAYS])[0])
        except ValueError:
            days = HISTORY_DAYS
        days = min(max(days, 2), MAX_HISTORY_DAYS)
        if path == "/raw" and DEBUG:
            raw, error = fetch_raw()
            return self._send(200, raw if raw is not None else {"error": error})
        if path != "/portfolio":
            return self._send(404, {"error": "not found"})
        if not PUBLIC_KEY or not PRIVATE_KEY:
            return self._send(200, {"error": "F24_PUBLIC_KEY / F24_PRIVATE_KEY not set"})
        raw, error = fetch_raw()
        body = {"error": error} if error or raw is None else summarize(raw, days)
        body["updated"] = time.strftime("%H:%M", time.localtime(_cache["at"]))
        self._send(200, body)

    def log_message(self, fmt, *args):  # keep the container log quiet
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
