# Massive API (formerly Polygon.io): Stock Prices

Reference for fetching real-time and end-of-day prices for multiple US stock tickers.

## 0. How this was verified (December 2026)

| Source | Used for |
|---|---|
| Endpoint pages under <https://massive.com/docs/rest/stocks/> (index: <https://massive.com/docs/llms.txt>) | Paths, parameters, plan access, response shapes |
| Source of the `massive` Python client, 2.2.0 (locked in `backend/uv.lock`) and 2.12.0 (latest on PyPI, released 2026-11-23) | Method names, Python attribute names, retries, errors |
| <https://massive.com/knowledge-base/article/what-is-the-request-limit-for-massives-restful-apis> | Rate limits |

**No request was made to the live API with a real key.** Items marked *(unverified)* need a live check.

## 1. Basics

| | |
|---|---|
| Base URL | `https://api.massive.com` |
| Auth | `Authorization: Bearer <key>` (the client adds it) |
| Install | `uv add massive` |
| Ticker symbols | Case-sensitive; send upper case |

### Plans decide which endpoints work

| Individual plan | Data recency | History | Snapshots | Last trade | Daily/bar endpoints |
|---|---|---|---|---|---|
| Basic (free) | End of day | 2 years | **No** | No | Yes |
| Starter | 15-min delayed | 5 years | Yes | No | Yes |
| Developer | 15-min delayed | 10 years | Yes | Yes | Yes |
| Advanced | Real-time | All | Yes | Yes | Yes |

Consequences:

- **A free key cannot get intraday prices from any snapshot endpoint.** Its multi-ticker option is the Daily Market Summary (section 4.1).
- Inside a snapshot, `lastTrade` is returned only if the plan includes trades, and `lastQuote` only if it includes quotes. Never assume either is present.

**Rate limits:** 5 requests per minute for each asset class you have not subscribed to; no request limit on paid asset classes. For prices on a free key, plan on **5 requests/minute**. Pricing changes, so check <https://massive.com/pricing>.

### Which endpoint to use

| Need | Endpoint | Requests for N tickers | Free plan |
|---|---|---|---|
| Current prices, many tickers | Full Market Snapshot (2.1) | 1 | No |
| Current prices, alternative | Unified Snapshot (2.2) | 1 per 250 | No |
| One ticker in detail | Single Ticker Snapshot (3.1) | N | No |
| One ticker's last trade | Last Trade (3.2) | N | No |
| End of day, many tickers, one date | Daily Market Summary (4.1) | **1** | Yes |
| Previous day, one ticker | Previous Day Bar (4.2) | N | Yes |
| One ticker, one date, with pre/after hours | Daily Ticker Summary (4.3) | N | Yes |
| History for charts | Custom Bars (4.4) | N (plus pages) | Yes |

### Client setup

```python
import os

from massive import RESTClient

client = RESTClient(api_key=os.environ["MASSIVE_API_KEY"])
```

Always pass `api_key` explicitly. The constructor default is `os.getenv("MASSIVE_API_KEY")`, evaluated **when the module is imported**, so a `.env` file loaded after the import is not picked up by `RESTClient()`.

The client is synchronous (urllib3). In async code, call it with `await asyncio.to_thread(...)`.

## 2. Current prices for multiple tickers

### 2.1 Full Market Snapshot (primary)

`GET /v2/snapshot/locale/us/markets/stocks/tickers?tickers=AAPL,MSFT,NVDA`

| Parameter | Notes |
|---|---|
| `tickers` | Comma-separated. **If empty, returns the whole market (10,000+ tickers).** |
| `include_otc` | Default `false` |

Response (sample from the Massive docs):

```json
{
  "count": 1,
  "status": "OK",
  "tickers": [
    {
      "ticker": "BCAT",
      "day":       {"o": 20.64, "h": 20.64, "l": 20.506, "c": 20.506, "v": 37216, "vw": 20.616, "dv": "37216.0"},
      "prevDay":   {"o": 20.79, "h": 21, "l": 20.5, "c": 20.63, "v": 292738, "vw": 20.6939},
      "min":       {"o": 20.506, "h": 20.506, "l": 20.506, "c": 20.506, "v": 5000, "vw": 20.5105,
                    "av": 37216, "n": 1, "t": 1684428600000, "dv": "5000.0", "dav": "37216.0"},
      "lastTrade": {"p": 20.506, "s": 2416, "x": 4, "c": [14, 41], "i": "71675577320245",
                    "t": 1605192894630916600, "ds": "2416.0"},
      "lastQuote": {"p": 20.5, "s": 13, "P": 20.6, "S": 22, "t": 1605192959994246100},
      "todaysChange": -0.124,
      "todaysChangePerc": -0.601,
      "updated": 1605192894630916600
    }
  ]
}
```

(`p`/`s` in `lastQuote` are the bid price and size; `P`/`S` are the ask.)

```python
snapshots = client.get_snapshot_all(
    market_type="stocks",  # pass the string, not the enum (see below)
    tickers=["AAPL", "MSFT", "NVDA"],
)

for s in snapshots:
    trade, minute, prev = s.last_trade, s.min, s.prev_day
    price = (trade and trade.price) or (minute and minute.close) or (prev and prev.close)
    print(s.ticker, price, s.todays_change, s.todays_change_percent)
```

> **Pass `market_type="stocks"` as a string.** `SnapshotMarketType` is a plain `Enum`, and the client formats it straight into the URL. With the enum member, 2.2.0 requests `/v2/snapshot/locale/global/markets/SnapshotMarketType.STOCKS/tickers` instead of `/v2/snapshot/locale/us/markets/stocks/tickers`. The existing `massive_client.py` passes the enum, so this is a second bug there. This applies to `get_snapshot_ticker` too.

#### Python attribute names (these differ from the JSON)

| JSON | Python | Notes |
|---|---|---|
| `lastTrade.p` | `s.last_trade.price` | `last_trade` may be `None` |
| `lastTrade.t` | `s.last_trade.sip_timestamp` | **Nanoseconds.** There is no `last_trade.timestamp` |
| `lastQuote.p` / `.P` | `s.last_quote.bid_price` / `.ask_price` | May be `None` |
| `min.c` / `min.t` | `s.min.close` / `s.min.timestamp` | `t` is **milliseconds** |
| `day.c` | `s.day.close` | `day` has only OHLC, volume, vwap |
| `prevDay.c` | `s.prev_day.close` | The previous close |
| `todaysChange` | `s.todays_change` | Versus previous close |
| `todaysChangePerc` | `s.todays_change_percent` | Not on `day` |
| `updated` | `s.updated` | Nanoseconds in samples |

The docs say only "last updated timestamp" for `updated` and do not state snapshot timestamp units. The nanosecond/millisecond units come from the sample digit counts; the Last Trade page does document nanoseconds.

> **Second existing code bug.** `backend/app/market/massive_client.py` reads `snap.last_trade.timestamp / 1000.0`. In both 2.2.0 and 2.12.0, `LastTrade` has no `timestamp` attribute. Reproduced with 2.2.0: a correctly shaped snapshot is skipped with `'LastTrade' object has no attribute 'timestamp'` and nothing reaches the cache. Mock-based tests do not catch it because `MagicMock` accepts any attribute. The fix is in `MARKET_INTERFACE.md`.

#### Daily reset

Snapshot data is cleared at **3:30 AM EST** and repopulates from about **4:00 AM EST**. (The client docstring says 12 AM; the docs page is used here.) In that window, expect missing tickers or empty/zero `day`, `min` and trade values. Treat zero as "no price", and fall back to `prevDay.c`.

A requested ticker that is unknown or has no data may simply be absent from the results *(unverified)*. Match by `s.ticker`, never by list position.

### 2.2 Unified Snapshot (alternative)

`GET /v3/snapshot?ticker.any_of=AAPL,MSFT,NVDA&limit=250`

- Maximum 250 tickers in `ticker.any_of`.
- **`limit` defaults to 10** (maximum 250). The client also defaults to 10 and follows pages automatically, so omitting it with 11+ tickers silently costs extra requests.
- Errors are per ticker: a bad symbol yields an entry with `error: "NOT_FOUND"` and `message`, while top-level `status` can still be `OK`. This makes it useful for validating symbols.
- A stock with no trade yet this session reports `volume: 0` and omits price and change fields.

```json
{
  "status": "OK",
  "request_id": "abc",
  "results": [
    {
      "ticker": "AAPL",
      "type": "stocks",
      "name": "Apple Inc.",
      "market_status": "open",
      "session": {"open": 189.0, "high": 191.2, "low": 188.4, "close": 190.5,
                  "previous_close": 188.0, "change": 2.5, "change_percent": 1.33, "volume": 1000},
      "last_trade": {"price": 190.5, "size": 100, "timeframe": "DELAYED"},
      "last_minute": {"open": 190.4, "high": 190.6, "low": 190.3, "close": 190.5, "volume": 10, "vwap": 190.45}
    },
    {"ticker": "NOPE", "error": "NOT_FOUND", "message": "Ticker not found."}
  ]
}
```

The JSON above is illustrative: field names follow the docs, values are made up.

```python
for r in client.list_universal_snapshots(ticker_any_of=["AAPL", "NOPE"], limit=250):
    if r.error:
        print(r.ticker, "error:", r.error, r.message)
        continue
    price = (r.last_trade and r.last_trade.price) or (r.session and r.session.close)
    print(r.ticker, price, r.session and r.session.change_percent)
```

The client models do not expose `last_minute`.

## 3. Single-ticker current data

### 3.1 Single Ticker Snapshot

`GET /v2/snapshot/locale/us/markets/stocks/tickers/{ticker}`. Starter and above. The data is under `ticker`, with the same shape as one item in 2.1.

```python
s = client.get_snapshot_ticker(market_type="stocks", ticker="AAPL")
print(s.ticker, s.prev_day.close, s.todays_change_percent)
```

### 3.2 Last Trade

`GET /v2/last/trade/{ticker}`. Developer and Advanced (Business needs an expansion).

```json
{"status": "OK", "request_id": "f05562", "results":
  {"T": "AAPL", "p": 129.8473, "s": 25, "t": 1617901342969834000, "x": 4}}
```

```python
trade = client.get_last_trade("AAPL")
print(trade.price, trade.size, trade.sip_timestamp / 1e9)  # seconds
```

## 4. End-of-day and historical prices

All plans. Prices are split-adjusted unless `adjusted=false`.

### 4.1 Daily Market Summary (all tickers, one request)

`GET /v2/aggs/grouped/locale/us/market/stocks/{YYYY-MM-DD}`

It has no ticker filter: it returns every US stock for the date, and you filter locally.

```json
{
  "adjusted": true, "queryCount": 1, "resultsCount": 1, "status": "OK",
  "results": [
    {"T": "AAPL", "o": 115.55, "h": 117.59, "l": 114.13, "c": 115.97,
     "v": 131704427, "vw": 116.3058, "n": 1000, "t": 1605042000000}
  ]
}
```

`t` is Unix **milliseconds** at the end of the window.

```python
bars = client.get_grouped_daily_aggs("2026-11-30", adjusted=True)
wanted = {"AAPL", "MSFT", "NVDA"}
closes = {b.ticker: b.close for b in bars if b.ticker in wanted}
print(closes)
```

For weekends and holidays, expect no bars *(unverified response shape)*. The client returns `[]` when `results` is missing, so walk back to an earlier date:

```python
from datetime import date, timedelta


def last_trading_days(client, today: date, count: int = 2, max_lookback: int = 10):
    """Return [(date, {ticker: bar})], newest first, for days before `today`."""
    found = []
    day = today
    for _ in range(max_lookback):
        day -= timedelta(days=1)
        if day.weekday() >= 5:  # skip weekends without spending a request
            continue
        bars = client.get_grouped_daily_aggs(day.isoformat())
        if bars:
            found.append((day, {b.ticker: b for b in bars}))
            if len(found) == count:
                break
    return found


# Latest close and day change for several tickers, usually in 2 requests
(_, latest), (_, prior) = last_trading_days(client, date.today())
for t in ["AAPL", "MSFT", "NVDA"]:
    if t in latest and t in prior:
        change = (latest[t].close / prior[t].close - 1) * 100
        print(t, latest[t].close, f"{change:+.2f}%")
```

Use the US Eastern date as `today`. Starting from yesterday avoids asking a free key for a day that has not finished; the response for that case is *(unverified)*.

### 4.2 Previous Day Bar

`GET /v2/aggs/ticker/{ticker}/prev`. Same bar fields as above, in a one-item `results` list.

```python
for t in ["AAPL", "MSFT"]:  # one request per ticker
    for bar in client.get_previous_close_agg(t):
        print(bar.ticker, bar.close)
```

Ten tickers cost ten requests, over the free limit. Prefer 4.1.

### 4.3 Daily Ticker Summary (open/close)

`GET /v1/open-close/{ticker}/{date}`

```json
{"status": "OK", "symbol": "AAPL", "from": "2023-01-09", "open": 324.66, "high": 326.2,
 "low": 322.3, "close": 325.12, "volume": 26122646, "preMarket": 324.5, "afterHours": 322.1}
```

```python
d = client.get_daily_open_close_agg("AAPL", "2023-01-09")
print(d.open, d.close, d.pre_market, d.after_hours)
```

### 4.4 Custom Bars (history)

`GET /v2/aggs/ticker/{ticker}/range/{multiplier}/{timespan}/{from}/{to}`

`limit` counts **base** aggregates queried (default 5000, maximum 50000), not bars returned. `from` and `to` are inclusive (date or millisecond timestamp). History starts no earlier than 2003-09-10 and is capped by plan. Further pages come via `next_url`; `list_aggs` follows them, `get_aggs` does not. Each page is a request.

```python
for t in ["AAPL", "MSFT"]:  # one ticker per call
    for bar in client.list_aggs(t, 1, "day", "2026-11-01", "2026-11-30", sort="asc", limit=50000):
        print(t, bar.timestamp, bar.open, bar.high, bar.low, bar.close, bar.volume)
```

## 5. Errors and retries

| Situation | What the client does |
|---|---|
| `api_key=None` | `massive.exceptions.AuthError` at construction |
| 401 (bad key), 403 (plan lacks endpoint), other non-200 not listed below | `massive.exceptions.BadResponse`; the message is the response body |
| 413, 429, 499, 500, 502, 503, 504 | urllib3 retries (3 by default), then raises `urllib3.exceptions.MaxRetryError` |
| Network failure or timeout | urllib3 exception, usually `MaxRetryError` |
| 200 without the expected result key | Returns `[]` |

- `BadResponse` has no status-code attribute. A plan rejection is expected to contain `NOT_AUTHORIZED` in the body *(unverified)*.
- Retries are extra requests. On a free key use `RESTClient(api_key=..., retries=0)` and let the next poll be the retry. A 429 then raises `MaxRetryError`, **not** `BadResponse`.
- Default timeouts are 10 s each for connect and read.

```python
import urllib3
from massive.exceptions import BadResponse

try:
    client.get_snapshot_all("stocks", tickers=["AAPL"])
except BadResponse as e:
    print("rejected:", e)  # key or plan problem
except urllib3.exceptions.HTTPError as e:
    print("transient:", e)  # rate limit, server or network
```

## 6. Guidance for FinAlly

1. Paid key: poll the Full Market Snapshot, one request per poll. 2-15 s intervals. Starter/Developer data is still 15 minutes old.
2. Free key: use the Daily Market Summary. Prices are end-of-day and **do not move** during the session. The simulator gives a better demo.
3. Price order: `last_trade.price`, `min.close`, `day.close`, `prev_day.close`, skipping missing or zero values.
4. Daily change: compare the price with `prev_day.close`.
5. Pin down the client version in `uv.lock`; test parsing with real `TickerSnapshot.from_dict(...)` objects, not bare mocks.

## 7. Open items to check with a real key

- Body and status for a plan-gated request (`NOT_AUTHORIZED`).
- Responses for unknown tickers, weekends, holidays and the unfinished current day.
- Snapshot timestamp units, and values between 3:30 and 4:00 AM EST.
- What `lastTrade`, `min` and `day` contain outside regular hours on your plan.
