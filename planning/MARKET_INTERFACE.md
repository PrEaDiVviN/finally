# Unified Market Data Interface

The one Python API FinAlly uses to get stock prices. It uses Massive when `MASSIVE_API_KEY` is set and non-empty, and the simulator otherwise. API details are in `MASSIVE_API.md`; the simulator is in `MARKET_SIMULATOR.md`.

## 0. Status

The package `backend/app/market/` already implements this architecture. This document is the **target design**: it keeps the structure and fixes the gaps below. **The changes are proposed, not yet applied to the code.**

| # | Gap in current code | Effect | Section |
|---|---|---|---|
| 1 | Reads `last_trade.timestamp`, which does not exist | Every snapshot is skipped; no real prices | 6 |
| 2 | Passes `SnapshotMarketType.STOCKS` (enum) | Wrong request URL | 6 |
| 3 | Requires `last_trade` | Fails on plans without trades (Starter) | 6 |
| 4 | Snapshot endpoint only | A free key gets no prices | 6 |
| 5 | No previous close | Cannot show the daily change % that `PLAN.md` section 10 requires | 3, 4 |
| 6 | `cache.remove` does not bump `version` | SSE does not push removals until another update | 4 |
| 7 | Simulator does not normalise tickers | `"aapl"` and `"AAPL"` become two tickers | 5 |
| 8 | A poll in flight can re-add a removed ticker | Removed ticker reappears and stays | 6 |

## 1. Architecture

```
            create_market_data_source(cache)     reads MASSIVE_API_KEY
                          │
              MarketDataSource (ABC)
             ┌────────────┴─────────────┐
   SimulatorDataSource          MassiveDataSource
     every 0.5 s                  every 15 s (snapshot mode)
             │                    hourly refresh (end-of-day mode)
             └────────────┬─────────────┘
                          ▼  writes
                      PriceCache
                          ▼  reads
     SSE stream · watchlist API · portfolio valuation · trade execution
```

**Rule:** sources push into the cache; everything else reads the cache. No consumer calls a source for a price or knows which source is running. Request handlers therefore never wait on the network, and Massive usage does not grow with the number of clients.

| File (`backend/app/market/`) | Contents |
|---|---|
| `models.py` | `PriceUpdate` |
| `cache.py` | `PriceCache` |
| `interface.py` | `MarketDataSource`, `normalize_ticker` |
| `factory.py` | `create_market_data_source` |
| `simulator.py`, `seed_prices.py` | Simulator |
| `massive_client.py` | `MassiveDataSource` |
| `stream.py` | SSE router |

## 2. Using the API

```python
from app.market import PriceCache, create_market_data_source, create_stream_router

cache = PriceCache()
source = create_market_data_source(cache)

await source.start(tracked_tickers)  # in the FastAPI lifespan
app.include_router(create_stream_router(cache))

update = cache.get("AAPL")       # PriceUpdate | None
price = cache.get_price("AAPL")  # float | None
prices = cache.get_all()         # dict[str, PriceUpdate]

await source.add_ticker("PYPL")
await source.remove_ticker("PYPL")
await source.stop()              # lifespan shutdown
```

Register the stream router **before** mounting the static frontend at `/`. Call `create_stream_router` once per process: the module reuses one router object.

### Rules for the rest of the backend

1. **Tracked set = watchlist ∪ open positions.** Pass the union to `start`. When a ticker leaves the watchlist, call `remove_ticker` only if no position is held. When a position closes, call it only if the ticker is not on the watchlist. Otherwise holdings lose their price.
2. **A price can be `None`** (just added, unknown symbol, or an upstream failure). Reject the trade with a clear error; never fill at 0. For valuation, fall back to the position's `avg_cost`.
3. **Trading an untracked ticker:** call `add_ticker` first. With Massive the price may arrive only on the next poll.
4. Use `normalize_ticker` on every ticker from users or the LLM, before storing it.
5. Fill trades at `cache.get_price(ticker)` as read on the server, never at a price sent by the client.

## 3. Data model (`models.py`)

Adds `prev_close` and the day-change values derived from it. `change`, `change_percent` and `direction` keep their meaning (versus the previous update) and drive the price flash.

```python
"""Data models for market data."""

from __future__ import annotations

import time
from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class PriceUpdate:
    """Immutable snapshot of a single ticker's price at a point in time."""

    ticker: str
    price: float
    previous_price: float
    timestamp: float = field(default_factory=time.time)  # Unix seconds
    prev_close: float | None = None  # Reference for daily change

    @property
    def change(self) -> float:
        return round(self.price - self.previous_price, 4)

    @property
    def change_percent(self) -> float:
        if self.previous_price == 0:
            return 0.0
        return round((self.price - self.previous_price) / self.previous_price * 100, 4)

    @property
    def day_change(self) -> float | None:
        if not self.prev_close:
            return None
        return round(self.price - self.prev_close, 4)

    @property
    def day_change_percent(self) -> float | None:
        if not self.prev_close:
            return None
        return round((self.price - self.prev_close) / self.prev_close * 100, 4)

    @property
    def direction(self) -> str:
        if self.price > self.previous_price:
            return "up"
        if self.price < self.previous_price:
            return "down"
        return "flat"

    def to_dict(self) -> dict:
        return {
            "ticker": self.ticker,
            "price": self.price,
            "previous_price": self.previous_price,
            "timestamp": self.timestamp,
            "change": self.change,
            "change_percent": self.change_percent,
            "direction": self.direction,
            "prev_close": self.prev_close,
            "day_change": self.day_change,
            "day_change_percent": self.day_change_percent,
        }
```

| Source | `prev_close` |
|---|---|
| Massive snapshot | `prev_day.close` |
| Massive end of day | Close of the trading day before the latest one |
| Simulator | The ticker's starting price in this run |

## 4. Price cache (`cache.py`)

Only `update` and `remove` change; the other methods stay as they are. `update` takes an optional `prev_close`, and `None` keeps the stored value.

```python
    def update(
        self,
        ticker: str,
        price: float,
        timestamp: float | None = None,
        prev_close: float | None = None,
    ) -> PriceUpdate:
        with self._lock:
            prev = self._prices.get(ticker)
            if prev_close is None and prev:
                prev_close = prev.prev_close

            update = PriceUpdate(
                ticker=ticker,
                price=round(price, 2),
                previous_price=prev.price if prev else round(price, 2),
                timestamp=timestamp or time.time(),
                prev_close=round(prev_close, 2) if prev_close else None,
            )
            self._prices[ticker] = update
            self._version += 1
            return update

    def remove(self, ticker: str) -> None:
        with self._lock:
            if self._prices.pop(ticker, None) is not None:
                self._version += 1
```

`version` increases on every change, so the SSE loop can skip sending when nothing happened. The lock makes the cache safe to use from worker threads.

## 5. Source interface (`interface.py`)

The five methods are unchanged. `normalize_ticker` is new, so both sources and the API layer treat symbols the same way.

```python
"""Abstract interface for market data sources."""

from __future__ import annotations

from abc import ABC, abstractmethod


def normalize_ticker(ticker: str) -> str:
    return ticker.strip().upper()


class MarketDataSource(ABC):
    """Pushes prices into a PriceCache on its own schedule."""

    @abstractmethod
    async def start(self, tickers: list[str]) -> None:
        """Start the background task. Call exactly once.

        Must not raise because of an upstream data failure.
        """

    @abstractmethod
    async def stop(self) -> None:
        """Stop the background task. Safe to call more than once."""

    @abstractmethod
    async def add_ticker(self, ticker: str) -> None:
        """Track a ticker. No-op if already tracked."""

    @abstractmethod
    async def remove_ticker(self, ticker: str) -> None:
        """Stop tracking a ticker and remove it from the cache."""

    @abstractmethod
    def get_tickers(self) -> list[str]:
        """Return the tracked tickers."""
```

Both implementations apply `normalize_ticker` in `start` (dropping duplicates), `add_ticker` and `remove_ticker`. It does not validate that a symbol exists. The API layer should check the format (for example `^[A-Z][A-Z.]{0,9}$`). The simulator accepts any symbol; Massive simply returns no data for an unknown one.

### Factory (`factory.py`, unchanged)

```python
def create_market_data_source(price_cache: PriceCache) -> MarketDataSource:
    api_key = os.environ.get("MASSIVE_API_KEY", "").strip()
    if api_key:
        return MassiveDataSource(api_key=api_key, price_cache=price_cache)
    return SimulatorDataSource(price_cache=price_cache)
```

The choice is made once, when this is called, so load `.env` first. A bad key does **not** fall back to the simulator: silently showing invented prices to someone who asked for real data would mislead. The app starts, logs the errors and shows no prices.

## 6. Massive source (`massive_client.py`)

Two modes:

- **Snapshot** (default): one Full Market Snapshot request per poll.
- **End of day:** entered automatically when the snapshot is rejected as `NOT_AUTHORIZED` (free plan). It loads the last two trading days with the Daily Market Summary (usually 2 requests, a few more around holidays), keeps those whole-market results in memory, and refreshes hourly. Adding a ticker is then instant and costs no request. Prices do not move within a day.

The `NOT_AUTHORIZED` body text has not been confirmed with a real free key (`MASSIVE_API.md` section 7). If it differs, the error is logged on each poll and no mode switch happens; check this first.

```python
"""Massive (Polygon.io) API client for real market data."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from massive import RESTClient
from massive.exceptions import BadResponse

from .cache import PriceCache
from .interface import MarketDataSource, normalize_ticker

logger = logging.getLogger(__name__)

EOD_REFRESH_SECONDS = 3600.0
EOD_RETRY_SECONDS = 60.0
EOD_MAX_LOOKBACK_DAYS = 10


class MassiveDataSource(MarketDataSource):
    """Polls Massive and writes to the PriceCache.

    Free keys allow 5 requests/minute, so the default interval is 15 s.
    Paid keys can use 2-5 s.
    """

    def __init__(self, api_key: str, price_cache: PriceCache, poll_interval: float = 15.0) -> None:
        self._api_key = api_key
        self._cache = price_cache
        self._interval = poll_interval
        self._tickers: list[str] = []
        self._task: asyncio.Task | None = None
        self._client: RESTClient | None = None
        self._eod_mode = False
        self._eod_bars: list[dict] = []  # [latest, prior], each {ticker: bar}
        self._eod_next_fetch = 0.0

    async def start(self, tickers: list[str]) -> None:
        # retries=0: client retries would spend the rate limit; the next poll retries
        self._client = RESTClient(api_key=self._api_key, retries=0)
        self._tickers = list(dict.fromkeys(normalize_ticker(t) for t in tickers))
        await self._poll_once()
        self._task = asyncio.create_task(self._poll_loop(), name="massive-poller")

    async def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None
        self._client = None

    async def add_ticker(self, ticker: str) -> None:
        ticker = normalize_ticker(ticker)
        if ticker not in self._tickers:
            self._tickers.append(ticker)
            if self._eod_mode:
                self._publish_eod([ticker])

    async def remove_ticker(self, ticker: str) -> None:
        ticker = normalize_ticker(ticker)
        if ticker in self._tickers:
            self._tickers.remove(ticker)
        self._cache.remove(ticker)

    def get_tickers(self) -> list[str]:
        return list(self._tickers)

    async def _poll_loop(self) -> None:
        while True:
            await asyncio.sleep(self._interval)
            await self._poll_once()

    async def _poll_once(self) -> None:
        if not self._tickers or not self._client:
            return  # also essential: an empty ticker list requests the whole market
        try:
            if self._eod_mode:
                await self._poll_eod()
            else:
                await self._poll_snapshot()
        except BadResponse as e:
            if not self._eod_mode and "NOT_AUTHORIZED" in str(e):
                logger.warning("Plan has no snapshot access; using end-of-day prices")
                self._eod_mode = True
                await self._poll_once()
            else:
                logger.error("Massive request rejected: %s", e)
        except Exception as e:  # rate limit, network, server errors
            logger.error("Massive poll failed: %s", e)

    # --- Snapshot mode ---

    async def _poll_snapshot(self) -> None:
        # market_type must be the string; the enum builds a wrong URL
        snapshots = await asyncio.to_thread(
            self._client.get_snapshot_all, "stocks", list(self._tickers)
        )
        for snap in snapshots:
            # The ticker may have been removed while the request was in flight
            if snap.ticker not in self._tickers:
                continue
            try:
                self._publish_snapshot(snap)
            except (AttributeError, TypeError, ValueError) as e:
                logger.warning("Skipping snapshot for %s: %s", snap.ticker, e)

    def _publish_snapshot(self, snap) -> None:
        trade, minute, day, prev = snap.last_trade, snap.min, snap.day, snap.prev_day
        prev_close = prev.close if prev else None
        # (price, timestamp in seconds), best first. Trade times are ns, bar times ms.
        candidates = (
            (trade and trade.price, trade and trade.sip_timestamp, 1e9),
            (minute and minute.close, minute and minute.timestamp, 1e3),
            (day and day.close, None, 1),
            (prev_close, None, 1),
        )
        for price, raw_ts, divisor in candidates:
            if price:  # skips None and 0
                timestamp = raw_ts / divisor if raw_ts else None  # None = now
                self._cache.update(snap.ticker, price, timestamp, prev_close)
                return

    # --- End-of-day mode ---

    async def _poll_eod(self) -> None:
        if time.monotonic() < self._eod_next_fetch:
            return
        self._eod_next_fetch = time.monotonic() + EOD_RETRY_SECONDS
        today = datetime.now(ZoneInfo("America/New_York")).date()
        bars = await asyncio.to_thread(self._fetch_eod, today)
        if bars:
            self._eod_bars = bars
            self._eod_next_fetch = time.monotonic() + EOD_REFRESH_SECONDS
            self._publish_eod(list(self._tickers))

    def _fetch_eod(self, today: date) -> list[dict]:
        """Last two trading days before `today`, newest first. Blocking."""
        found: list[dict] = []
        day = today
        for _ in range(EOD_MAX_LOOKBACK_DAYS):
            day -= timedelta(days=1)
            if day.weekday() >= 5:
                continue
            bars = self._client.get_grouped_daily_aggs(day.isoformat())
            if bars:
                found.append({b.ticker: b for b in bars})
                if len(found) == 2:
                    break
        return found

    def _publish_eod(self, tickers: list[str]) -> None:
        if not self._eod_bars:
            return
        latest = self._eod_bars[0]
        prior = self._eod_bars[1] if len(self._eod_bars) > 1 else {}
        for ticker in tickers:
            bar = latest.get(ticker)
            if bar and bar.close:
                before = prior.get(ticker)
                self._cache.update(
                    ticker,
                    bar.close,
                    bar.timestamp / 1000 if bar.timestamp else None,
                    before.close if before else None,
                )
```

An hourly refresh of unchanged data re-sends the same price, which shows as `flat`.

On Windows, `zoneinfo` may need the `tzdata` package; confirm the IANA database is also present in the Docker image.

## 7. Simulator source

Two changes to `SimulatorDataSource` to meet this contract:

1. Apply `normalize_ticker` in `start`, `add_ticker` and `remove_ticker`.
2. When seeding the cache in `start` and `add_ticker`, pass `prev_close=price`. Later ticks pass nothing, so the cache keeps it.

See `MARKET_SIMULATOR.md`.

## 8. SSE stream (`stream.py`)

`GET /api/stream/prices`. The server checks the cache every 500 ms and, when `version` has changed, sends **one event holding all tracked tickers**, keyed by symbol:

```
retry: 1000

data: {"AAPL": {"ticker": "AAPL", "price": 190.5, "previous_price": 190.42, "timestamp": 1796131200.0, "change": 0.08, "change_percent": 0.042, "direction": "up", "prev_close": 190.0, "day_change": 0.5, "day_change_percent": 0.2632}}
```

- Each event is a full snapshot: the client should drop tickers that are no longer in it. To make removing the last ticker work, send `{}` too (remove the current `if prices:` guard).
- With Massive, events come only on each poll (15 s, or hourly in end-of-day mode). Add a comment line (`: keepalive`) about every 15 s of silence so proxies do not close the connection.
- A green connection dot means the stream is connected, not that prices are fresh. Use `timestamp` to show data age.

## 9. Testing

| Area | Test |
|---|---|
| Parsing | Build objects with `TickerSnapshot.from_dict(sample_json)`. A bare `MagicMock` invents any attribute, which is how gap 1 passed all 73 tests |
| URL | Stub `client._get` and assert the path is `/v2/snapshot/locale/us/markets/stocks/tickers` |
| Fallbacks | No `lastTrade`; zeroed bars; only `prevDay` |
| Mode switch | Snapshot raises `BadResponse('{"status":"NOT_AUTHORIZED"}')`, then grouped bars are published |
| Race | Remove a ticker during a fetch; it stays out of the cache |
| Contract | Run the same add/remove/normalise tests on both sources |
| Cache | `remove` bumps `version`; `prev_close` persists across updates |

Existing Massive tests that mock `last_trade.timestamp` or patch `_fetch_snapshots` will need updating when these changes are applied.
