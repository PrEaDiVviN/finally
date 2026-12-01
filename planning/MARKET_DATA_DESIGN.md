# Market Data Backend — Detailed Design

Implementation-ready design for everything under `backend/app/market/`: the unified API, the price cache, the GBM simulator, the Massive (formerly Polygon.io) client, the SSE stream, and how the rest of the backend wires them in.

## 0. Status and sources

- **This document is the target.** It brings together `MARKET_INTERFACE.md`, `MARKET_SIMULATOR.md` and `MASSIVE_API.md` and replaces `archive/MARKET_DATA_DESIGN.md`, which described the first version and its bugs. Where these documents disagree, this one wins.
- **Not yet applied.** `backend/app/market/` still holds the first version. Section 13 lists the changes file by file.
- **Verified (December 2026):**
  - Every module listing in sections 4–10 was run as a prototype against the backend's locked `massive` 2.2.0.
  - The tests in section 12 pass: 21 new tests, plus the 66 existing tests that do not depend on removed internals.
  - `ruff` passes.
  - A FastAPI `TestClient` smoke test of section 11 passed (start, add a ticker, reject a bad symbol, stop).
  - The `massive` facts used here (attribute names, URL building, error classes, `retries`) were checked against the installed package.
- **Not verified:** no request was made to the live Massive API. Section 8.7 lists the items that need a real key.

## 1. Requirements (from `PLAN.md`)

| Requirement | Where it is met |
|---|---|
| Simulator by default, Massive when `MASSIVE_API_KEY` is set and non-empty | `factory.py` (§9) |
| One interface; downstream code does not depend on the source | `MarketDataSource` + `PriceCache` (§4–6) |
| GBM, ~500 ms updates, correlated moves, occasional 2–5% events, realistic seed prices | `simulator.py` (§7) |
| Massive REST polling for the union of watched tickers; 15 s on free tier, 2–15 s paid | `massive_client.py` (§8), `MASSIVE_POLL_INTERVAL` (§9) |
| Shared cache: latest price, previous price, timestamp | `PriceCache` (§5) |
| `GET /api/stream/prices`: ticker, price, previous price, timestamp, direction, ~500 ms | `stream.py` (§10) |
| Watchlist shows **daily change %** (PLAN §10) | `prev_close` / `day_change_percent` (§4) |
| Dynamic watchlist, also driven by the LLM | `add_ticker` / `remove_ticker` / `sync_tickers` (§6, §11) |

## 2. Architecture

```
               create_market_data_source(cache)        reads MASSIVE_API_KEY
                             │
                 MarketDataSource (ABC)
             ┌───────────────┴────────────────┐
   SimulatorDataSource                MassiveDataSource
     GBM step every 0.5 s               snapshot poll every 15 s (paid plans)
                                        end-of-day, hourly refresh (free plan)
             └───────────────┬────────────────┘
                             ▼ writes
                        PriceCache          (thread-safe, version counter)
                             ▼ reads
   SSE stream · watchlist API · portfolio valuation · trade execution · LLM context
```

**Rules:**

- Sources write to the cache. Everything else reads the cache.
- No consumer asks a source for a price, and no consumer knows which source is running.
- So request handlers never wait on the network, and Massive usage does not grow with the number of browser tabs.

### Files (`backend/app/market/`)

| File | Contents | Changes from the current code |
|---|---|---|
| `models.py` | `PriceUpdate` | Adds `prev_close`, `day_change`, `day_change_percent` |
| `cache.py` | `PriceCache` | `update(prev_close=)`; `remove` bumps `version`; `version` is read under the lock |
| `interface.py` | `MarketDataSource`, `normalize_ticker`, `is_valid_ticker`, `sync_tickers` | Adds the three helpers |
| `seed_prices.py` | Seed prices, GBM parameters, correlation constants | None |
| `simulator.py` | `GBMSimulator`, `SimulatorDataSource`, `default_seed_price` | Normalises tickers; sets `prev_close`; stable prices for unknown tickers; optional `seed` |
| `massive_client.py` | `MassiveDataSource` | Rewritten: correct fields and URL, price fallbacks, end-of-day mode, removal race fixed, `retries=0` |
| `factory.py` | `create_market_data_source` | Adds optional `MASSIVE_POLL_INTERVAL` |
| `stream.py` | `create_stream_router`, `generate_events` | New router per call; sends empty snapshots; keepalive comments |
| `__init__.py` | Re-exports | Exports the new helpers |

### Gaps in the current code that this design fixes

| # | Gap | Effect today | Fix |
|---|---|---|---|
| 1 | Reads `last_trade.timestamp`, which does not exist (it is `sip_timestamp`, in ns) | Every Massive snapshot is skipped, so there are no real prices | §8.4 |
| 2 | Passes `SnapshotMarketType.STOCKS` | The client builds `/v2/snapshot/locale/global/markets/SnapshotMarketType.STOCKS/tickers` | §8.3 |
| 3 | Requires `last_trade` | Fails on Starter (no trades in the plan) and during the 3:30 AM reset | §8.4 |
| 4 | Snapshot endpoint only | A free key never gets a price | §8.5 |
| 5 | No previous close | The daily change % cannot be shown | §4 |
| 6 | `cache.remove` does not bump `version` | SSE does not push a removal until some other price changes | §5 |
| 7 | Simulator does not normalise tickers | `"aapl"` and `"AAPL"` become two tickers | §7 |
| 8 | A poll in flight re-adds a removed ticker | The removed ticker comes back and stays | §8.3 |
| 9 | Module-level SSE router | A second `create_stream_router` call registers the route twice | §10 |
| 10 | Unknown tickers start at `random.uniform` | The same ticker gets a new price after a restart or a re-add | §7 |

## 3. Using the unified API

```python
from app.market import (
    PriceCache, create_market_data_source, create_stream_router,
    normalize_ticker, is_valid_ticker, sync_tickers,
)

cache = PriceCache()
source = create_market_data_source(cache)   # simulator or Massive, by environment

await source.start(["AAPL", "MSFT", "NVDA"])  # in the FastAPI lifespan
app.include_router(create_stream_router(cache))

cache.get("AAPL")        # PriceUpdate | None
cache.get_price("AAPL")  # float | None
cache.get_all()          # dict[str, PriceUpdate]

await source.add_ticker("PYPL")
await source.remove_ticker("PYPL")
await sync_tickers(source, watchlist | held)  # preferred over add/remove by hand
await source.stop()                            # lifespan shutdown
```

`cache.get("AAPL").to_dict()` gives:

```python
{
    "ticker": "AAPL", "price": 190.5, "previous_price": 190.42,
    "timestamp": 1796131200.0,      # Unix seconds, the time of the data
    "change": 0.08, "change_percent": 0.042, "direction": "up",   # vs previous update: drives the flash
    "prev_close": 189.0, "day_change": 1.5, "day_change_percent": 0.7937,  # drives "daily change %"
}
```

### Rules for the rest of the backend

1. **Tracked set = watchlist ∪ open positions.** After any watchlist change or trade, call `sync_tickers(source, watchlist | positions)`. A held ticker removed from the watchlist then keeps its price, which settles E2E TC-17 in favour of its first option.
2. **A price can be `None`.** This happens just after an add on Massive, for an unknown symbol, or after an upstream failure.
   - Trades: reject with a clear error. Never fill at 0.
   - Valuation: fall back to the position's `avg_cost`.
3. **Normalise every ticker** from users or the LLM with `normalize_ticker`, then check it with `is_valid_ticker` before storing it.
4. **Fill trades at `cache.get_price(ticker)`, read on the server.** Never use a price sent by the client.
5. **Do not call `add_ticker` before `start`.** The simulator ignores it, and the lifespan starts the source before serving requests.

## 4. Data model — `models.py`

`change`, `change_percent` and `direction` compare against the previous update and drive the price flash. `day_*` compare against `prev_close` and drive the watchlist's daily change.

```python
"""Data models for market data."""

from __future__ import annotations

import time
from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class PriceUpdate:
    """Immutable snapshot of one ticker's price at a point in time."""

    ticker: str
    price: float
    previous_price: float
    timestamp: float = field(default_factory=time.time)  # Unix seconds
    prev_close: float | None = None  # Reference price for the daily change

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
| Massive, snapshot mode | `prev_day.close` |
| Massive, end-of-day mode | Close of the trading day before the latest one |
| Simulator | The ticker's start price in this run ("daily" means "since start") |

Notes on the model:

- It is frozen, so it is safe to share across tasks and threads.
- The derived values are properties, so they can never disagree with `price`.

## 5. Price cache — `cache.py`

```python
"""Thread-safe in-memory price cache."""

from __future__ import annotations

import time
from threading import Lock

from .models import PriceUpdate


class PriceCache:
    """Latest price per ticker. One source writes; everything else reads."""

    def __init__(self) -> None:
        self._prices: dict[str, PriceUpdate] = {}
        self._lock = Lock()
        self._version = 0  # bumped on every change, including removals

    def update(
        self,
        ticker: str,
        price: float,
        timestamp: float | None = None,
        prev_close: float | None = None,
    ) -> PriceUpdate:
        """Store a new price. prev_close=None keeps the stored reference."""
        with self._lock:
            prev = self._prices.get(ticker)
            if prev_close is None and prev is not None:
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

    def get(self, ticker: str) -> PriceUpdate | None:
        with self._lock:
            return self._prices.get(ticker)

    def get_price(self, ticker: str) -> float | None:
        update = self.get(ticker)
        return update.price if update else None

    def get_all(self) -> dict[str, PriceUpdate]:
        with self._lock:
            return dict(self._prices)

    def remove(self, ticker: str) -> None:
        with self._lock:
            if self._prices.pop(ticker, None) is not None:
                self._version += 1

    @property
    def version(self) -> int:
        with self._lock:
            return self._version

    def __len__(self) -> int:
        with self._lock:
            return len(self._prices)

    def __contains__(self, ticker: str) -> bool:
        with self._lock:
            return ticker in self._prices
```

- **A `threading.Lock`, not an `asyncio.Lock`.** The Massive client runs in worker threads through `asyncio.to_thread`. The critical sections are tiny dictionary operations, so contention is negligible.
- **The `version` counter lets SSE skip unchanged ticks.** Massive changes the cache only every 15 s, but SSE checks every 0.5 s. `remove` bumps the counter too, so removals are pushed at once.
- **The first update for a ticker has `previous_price == price`,** so it shows as `flat`, with no flash.
- **Memory is O(number of tickers).** The cache keeps no history. The frontend builds sparklines from the stream.

## 6. Source interface and helpers — `interface.py`

```python
"""Abstract interface for market data sources, plus ticker helpers."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import Iterable

_TICKER_RE = re.compile(r"^[A-Z][A-Z.]{0,9}$")


def normalize_ticker(ticker: str) -> str:
    return ticker.strip().upper()


def is_valid_ticker(ticker: str) -> bool:
    """Format check only (e.g. AAPL, BRK.B). Does not prove the symbol exists."""
    return bool(_TICKER_RE.match(ticker))


class MarketDataSource(ABC):
    """Pushes prices into a PriceCache on its own schedule.

    Consumers never ask a source for a price; they read the cache.
    """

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


async def sync_tickers(source: MarketDataSource, wanted: Iterable[str]) -> None:
    """Make the source track exactly `wanted` (watchlist ∪ open positions)."""
    wanted_set = {normalize_ticker(t) for t in wanted}
    current = set(source.get_tickers())
    for ticker in sorted(wanted_set - current):
        await source.add_ticker(ticker)
    for ticker in sorted(current - wanted_set):
        await source.remove_ticker(ticker)
```

Contract for both implementations:

- **Normalisation:** `start` (dropping duplicates), `add_ticker` and `remove_ticker` all apply `normalize_ticker`. `get_tickers` keeps insertion order.
- **Unknown symbols:** neither source checks that a symbol exists. The simulator invents a price; Massive simply returns no data for it.
- **`sync_tickers`:** it is the only place that decides which tickers to drop. That keeps the watchlist-versus-positions rule out of individual routes.

## 7. Simulator — `simulator.py`

### 7.1 Model

Each tick, for each ticker:

```
S(t+dt) = S(t) * exp((mu - sigma²/2) * dt + sigma * sqrt(dt) * Z)
dt = 0.5 / (252 * 6.5 * 3600) ≈ 8.48e-8   (one 500 ms tick in trading years)
```

- **Always positive:** the exponential keeps prices above zero.
- **Scales with price:** moves are percentage moves, so a $25 stock and an $800 stock behave alike.
- **Tick size:** one standard deviation for AAPL at $190 is about 1.2 cents per tick.
- **Precision:** prices keep full precision inside the simulator and are rounded to cents only on output.
- **Correlated draws:** `Z = L @ z`, where `L` is the Cholesky factor of the correlation matrix and `z` are independent normal draws.

| Pair | Correlation |
|---|---|
| Two tech tickers (AAPL, GOOGL, MSFT, AMZN, META, NVDA, NFLX) | 0.6 |
| JPM and V | 0.5 |
| Any pair involving TSLA, all other pairs, unknown tickers | 0.3 |

**The matrix is always valid.** It equals 0.3 everywhere, plus a non-negative block per sector, plus a positive diagonal remainder. So it is positive definite for any set of tickers, and `np.linalg.cholesky` cannot fail. Re-check this if you change the coefficients.

**Random events:**

- After the GBM step, each ticker has a 0.001 chance per tick of a uniform 2–5% shock, up or down.
- With 10 tickers at 2 ticks/s, that is about one event every 50 s.
- **The shocks dominate long-run behaviour.** In a measured 200,000-tick run, annualised volatility was about 3.8 with shocks, against about 0.2 without. Sector correlations also wash out.
- This suits a lively demo, and `PLAN.md` asks for these events. For calmer charts, lower `event_probability`.

### 7.2 Configuration — `seed_prices.py` (unchanged)

| Ticker | Start | sigma | mu |
|---|---|---|---|
| AAPL | 190 | 0.22 | 0.05 |
| GOOGL | 175 | 0.25 | 0.05 |
| MSFT | 420 | 0.20 | 0.05 |
| AMZN | 185 | 0.28 | 0.05 |
| TSLA | 250 | 0.50 | 0.03 |
| NVDA | 800 | 0.40 | 0.08 |
| META | 500 | 0.30 | 0.05 |
| JPM | 195 | 0.18 | 0.04 |
| V | 280 | 0.17 | 0.04 |
| NFLX | 600 | 0.35 | 0.05 |

Other tickers use `DEFAULT_PARAMS` (`sigma=0.25`, `mu=0.05`) and start at `default_seed_price(ticker)`. The file stays data-only: `SEED_PRICES`, `TICKER_PARAMS`, `DEFAULT_PARAMS`, `CORRELATION_GROUPS`, `INTRA_TECH_CORR`, `INTRA_FINANCE_CORR`, `CROSS_GROUP_CORR` and `TSLA_CORR`.

### 7.3 Code

`GBMSimulator` is pure and synchronous: no asyncio and no cache. `SimulatorDataSource` is the async adapter around it.

```python
"""GBM-based market simulator."""

from __future__ import annotations

import asyncio
import logging
import math
import random
import zlib

import numpy as np

from .cache import PriceCache
from .interface import MarketDataSource, normalize_ticker
from .seed_prices import (
    CORRELATION_GROUPS,
    CROSS_GROUP_CORR,
    DEFAULT_PARAMS,
    INTRA_FINANCE_CORR,
    INTRA_TECH_CORR,
    SEED_PRICES,
    TICKER_PARAMS,
    TSLA_CORR,
)

logger = logging.getLogger(__name__)


def default_seed_price(ticker: str) -> float:
    """Same symbol, same start price across restarts ($50.00-$299.99).

    crc32, not hash(): str hashes are randomised per Python process.
    """
    return 50.0 + (zlib.crc32(ticker.encode()) % 25_000) / 100


class GBMSimulator:
    """Correlated Geometric Brownian Motion. Pure and synchronous.

    S(t+dt) = S(t) * exp((mu - sigma^2/2) * dt + sigma * sqrt(dt) * Z)
    """

    TRADING_SECONDS_PER_YEAR = 252 * 6.5 * 3600  # 5,896,800
    DEFAULT_DT = 0.5 / TRADING_SECONDS_PER_YEAR  # ~8.48e-8 (one 500 ms tick)

    def __init__(
        self,
        tickers: list[str],
        dt: float = DEFAULT_DT,
        event_probability: float = 0.001,
        seed: int | None = None,
    ) -> None:
        self._dt = dt
        self._event_prob = event_probability
        self._rng = random.Random(seed)
        self._np_rng = np.random.default_rng(seed)

        self._tickers: list[str] = []
        self._prices: dict[str, float] = {}
        self._params: dict[str, dict[str, float]] = {}
        self._cholesky: np.ndarray | None = None

        for ticker in tickers:
            self._add_ticker_internal(ticker)
        self._rebuild_cholesky()

    def step(self) -> dict[str, float]:
        """Advance every ticker one tick. Returns {ticker: price rounded to cents}."""
        n = len(self._tickers)
        if n == 0:
            return {}

        z = self._np_rng.standard_normal(n)
        if self._cholesky is not None:
            z = self._cholesky @ z

        result: dict[str, float] = {}
        for i, ticker in enumerate(self._tickers):
            mu = self._params[ticker]["mu"]
            sigma = self._params[ticker]["sigma"]
            drift = (mu - 0.5 * sigma**2) * self._dt
            diffusion = sigma * math.sqrt(self._dt) * z[i]
            self._prices[ticker] *= math.exp(drift + diffusion)

            if self._rng.random() < self._event_prob:
                shock = self._rng.uniform(0.02, 0.05) * self._rng.choice((-1, 1))
                self._prices[ticker] *= 1 + shock
                logger.debug("Random event on %s: %+.1f%%", ticker, shock * 100)

            result[ticker] = round(self._prices[ticker], 2)
        return result

    def add_ticker(self, ticker: str) -> None:
        if ticker in self._prices:
            return
        self._add_ticker_internal(ticker)
        self._rebuild_cholesky()

    def remove_ticker(self, ticker: str) -> None:
        if ticker not in self._prices:
            return
        self._tickers.remove(ticker)
        del self._prices[ticker]
        del self._params[ticker]
        self._rebuild_cholesky()

    def get_price(self, ticker: str) -> float | None:
        return self._prices.get(ticker)

    def get_tickers(self) -> list[str]:
        return list(self._tickers)

    def _add_ticker_internal(self, ticker: str) -> None:
        """Add without rebuilding the Cholesky factor (batch initialisation)."""
        if ticker in self._prices:
            return
        self._tickers.append(ticker)
        self._prices[ticker] = SEED_PRICES.get(ticker) or default_seed_price(ticker)
        self._params[ticker] = dict(TICKER_PARAMS.get(ticker, DEFAULT_PARAMS))

    def _rebuild_cholesky(self) -> None:
        n = len(self._tickers)
        if n <= 1:
            self._cholesky = None
            return
        corr = np.eye(n)
        for i in range(n):
            for j in range(i + 1, n):
                rho = self._pairwise_correlation(self._tickers[i], self._tickers[j])
                corr[i, j] = corr[j, i] = rho
        self._cholesky = np.linalg.cholesky(corr)

    @staticmethod
    def _pairwise_correlation(t1: str, t2: str) -> float:
        tech = CORRELATION_GROUPS["tech"]
        finance = CORRELATION_GROUPS["finance"]
        if t1 == "TSLA" or t2 == "TSLA":
            return TSLA_CORR
        if t1 in tech and t2 in tech:
            return INTRA_TECH_CORR
        if t1 in finance and t2 in finance:
            return INTRA_FINANCE_CORR
        return CROSS_GROUP_CORR


class SimulatorDataSource(MarketDataSource):
    """Runs GBMSimulator.step() every `update_interval` seconds into the cache."""

    def __init__(
        self,
        price_cache: PriceCache,
        update_interval: float = 0.5,
        event_probability: float = 0.001,
        seed: int | None = None,
    ) -> None:
        self._cache = price_cache
        self._interval = update_interval
        self._event_prob = event_probability
        self._seed = seed
        self._sim: GBMSimulator | None = None
        self._task: asyncio.Task | None = None

    async def start(self, tickers: list[str]) -> None:
        tickers = list(dict.fromkeys(normalize_ticker(t) for t in tickers))
        self._sim = GBMSimulator(tickers, event_probability=self._event_prob, seed=self._seed)
        for ticker in tickers:
            self._seed_cache(ticker)
        self._task = asyncio.create_task(self._run_loop(), name="simulator-loop")
        logger.info("Simulator started with %d tickers", len(tickers))

    async def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None

    async def add_ticker(self, ticker: str) -> None:
        ticker = normalize_ticker(ticker)
        if self._sim and ticker not in self._sim.get_tickers():
            self._sim.add_ticker(ticker)
            self._seed_cache(ticker)

    async def remove_ticker(self, ticker: str) -> None:
        ticker = normalize_ticker(ticker)
        if self._sim:
            self._sim.remove_ticker(ticker)
        self._cache.remove(ticker)

    def get_tickers(self) -> list[str]:
        return self._sim.get_tickers() if self._sim else []

    def _seed_cache(self, ticker: str) -> None:
        price = self._sim.get_price(ticker) if self._sim else None
        if price is not None:
            # The start price is the simulator's "previous close"
            self._cache.update(ticker, price, prev_close=price)

    async def _run_loop(self) -> None:
        while True:
            try:
                if self._sim:
                    for ticker, price in self._sim.step().items():
                        self._cache.update(ticker, price)
            except Exception:
                logger.exception("Simulator step failed")
            await asyncio.sleep(self._interval)
```

### 7.4 Behaviour

| Call | Effect |
|---|---|
| `start(tickers)` | Builds the engine, writes every start price to the cache with `prev_close`, then starts the loop. SSE has data on its first tick. |
| `add_ticker(t)` | Adds the ticker, rebuilds the Cholesky factor (O(n³), negligible below about 50 tickers) and writes a price at once. A new ticker has a price immediately, which E2E TC-14 relies on. |
| `remove_ticker(t)` | Removes it from the engine and the cache. |
| `stop()` | Cancels and awaits the loop. Safe to call twice. |
| Exception in `step` | Logged; the loop continues. |

Other properties of the simulator:

- **Runs on the event loop.** A step is microseconds of work, so no thread is needed, and `step` and `add_ticker` can never interleave.
- **`seed`** makes the engine reproducible for unit tests. E2E tests should still not assert exact live prices.
- **`dt` is independent of `update_interval`.** Shortening the interval speeds up simulated time.

## 8. Massive source — `massive_client.py`

### 8.1 What the plans allow

| Plan | Data | Snapshot endpoints | `lastTrade` in a snapshot | Daily Market Summary |
|---|---|---|---|---|
| Basic (free) | End of day | **No** | No | Yes |
| Starter | 15 min delayed | Yes | No | Yes |
| Developer | 15 min delayed | Yes | Yes | Yes |
| Advanced | Real time | Yes | Yes | Yes |

Free keys get 5 requests per minute. The `massive` client is synchronous (urllib3), so every call goes through `asyncio.to_thread`.

### 8.2 Two modes

```
            start()
              │
              ▼
   ┌───────────────────────┐  BadResponse containing NOT_AUTHORIZED   ┌───────────────────────────┐
   │ Snapshot mode         │ ───────────────────────────────────────► │ End-of-day mode           │
   │ 1 request per poll    │                                          │ 2 grouped-daily requests, │
   │ GET /v2/snapshot/...  │                                          │ refreshed hourly          │
   └───────────────────────┘                                          └───────────────────────────┘
```

**Snapshot mode** (default) makes one Full Market Snapshot request per poll for all tracked tickers:

```
GET /v2/snapshot/locale/us/markets/stocks/tickers?tickers=AAPL,MSFT
```

**End-of-day mode** is entered once, when a snapshot is rejected as `NOT_AUTHORIZED` (free plan):

- It loads the last two trading days with the Daily Market Summary (`GET /v2/aggs/grouped/locale/us/market/stocks/{date}`).
  - Weekends are skipped without a request, and holidays return `[]`.
  - It is usually 2 requests.
- It keeps those whole-market results in memory, so adding a ticker is instant and free.
- It refreshes hourly, or retries after 60 s on failure.
- Prices do not move within a day. For a demo, the simulator is the better choice on a free key.

### 8.3 Code

```python
"""Massive (formerly Polygon.io) REST poller for real market data."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from massive import RESTClient
from massive.exceptions import BadResponse
from massive.rest.models import TickerSnapshot

from .cache import PriceCache
from .interface import MarketDataSource, normalize_ticker

logger = logging.getLogger(__name__)

NEW_YORK = ZoneInfo("America/New_York")
EOD_REFRESH_SECONDS = 3600.0
EOD_RETRY_SECONDS = 60.0
EOD_MAX_LOOKBACK_DAYS = 10


class MassiveDataSource(MarketDataSource):
    """Polls Massive and writes to the PriceCache.

    Snapshot mode (paid plans): one Full Market Snapshot request per poll.
    End-of-day mode (free plan): entered when the snapshot is NOT_AUTHORIZED;
    two Daily Market Summary requests, refreshed hourly.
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
        # retries=0: urllib3 retries would spend the free 5/min budget.
        # The next poll is the retry.
        self._client = RESTClient(api_key=self._api_key, retries=0)
        self._tickers = list(dict.fromkeys(normalize_ticker(t) for t in tickers))
        await self._poll_once()
        self._task = asyncio.create_task(self._poll_loop(), name="massive-poller")
        logger.info("Massive poller started: %d tickers, %.1fs", len(self._tickers), self._interval)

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
                self._publish_eod([ticker])  # already in memory: no request

    async def remove_ticker(self, ticker: str) -> None:
        ticker = normalize_ticker(ticker)
        if ticker in self._tickers:
            self._tickers.remove(ticker)
        self._cache.remove(ticker)

    def get_tickers(self) -> list[str]:
        return list(self._tickers)

    # --- Polling ---

    async def _poll_loop(self) -> None:
        while True:
            await asyncio.sleep(self._interval)
            await self._poll_once()

    async def _poll_once(self) -> None:
        # Never request with an empty list: that returns the whole market
        if not self._tickers or not self._client:
            return
        try:
            if self._eod_mode:
                await self._poll_eod()
            else:
                await self._poll_snapshot()
        except BadResponse as e:  # 4xx: key or plan problem; message is the body
            if not self._eod_mode and "NOT_AUTHORIZED" in str(e):
                logger.warning("Plan has no snapshot access; switching to end-of-day prices")
                self._eod_mode = True
                await self._poll_once()
            else:
                logger.error("Massive request rejected: %s", e)
        except Exception as e:  # 429 (MaxRetryError), 5xx, network, timeouts
            logger.error("Massive poll failed: %s", e)

    # --- Snapshot mode ---

    async def _poll_snapshot(self) -> None:
        # "stocks" must be the string: the SnapshotMarketType enum builds a wrong URL
        snapshots = await asyncio.to_thread(
            self._client.get_snapshot_all, "stocks", list(self._tickers)
        )
        for snap in snapshots:
            if snap.ticker not in self._tickers:
                continue  # removed while the request was in flight
            try:
                self._publish_snapshot(snap)
            except (AttributeError, TypeError, ValueError) as e:
                logger.warning("Skipping snapshot for %s: %s", snap.ticker, e)

    def _publish_snapshot(self, snap: TickerSnapshot) -> None:
        trade, minute, day, prev = snap.last_trade, snap.min, snap.day, snap.prev_day
        prev_close = prev.close if prev else None
        # (price, raw timestamp, divisor to seconds), best first.
        # Trade times are nanoseconds, minute-bar times milliseconds.
        candidates = (
            (trade and trade.price, trade and trade.sip_timestamp, 1e9),
            (minute and minute.close, minute and minute.timestamp, 1e3),
            (day and day.close, None, 1),
            (prev_close, None, 1),
        )
        for price, raw_ts, divisor in candidates:
            if price:  # skips None and the zeros seen after the 3:30 AM reset
                timestamp = raw_ts / divisor if raw_ts else None  # None means now
                self._cache.update(snap.ticker, price, timestamp, prev_close)
                return

    # --- End-of-day mode ---

    async def _poll_eod(self) -> None:
        if time.monotonic() < self._eod_next_fetch:
            return  # loop still wakes every interval, but spends no request
        self._eod_next_fetch = time.monotonic() + EOD_RETRY_SECONDS
        today = datetime.now(NEW_YORK).date()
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
                continue  # weekend: skip without spending a request
            bars = self._client.get_grouped_daily_aggs(day.isoformat(), adjusted=True)
            if bars:  # [] for holidays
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

### 8.4 Snapshot parsing

The Python attribute names differ from the JSON, and `last_trade` has **no** `timestamp` attribute.

| JSON | Python (`TickerSnapshot`) | Unit or note |
|---|---|---|
| `lastTrade.p` / `lastTrade.t` | `last_trade.price` / `last_trade.sip_timestamp` | t in nanoseconds; `last_trade` may be `None` |
| `min.c` / `min.t` | `min.close` / `min.timestamp` | t in milliseconds |
| `day.c` | `day.close` | Zero in the 3:30–4:00 AM ET reset window |
| `prevDay.c` | `prev_day.close` | Used as `prev_close` |

The price is the first non-zero value in this order: `last_trade.price`, `min.close`, `day.close`, `prev_day.close`.

| Plan or time of day | What is present | Resulting price |
|---|---|---|
| Developer, Advanced | All fields | `last_trade.price` |
| Starter | No `lastTrade` | `min.close` |
| Reset window | Zeroed `day` and `min` | `prev_day.close` |

Other parsing rules:

- **Match results by `snap.ticker`, never by position.** An unknown symbol may simply be absent from the results.
- **A dropped `timestamp` means "now".** This is the `None` case for the `day` and `prevDay` fallbacks; the cache then stamps the update itself.

### 8.5 Errors

| Situation | Raised by the client (`retries=0`) | Handling |
|---|---|---|
| 401 bad key, 403 plan rejection | `massive.exceptions.BadResponse` (message = body) | Switches mode if the body contains `NOT_AUTHORIZED`; otherwise logs and retries next poll |
| 429, 5xx, network failure, timeout (10 s connect + 10 s read) | urllib3 `MaxRetryError` / `HTTPError` | Logs; next poll |
| 200 without results | Returns `[]` | Nothing published |
| A malformed ticker in a snapshot | Our `AttributeError`/`TypeError`/`ValueError` | That ticker is skipped; the others are still published |

The cache keeps the last good prices through any failure. A bad key does **not** fall back to the simulator: showing invented prices to someone who asked for real data would mislead. The app starts, logs the errors and shows no prices.

### 8.6 Concurrency notes

- **`start` blocks until the first poll returns.** That is at most about 20 s, given the client timeouts, and it means the cache has prices before the first request is served.
- **The ticker list is copied when a request is made.** `add_ticker` during a poll takes effect on the next poll.
- **A removal during a poll is respected.** Results for tickers no longer tracked are dropped (gap 8).
- **`stop` during a poll is safe.** It cancels the awaiting task; the worker thread finishes on its own and its result is discarded.

### 8.7 Check with a real key before relying on it

1. The body of a plan-gated request. The mode switch depends on `NOT_AUTHORIZED` appearing in it. If it differs, the error is logged on every poll and no switch happens.
2. The responses for unknown tickers, weekends, holidays and the unfinished current day.
3. The snapshot timestamp units, and the values between 3:30 and 4:00 AM ET.
4. Confirm that `zoneinfo` finds the IANA database in the Docker image (`python:3.12-slim` has `tzdata`; on Windows, add the `tzdata` package).

## 9. Factory — `factory.py`

```python
"""Choose the market data source from the environment."""

from __future__ import annotations

import logging
import os

from .cache import PriceCache
from .interface import MarketDataSource
from .massive_client import MassiveDataSource
from .simulator import SimulatorDataSource

logger = logging.getLogger(__name__)

DEFAULT_MASSIVE_POLL_SECONDS = 15.0


def create_market_data_source(price_cache: PriceCache) -> MarketDataSource:
    """MASSIVE_API_KEY set and non-empty -> Massive; otherwise the simulator.

    Returns an unstarted source. Read once: load the environment first.
    """
    api_key = os.environ.get("MASSIVE_API_KEY", "").strip()
    if api_key:
        interval = _poll_interval()
        logger.info("Market data source: Massive API (poll every %.1fs)", interval)
        return MassiveDataSource(api_key=api_key, price_cache=price_cache, poll_interval=interval)
    logger.info("Market data source: GBM simulator")
    return SimulatorDataSource(price_cache=price_cache)


def _poll_interval() -> float:
    raw = os.environ.get("MASSIVE_POLL_INTERVAL", "").strip()
    try:
        return max(float(raw), 1.0) if raw else DEFAULT_MASSIVE_POLL_SECONDS
    except ValueError:
        logger.warning("Ignoring invalid MASSIVE_POLL_INTERVAL=%r", raw)
        return DEFAULT_MASSIVE_POLL_SECONDS
```

| Variable | Default | Effect |
|---|---|---|
| `MASSIVE_API_KEY` | empty | Set and non-empty: Massive. Otherwise: simulator. |
| `MASSIVE_POLL_INTERVAL` | `15` | Seconds between snapshot polls (minimum 1). Use 2–5 on paid plans. Optional; add it to `.env.example` as a comment. |

**Load the environment before calling the factory:**

- Docker passes `--env-file .env`.
- For local runs, use `uv run --env-file ../.env uvicorn app.main:app`.
- No `python-dotenv` dependency is needed.

## 10. SSE stream — `stream.py`

```python
"""SSE endpoint for live price updates."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncGenerator

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from .cache import PriceCache
from .models import PriceUpdate

logger = logging.getLogger(__name__)

PUSH_INTERVAL = 0.5
KEEPALIVE_SECONDS = 15.0


def create_stream_router(price_cache: PriceCache) -> APIRouter:
    """Router with GET /api/stream/prices. A new router per call."""
    router = APIRouter(prefix="/api/stream", tags=["streaming"])

    @router.get("/prices")
    async def stream_prices(request: Request) -> StreamingResponse:
        return StreamingResponse(
            generate_events(price_cache, request),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    return router


def format_prices_event(prices: dict[str, PriceUpdate]) -> str:
    payload = {ticker: update.to_dict() for ticker, update in prices.items()}
    return f"data: {json.dumps(payload)}\n\n"


async def generate_events(
    price_cache: PriceCache,
    request: Request,
    interval: float = PUSH_INTERVAL,
    keepalive: float = KEEPALIVE_SECONDS,
) -> AsyncGenerator[str, None]:
    """Push a full snapshot whenever the cache version changes."""
    yield "retry: 1000\n\n"
    last_version = -1
    last_sent = time.monotonic()
    client = request.client.host if request.client else "unknown"
    logger.info("SSE client connected: %s", client)
    try:
        while not await request.is_disconnected():
            version = price_cache.version
            if version != last_version:
                last_version = version
                # Sent even when empty, so removing the last ticker reaches the client
                yield format_prices_event(price_cache.get_all())
                last_sent = time.monotonic()
            elif time.monotonic() - last_sent >= keepalive:
                yield ": keepalive\n\n"
                last_sent = time.monotonic()
            await asyncio.sleep(interval)
    finally:
        logger.info("SSE client disconnected: %s", client)
```

### Wire format

```
retry: 1000

data: {"AAPL": {"ticker": "AAPL", "price": 190.5, "previous_price": 190.42, "timestamp": 1796131200.0, "change": 0.08, "change_percent": 0.042, "direction": "up", "prev_close": 190.0, "day_change": 0.5, "day_change_percent": 0.2632}, "MSFT": {...}}

: keepalive

```

How the stream behaves:

- **One unnamed event holds a full snapshot of all tracked tickers.** The client replaces its state with it, so tickers missing from the event have been removed. `data: {}` means nothing is tracked.
- **Cadence follows the source.** With the simulator there is an event about every 0.5 s. With Massive there is one per poll, and a `: keepalive` comment after 15 s of silence so proxies keep the connection open.
- **`retry: 1000`** makes `EventSource` reconnect 1 s after a drop.
- **The connection dot is not a freshness signal.** Green means the stream is connected, not that prices are fresh; use `timestamp` to show data age.
- **The generator does not swallow `CancelledError`.** Its `finally` only logs.

### Frontend consumption (sketch)

```ts
type PriceUpdate = {
  ticker: string; price: number; previous_price: number; timestamp: number;
  change: number; change_percent: number; direction: "up" | "down" | "flat";
  prev_close: number | null; day_change: number | null; day_change_percent: number | null;
};

const es = new EventSource("/api/stream/prices");
es.onopen = () => setStatus("connected");
es.onerror = () =>
  setStatus(es.readyState === EventSource.CLOSED ? "disconnected" : "reconnecting");
es.onmessage = (e) => {
  const snapshot: Record<string, PriceUpdate> = JSON.parse(e.data);
  setPrices(snapshot); // replace, don't merge: removed tickers disappear
  for (const u of Object.values(snapshot)) {
    // Append to the sparkline only for new data; one event repeats unchanged tickers
    appendSparklinePoint(u.ticker, u.timestamp, u.price);
    if (u.direction !== "flat") flash(u.ticker, u.direction);
  }
};
```

`appendSparklinePoint` should ignore a point whose `timestamp` equals the last one stored for that ticker.

## 11. FastAPI integration (`backend/app/main.py`)

```python
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles

from app.market import (
    MarketDataSource, PriceCache, create_market_data_source, create_stream_router,
    is_valid_ticker, normalize_ticker, sync_tickers,
)

price_cache = PriceCache()  # no I/O; needed before the lifespan to build the router


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init()  # lazy schema creation and seed
    source = create_market_data_source(price_cache)
    app.state.price_cache = price_cache
    app.state.market_source = source
    await source.start(sorted(db.watchlist_tickers() | db.position_tickers()))
    yield
    await source.stop()


app = FastAPI(title="FinAlly", lifespan=lifespan)
app.include_router(create_stream_router(price_cache))
# ... other /api routers ...
app.mount("/", StaticFiles(directory="static", html=True), name="static")  # last


def get_price_cache(request: Request) -> PriceCache:
    return request.app.state.price_cache


def get_market_source(request: Request) -> MarketDataSource:
    return request.app.state.market_source
```

`db.*` stands for the database layer, which this document does not design. Register every API router before the static mount at `/`, or the mount will shadow them.

### Watchlist routes

```python
@router.post("/api/watchlist")
async def add_to_watchlist(
    body: WatchlistAdd,
    source: MarketDataSource = Depends(get_market_source),
    cache: PriceCache = Depends(get_price_cache),
):
    ticker = normalize_ticker(body.ticker)
    if not is_valid_ticker(ticker):
        raise HTTPException(400, f"Invalid ticker: {body.ticker!r}")
    db.add_watchlist(ticker)  # duplicate = no-op (UNIQUE(user_id, ticker))
    await sync_tickers(source, db.watchlist_tickers() | db.position_tickers())
    return {"ticker": ticker, "price": cache.get_price(ticker)}  # price may be None on Massive


@router.delete("/api/watchlist/{ticker}")
async def remove_from_watchlist(ticker: str, source: MarketDataSource = Depends(get_market_source)):
    db.remove_watchlist(normalize_ticker(ticker))
    # Still tracked if a position is held: the positions table keeps a live price
    await sync_tickers(source, db.watchlist_tickers() | db.position_tickers())
    return {"status": "ok"}
```

### Trade execution and valuation

```python
@router.post("/api/portfolio/trade")
async def trade(
    body: TradeRequest,
    source: MarketDataSource = Depends(get_market_source),
    cache: PriceCache = Depends(get_price_cache),
):
    ticker = normalize_ticker(body.ticker)
    if not is_valid_ticker(ticker):
        raise HTTPException(400, f"Invalid ticker: {body.ticker!r}")
    if ticker not in source.get_tickers():
        await source.add_ticker(ticker)  # simulator: price now; Massive: next poll
    price = cache.get_price(ticker)
    if price is None:
        raise HTTPException(409, f"No price for {ticker} yet; try again in a few seconds")
    result = db.execute_trade(ticker, body.side, body.quantity, price)  # validates cash/shares
    await sync_tickers(source, db.watchlist_tickers() | db.position_tickers())
    return result


def position_value(position, cache: PriceCache) -> float:
    price = cache.get_price(position.ticker) or position.avg_cost  # fallback, never 0
    return position.quantity * price
```

The LLM chat flow uses the same functions for its `trades` and `watchlist_changes`, so the same validation applies. The chat context can read `cache.get_all()` for live prices and `day_change_percent`.

## 12. Tests

All of the following pass against the code in sections 4–10. They use real `massive` model objects (`TickerSnapshot.from_dict`, `GroupedDailyAgg.from_dict`). A bare `MagicMock` invents any attribute, which is how gap 1 passed all 73 original tests.

**File:** `backend/tests/market/test_design.py`; it can be split per module.

```python
import asyncio
from unittest.mock import patch

import pytest
from massive import RESTClient
from massive.exceptions import BadResponse
from massive.rest.models import GroupedDailyAgg, TickerSnapshot

from app.market import PriceCache, sync_tickers
from app.market.massive_client import MassiveDataSource
from app.market.simulator import GBMSimulator, SimulatorDataSource, default_seed_price
from app.market.stream import generate_events

TRADE_NS = 1_796_131_200_123_456_789
MINUTE_MS = 1_796_131_140_000


def snapshot(ticker, *, trade=None, minute=None, day=None, prev=None):
    raw = {"ticker": ticker}
    if trade is not None:
        raw["lastTrade"] = {"p": trade, "t": TRADE_NS}
    if minute is not None:
        raw["min"] = {"c": minute, "t": MINUTE_MS}
    if day is not None:
        raw["day"] = {"c": day}
    if prev is not None:
        raw["prevDay"] = {"c": prev}
    return TickerSnapshot.from_dict(raw)


class FakeMassiveClient:
    """Stands in for RESTClient; returns real massive model objects."""

    def __init__(self, prices=None):
        self.prices = prices or {}
        self.snapshot_calls = []

    def get_snapshot_all(self, market_type, tickers):
        self.snapshot_calls.append((market_type, list(tickers)))
        return [snapshot(t, trade=self.prices.get(t, 100.0), prev=99.0) for t in tickers]


def massive_source(cache, client):
    source = MassiveDataSource(api_key="test", price_cache=cache, poll_interval=3600)
    source._client = client
    return source


# --- Massive parsing ---------------------------------------------------------


@pytest.mark.parametrize(
    ("snap", "price", "ts"),
    [
        (snapshot("AAPL", trade=190.5, minute=190.4, day=190.3, prev=189.0), 190.5, TRADE_NS / 1e9),
        (snapshot("AAPL", minute=190.4, day=190.3, prev=189.0), 190.4, MINUTE_MS / 1e3),  # Starter
        (snapshot("AAPL", trade=0, minute=0, day=0, prev=189.0), 189.0, None),  # 3:30 AM reset
    ],
)
async def test_snapshot_price_fallbacks(snap, price, ts):
    cache = PriceCache()
    source = massive_source(cache, None)
    source._tickers = ["AAPL"]
    source._publish_snapshot(snap)
    update = cache.get("AAPL")
    assert update.price == price
    assert update.prev_close == 189.0
    if ts is not None:
        assert update.timestamp == pytest.approx(ts)


async def test_snapshot_request_uses_stocks_url():
    client = RESTClient(api_key="test", retries=0)
    paths = []
    client._get = lambda path, **kwargs: paths.append(path) or []
    source = massive_source(PriceCache(), client)
    source._tickers = ["AAPL"]
    await source._poll_once()
    assert paths == ["/v2/snapshot/locale/us/markets/stocks/tickers"]


async def test_not_authorized_switches_to_end_of_day():
    def grouped(date, adjusted=True):
        close = {"2026-11-30": 191.0, "2026-11-27": 188.0}.get(date)
        if close is None:
            return []  # holiday or no data
        return [GroupedDailyAgg.from_dict({"T": "AAPL", "c": close, "t": 1_796_000_000_000})]

    class FreePlanClient:
        def get_snapshot_all(self, *args, **kwargs):
            raise BadResponse('{"status":"NOT_AUTHORIZED","message":"upgrade"}')

        get_grouped_daily_aggs = staticmethod(grouped)

    cache = PriceCache()
    source = massive_source(cache, FreePlanClient())
    source._tickers = ["AAPL"]
    with patch("app.market.massive_client.datetime") as dt:
        dt.now.return_value.date.return_value = __import__("datetime").date(2026, 12, 1)
        await source._poll_once()

    update = cache.get("AAPL")
    assert source._eod_mode
    assert (update.price, update.prev_close) == (191.0, 188.0)


async def test_ticker_removed_during_poll_stays_removed():
    cache = PriceCache()
    loop = asyncio.get_running_loop()

    class SlowClient(FakeMassiveClient):
        def get_snapshot_all(self, market_type, tickers):
            # Runs in a worker thread; the user removes PYPL meanwhile
            asyncio.run_coroutine_threadsafe(source.remove_ticker("PYPL"), loop).result()
            return super().get_snapshot_all(market_type, tickers)

    source = massive_source(cache, SlowClient())
    source._tickers = ["AAPL", "PYPL"]
    await source._poll_once()
    assert "AAPL" in cache
    assert "PYPL" not in cache


async def test_empty_ticker_list_makes_no_request():
    client = FakeMassiveClient()
    await massive_source(PriceCache(), client)._poll_once()
    assert client.snapshot_calls == []


# --- Contract: both sources ---------------------------------------------------


@pytest.fixture(params=["simulator", "massive"])
async def source_and_cache(request):
    cache = PriceCache()
    if request.param == "simulator":
        source = SimulatorDataSource(price_cache=cache, update_interval=3600, seed=1)
        await source.start(["aapl", " MSFT ", "AAPL"])
    else:
        source = MassiveDataSource(api_key="test", price_cache=cache, poll_interval=3600)
        with patch("app.market.massive_client.RESTClient", return_value=FakeMassiveClient()):
            await source.start(["aapl", " MSFT ", "AAPL"])
    yield source, cache
    await source.stop()


async def test_contract_start_normalises_and_dedupes(source_and_cache):
    source, cache = source_and_cache
    assert source.get_tickers() == ["AAPL", "MSFT"]
    assert set(cache.get_all()) == {"AAPL", "MSFT"}


async def test_contract_add_and_remove_normalise(source_and_cache):
    source, cache = source_and_cache
    await source.add_ticker(" pypl ")
    await source.add_ticker("PYPL")
    assert source.get_tickers().count("PYPL") == 1
    await source.remove_ticker("msft")
    assert "MSFT" not in source.get_tickers()
    assert "MSFT" not in cache


async def test_contract_stop_twice(source_and_cache):
    source, _ = source_and_cache
    await source.stop()
    await source.stop()


async def test_sync_tickers_tracks_exact_set(source_and_cache):
    source, _ = source_and_cache
    await sync_tickers(source, {"AAPL", "nvda"})
    assert sorted(source.get_tickers()) == ["AAPL", "NVDA"]


# --- Simulator & cache ----------------------------------------------------------


async def test_simulator_prev_close_is_start_price():
    cache = PriceCache()
    source = SimulatorDataSource(price_cache=cache, update_interval=0.01, seed=7)
    await source.start(["AAPL"])
    await asyncio.sleep(0.05)
    await source.stop()
    assert cache.get("AAPL").prev_close == 190.0


def test_unknown_ticker_price_is_stable():
    assert default_seed_price("PYPL") == default_seed_price("PYPL")
    assert GBMSimulator(["PYPL"]).get_price("PYPL") == default_seed_price("PYPL")


def test_seeded_simulators_match():
    a, b = GBMSimulator(["AAPL", "TSLA"], seed=42), GBMSimulator(["AAPL", "TSLA"], seed=42)
    assert [a.step() for _ in range(100)] == [b.step() for _ in range(100)]


def test_cache_remove_bumps_version_and_prev_close_persists():
    cache = PriceCache()
    cache.update("AAPL", 190.0, prev_close=189.0)
    cache.update("AAPL", 191.0)
    assert cache.get("AAPL").day_change == 2.0
    version = cache.version
    cache.remove("AAPL")
    assert cache.version == version + 1
    cache.remove("AAPL")
    assert cache.version == version + 1


# --- SSE ----------------------------------------------------------------------


class FakeRequest:
    client = None

    def __init__(self, polls):
        self._polls = polls

    async def is_disconnected(self):
        self._polls -= 1
        return self._polls < 0


async def collect(cache, polls, **kwargs):
    return [e async for e in generate_events(cache, FakeRequest(polls), interval=0, **kwargs)]


async def test_sse_sends_only_on_change_and_empty_snapshot():
    cache = PriceCache()
    cache.update("AAPL", 190.0)
    events = await collect(cache, polls=3, keepalive=999)
    assert events[0] == "retry: 1000\n\n"
    assert len(events) == 2 and '"AAPL"' in events[1]

    cache.remove("AAPL")
    events = await collect(cache, polls=1, keepalive=999)
    assert events[1] == "data: {}\n\n"


async def test_sse_keepalive_when_idle():
    events = await collect(PriceCache(), polls=3, keepalive=0)
    assert ": keepalive\n\n" in events
```

### Existing tests to rewrite

The other 66 existing tests pass unchanged. These 7 tests in `test_massive.py` patch `_fetch_snapshots`, which this design removes, or mock `last_trade.timestamp`, which does not exist:

- `test_poll_updates_cache`
- `test_malformed_snapshot_skipped`
- `test_api_error_does_not_crash`
- `test_timestamp_conversion`
- `test_empty_tickers_skips_poll`
- `test_stop_cancels_task`
- `test_start_immediate_poll`

Rewrite them with `FakeMassiveClient` and `snapshot()` from above. Assign `source._client = FakeMassiveClient()`, or patch `app.market.massive_client.RESTClient` with `return_value=FakeMassiveClient()`. For the error case, make `get_snapshot_all` raise.

### Still worth adding

- A multi-threaded write test for `PriceCache`.
- Cholesky succeeds for all 10 default tickers plus 40 unknown ones.
- Volatility and correlation statistics with `event_probability=0.0` (statistics are not meaningful with shocks on).
- One test through the real ASGI app with `httpx.AsyncClient`. Add `httpx` to the dev extras; it is not installed today.

## 13. Implementation checklist

Apply in this order. The suite stays green after each step except step 7, which needs step 8.

1. `models.py`: replace with §4.
2. `cache.py`: replace with §5.
3. `interface.py`: replace with §6.
4. `simulator.py`: replace with §7.3. `seed_prices.py` is unchanged.
5. `stream.py`: replace with §10.
6. `factory.py` and `__init__.py`: replace with §9 and with the export list below.
7. `massive_client.py`: replace with §8.3.
8. `tests/market/`: add §12, then rewrite the 7 Massive tests.
9. Run `uv run --extra dev pytest` and `uv run --extra dev ruff check app/ tests/`.
10. Update `backend/CLAUDE.md` (cache `update` signature, new helpers) and `planning/MARKET_DATA_SUMMARY.md`.
11. Run `uv run market_data_demo.py` to check that the demo still runs. It uses only `PriceCache` and `SimulatorDataSource`.

`__init__.py`:

```python
"""Market data subsystem for FinAlly."""

from .cache import PriceCache
from .factory import create_market_data_source
from .interface import MarketDataSource, is_valid_ticker, normalize_ticker, sync_tickers
from .models import PriceUpdate
from .stream import create_stream_router

__all__ = [
    "MarketDataSource",
    "PriceCache",
    "PriceUpdate",
    "create_market_data_source",
    "create_stream_router",
    "is_valid_ticker",
    "normalize_ticker",
    "sync_tickers",
]
```

## 14. Configuration summary

| Setting | Where | Default |
|---|---|---|
| `MASSIVE_API_KEY` | environment | empty, so the simulator is used |
| `MASSIVE_POLL_INTERVAL` | environment | `15` s |
| `update_interval` | `SimulatorDataSource` | `0.5` s |
| `event_probability` | `SimulatorDataSource`, `GBMSimulator` | `0.001` per ticker per tick |
| `seed` | `SimulatorDataSource`, `GBMSimulator` | `None` (random) |
| `dt` | `GBMSimulator` | `DEFAULT_DT` ≈ 8.48e-8 |
| `EOD_REFRESH_SECONDS` / `EOD_RETRY_SECONDS` | `massive_client.py` | 3600 / 60 |
| `PUSH_INTERVAL` / `KEEPALIVE_SECONDS` | `stream.py` | 0.5 / 15 |
| SSE `retry` | `stream.py` | 1000 ms |
| Massive client timeouts | `massive` defaults | 10 s connect, 10 s read |

## 15. Known limitations

- **A simulator restart resets prices** to their start values, while positions and `avg_cost` persist in SQLite. Unrealised P&L and the portfolio history can jump. Fixing this would mean saving the last prices.
- **Simulator prices move at all hours** and accept any symbol, including ones that do not exist.
- **The Starter and Developer plans are 15 minutes delayed,** and the free plan gives only end-of-day prices. `timestamp` carries the real data time, so the UI can show its age.
- **A trade on an untracked ticker with Massive fails** until the next poll fetches its price (HTTP 409). It also leaves the ticker tracked until the next `sync_tickers`, which then drops it if it was neither bought nor watched.
