# Market Simulator: Approach and Code Structure

The default price source, used when `MASSIVE_API_KEY` is unset or empty. It needs no key, no network and no extra service. It implements the interface in `MARKET_INTERFACE.md`.

**Status:** implemented in `backend/app/market/simulator.py` and `seed_prices.py`. Sections 1-7 describe the current code; section 8 lists proposed changes that are not yet applied.

## 1. Goals

- Prices that look alive: an update every 500 ms
- Plausible behaviour: always positive, different volatility per stock, related stocks moving together
- Occasional sudden moves for drama
- Tickers can be added and removed while running

It is not a market model: there are no market hours, order book, volume, bid/ask or price impact. User trades do not move prices.

## 2. Price model: Geometric Brownian Motion

Each tick, for each ticker:

```
S(t+dt) = S(t) * exp((mu - sigma^2 / 2) * dt + sigma * sqrt(dt) * Z)
```

| Symbol | Meaning |
|---|---|
| `S` | Price |
| `mu` | Annual drift |
| `sigma` | Annual volatility |
| `dt` | Tick length in trading years: `0.5 / (252 * 6.5 * 3600)` ≈ `8.48e-8` |
| `Z` | Standard normal draw, correlated across tickers |

- The exponential keeps prices above zero.
- Moves scale with price, so a $25 and a $800 stock behave alike in percentage terms.
- `- sigma^2 / 2` makes the expected price grow at `mu`.
- At this `dt`, one standard deviation for AAPL at $190 is about **1.2 cents** per tick. Drift is invisible over a session.

Prices are rounded to cents only on output. The simulator keeps full precision internally, so small moves accumulate. For low-priced, low-volatility stocks many ticks round to no visible change (`flat`).

## 3. Correlated moves

Independent draws are turned into correlated ones with a Cholesky factor. With correlation matrix `C = L * L^T` and independent standard normals `z`, `Z = L @ z` has correlation `C`.

| Pair | Correlation |
|---|---|
| Two tech tickers (AAPL, GOOGL, MSFT, AMZN, META, NVDA, NFLX) | 0.6 |
| JPM and V | 0.5 |
| Any pair involving TSLA | 0.3 |
| All other pairs, including unknown tickers | 0.3 |

TSLA is not in the `tech` set in `seed_prices.py`. The code also checks for it first.

These rules always give a valid (positive definite) matrix, for any set of tickers: it equals 0.3 in every cell, plus a non-negative extra block for each sector (0.3 for tech, 0.2 for finance), plus a positive diagonal remainder. So `np.linalg.cholesky` cannot fail. **If you change the coefficients, check this again:** arbitrary pairwise values can make it fail.

The factor is rebuilt only when tickers are added or removed. Building is O(n²) and factorising O(n³), both negligible below about 50 tickers.

## 4. Random events

After the GBM step, each ticker has a `0.001` chance per tick of a shock: a move of uniform size 2-5%, up or down with equal chance. With 10 tickers at 2 ticks/s, that is one event about every 50 s (about every 8 minutes for a given ticker).

Shocks are independent for each ticker and are logged at `DEBUG`.

### Effect on statistics (measured)

200,000 ticks (about 28 hours of runtime), 10 default tickers, current code, fixed random seed:

| | No events | Default `0.001` |
|---|---|---|
| Annualised volatility: AAPL / V / TSLA | 0.22 / 0.17 / 0.50 | 3.82 / 3.78 / 4.09 |
| Correlation: AAPL-MSFT / JPM-V / AAPL-JPM | 0.60 / 0.50 / 0.30 | 0.00 / 0.00 / 0.00 |
| Spread (std dev) of 1-hour returns, pooled | 0.79% | 9.76% |

At the default rate, shocks dominate. **Over longer windows the per-ticker `sigma` values and sector correlations have little effect**, and prices can drift far from their starting values in an hour. Between shocks, ticks still follow the configured GBM.

This suits a lively demo. For more realistic charts, lower `event_probability`, shrink the shock size, or set it to 0. Even rare 2-5% shocks outweigh diffusion at this `dt`. `PLAN.md` asks for occasional 2-5% events, so changing this is a product decision; the default is left as is.

## 5. Configuration (`seed_prices.py`)

| Ticker | Start price | sigma | mu |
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

Start prices are illustrative, not current quotes. Other tickers start at a random price between $50 and $300 with `sigma=0.25`, `mu=0.05`.

`seed_prices.py` is data only: `SEED_PRICES`, `TICKER_PARAMS`, `DEFAULT_PARAMS`, `CORRELATION_GROUPS` and the correlation constants. To tune a ticker or add a known one, edit this file.

## 6. Code structure

Two classes keep the maths apart from the async plumbing.

```
simulator.py
├── GBMSimulator                      pure, synchronous: no asyncio, no cache
│     step() -> {ticker: price}
│     add_ticker(t) / remove_ticker(t)
│     get_price(t) / get_tickers()
│     _add_ticker_internal(t)         add without rebuilding (batch init)
│     _rebuild_cholesky()
│     _pairwise_correlation(t1, t2)
│
└── SimulatorDataSource(MarketDataSource)   async adapter
      start / stop / add_ticker / remove_ticker / get_tickers
      _run_loop()                     step -> cache.update -> sleep 0.5 s
```

| Parameter | Class | Default |
|---|---|---|
| `dt` | `GBMSimulator` | `DEFAULT_DT` |
| `event_probability` | both | `0.001` |
| `update_interval` | `SimulatorDataSource` | `0.5` s |

`dt` does not follow `update_interval`. A shorter interval without changing `dt` speeds up simulated time.

### One tick

```
_run_loop
  └─ GBMSimulator.step()
       z = standard_normal(n)
       Z = L @ z                     (z itself when n <= 1)
       for each ticker:
           price *= exp(drift + sigma * sqrt(dt) * Z[i])
           maybe apply a shock
  └─ PriceCache.update(ticker, price) for each
  └─ sleep(0.5)
```

The step runs on the event loop. It is microseconds of work for a few dozen tickers, so no thread is needed. All simulator calls happen on that thread, so `step` and `add_ticker` cannot interleave.

### Lifecycle

| Call | Behaviour |
|---|---|
| `start(tickers)` | Creates the `GBMSimulator`, writes starting prices to the cache at once, starts the task |
| `add_ticker(t)` | Adds, rebuilds the matrix, writes a price at once |
| `remove_ticker(t)` | Removes from the simulator and the cache |
| `stop()` | Cancels and awaits the task; safe to repeat |

An exception in a step is logged and the loop continues. Call `add_ticker` only after `start`: before that it does nothing.

### Using the engine alone

```python
from app.market.simulator import GBMSimulator

sim = GBMSimulator(["AAPL", "MSFT"], event_probability=0.0)
for _ in range(10):
    print(sim.step())
sim.add_ticker("PYPL")
```

For a live terminal view, run `uv run market_data_demo.py` in `backend/`.

## 7. Limitations

- **A restart resets prices** to their starting values, while positions and `avg_cost` persist in SQLite. Unrealised P&L can jump, and the stored portfolio history will show the step.
- **Unknown tickers get a new random price** on each restart, and also after being removed and added again. A held position can change value sharply for no market reason.
- **Any symbol is accepted**, including ones that do not exist.
- Prices move at all hours.
- Runs are not reproducible: the code uses the global `random` and `numpy.random` state.

## 8. Proposed changes (not yet applied)

### 8.1 Required by the unified interface

In `SimulatorDataSource`:

```python
    async def start(self, tickers: list[str]) -> None:
        tickers = list(dict.fromkeys(normalize_ticker(t) for t in tickers))
        self._sim = GBMSimulator(tickers=tickers, event_probability=self._event_prob)
        for ticker in tickers:
            self._seed_cache(ticker)
        self._task = asyncio.create_task(self._run_loop(), name="simulator-loop")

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

    def _seed_cache(self, ticker: str) -> None:
        price = self._sim.get_price(ticker)
        if price is not None:
            # The starting price is the reference for "daily" change
            self._cache.update(ticker=ticker, price=price, prev_close=price)
```

Import `normalize_ticker` from `.interface`. The `prev_close` argument needs the model and cache changes in `MARKET_INTERFACE.md`. "Daily change" in the simulator means change since the ticker started in this run.

### 8.2 Recommended: stable prices for unknown tickers

```python
import zlib


def default_seed_price(ticker: str) -> float:
    """Same symbol, same starting price, across restarts ($50.00-$299.99)."""
    return 50.0 + (zlib.crc32(ticker.encode()) % 25_000) / 100
```

Use it in `_add_ticker_internal` in place of `random.uniform`. Do not use `hash()`, which differs between Python processes. This does not fix the restart reset for prices that had moved; that would need the last prices to be saved.

### 8.3 Optional: reproducible runs

Give `GBMSimulator` a `seed` argument and use its own `random.Random(seed)` and `np.random.default_rng(seed)`. Useful for tests; end-to-end tests should still avoid asserting exact live prices.

## 9. Testing

Existing tests: `backend/tests/market/test_simulator.py` and `test_simulator_source.py`.

| Property | How to check |
|---|---|
| Prices stay positive | Many steps |
| Volatility and correlation match the configuration | Large sample of log returns with `event_probability=0.0` (statistics are not meaningful with shocks on) |
| Matrix stays valid | Add and remove many tickers |
| Lifecycle | Cache is filled right after `start`; `stop` is safe twice |
| After section 8 | Normalised duplicates collapse; `prev_close` is stable across ticks; unknown-ticker price is repeatable |
