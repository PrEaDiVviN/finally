# FinAlly — E2E Test Cases

## Infrastructure

Tests live in `test/` and use Playwright. A separate `docker-compose.test.yml` spins up the app container (with `LLM_MOCK=true`) plus a Playwright container. Run with:

```bash
docker compose -f test/docker-compose.test.yml up --abort-on-container-exit
```

All tests assume `LLM_MOCK=true` for deterministic, free, fast LLM responses.

---

## TC-01: Fresh Start — Default State

**Goal:** Verify the app loads correctly from a clean volume with no prior data.

**Steps:**
1. Start the app with a fresh Docker volume (no existing `finally.db`)
2. Navigate to `http://localhost:8000`

**Expected:**
- Page loads without errors
- Header shows cash balance of **$10,000.00**
- Watchlist displays exactly 10 tickers: AAPL, GOOGL, MSFT, AMZN, TSLA, NVDA, META, JPM, V, NFLX
- Each watchlist row shows a price (non-zero)
- Connection status indicator is **green**
- Positions table is empty
- Portfolio heatmap shows no positions
- P&L chart shows a single starting data point (or is empty with a placeholder)
- AI chat panel is visible and shows an empty conversation

---

## TC-02: Live Price Streaming

**Goal:** Verify prices update in real time via SSE.

**Steps:**
1. Load the app
2. Observe the watchlist for 5 seconds

**Expected:**
- At least one price changes within 2 seconds
- Changed price briefly shows a green (uptick) or red (downtick) flash animation
- Flash fades within ~700ms
- Prices do not freeze or stop updating
- Connection status indicator remains green throughout

---

## TC-03: SSE Reconnection

**Goal:** Verify the frontend reconnects automatically after an SSE disconnect.

**Steps:**
1. Load the app and confirm prices are streaming
2. Simulate a network drop (e.g., pause the container network or kill the SSE connection via browser DevTools)
3. Wait 3 seconds
4. Restore the connection

**Expected:**
- Connection status indicator turns **yellow** (reconnecting) during the outage
- After restoration, indicator returns to **green** within 5 seconds
- Prices resume updating after reconnection
- No page reload required

---

## TC-04: Sparkline Accumulation

**Goal:** Verify sparklines fill in progressively from SSE data.

**Steps:**
1. Load the app
2. Wait 10 seconds

**Expected:**
- Each watchlist row shows a sparkline mini-chart
- Sparklines have more data points after 10 seconds than at load time
- Sparklines render without errors (no blank boxes, no console errors)

---

## TC-05: Ticker Selection — Main Chart

**Goal:** Verify clicking a ticker loads it in the main chart area.

**Steps:**
1. Load the app
2. Click on **AAPL** in the watchlist
3. Wait 2 seconds
4. Click on **TSLA** in the watchlist

**Expected:**
- After clicking AAPL: main chart area shows AAPL, chart title/label reflects AAPL
- After clicking TSLA: main chart switches to TSLA
- Chart updates with new price data points over time
- Previously selected ticker (AAPL) is no longer highlighted as active

---

## TC-06: Buy Shares — Happy Path

**Goal:** Verify buying shares deducts cash and creates a position.

**Preconditions:** Fresh state, $10,000 cash, no positions.

**Steps:**
1. Enter **AAPL** in the trade bar ticker field, quantity **10**
2. Click **Buy**

**Expected:**
- Cash balance decreases by approximately `10 × current AAPL price`
- A new row appears in the positions table: ticker=AAPL, quantity=10
- Portfolio heatmap shows an AAPL rectangle
- A new data point appears on the P&L chart
- No error message shown

---

## TC-07: Buy Shares — Insufficient Cash

**Goal:** Verify the app rejects a buy that exceeds available cash.

**Steps:**
1. Enter **AAPL** in the trade bar, quantity **10000**
2. Click **Buy**

**Expected:**
- Trade is rejected with an error message (e.g., "Insufficient cash")
- Cash balance does not change
- No position is created
- No crash or unhandled error

---

## TC-08: Sell Shares — Happy Path

**Goal:** Verify selling shares increases cash and updates the position.

**Preconditions:** Hold 10 shares of AAPL (buy first via TC-06).

**Steps:**
1. Enter **AAPL** in the trade bar, quantity **5**
2. Click **Sell**

**Expected:**
- Cash balance increases by approximately `5 × current AAPL price`
- AAPL position quantity decreases from 10 to 5
- Portfolio heatmap rectangle for AAPL shrinks proportionally
- P&L chart records a new snapshot

---

## TC-09: Sell All Shares — Position Removed

**Goal:** Verify selling all shares removes the position entirely.

**Preconditions:** Hold 10 shares of AAPL.

**Steps:**
1. Enter **AAPL** in the trade bar, quantity **10**
2. Click **Sell**

**Expected:**
- AAPL row disappears from the positions table
- AAPL rectangle disappears from the portfolio heatmap
- Cash balance reflects the full sale proceeds

---

## TC-10: Sell Shares — Insufficient Shares

**Goal:** Verify the app rejects a sell that exceeds owned quantity.

**Preconditions:** Hold 5 shares of AAPL.

**Steps:**
1. Enter **AAPL** in the trade bar, quantity **10**
2. Click **Sell**

**Expected:**
- Trade is rejected with an error message (e.g., "Insufficient shares")
- Cash balance does not change
- Position quantity remains 5
- No crash or unhandled error

---

## TC-11: Sell Shares — No Position

**Goal:** Verify the app rejects selling a ticker not held.

**Steps:**
1. Ensure no GOOGL position exists
2. Enter **GOOGL** in the trade bar, quantity **1**
3. Click **Sell**

**Expected:**
- Trade is rejected with an appropriate error message
- No crash or unhandled error

---

## TC-12: Portfolio Heatmap — Colors Reflect P&L

**Goal:** Verify heatmap colors correctly reflect profit/loss.

**Preconditions:** Hold at least two positions with different P&L states (buy one that has appreciated, one that has declined — use the simulator's price movement over time).

**Steps:**
1. Buy 10 AAPL and 10 TSLA
2. Wait for prices to diverge (or manipulate simulator seed to force a divergence)
3. Observe the heatmap

**Expected:**
- Position with unrealized gain shows a **green** rectangle
- Position with unrealized loss shows a **red** rectangle
- Rectangle sizes reflect portfolio weight (larger position = larger rectangle)

---

## TC-13: P&L Chart — Data Points Accumulate

**Goal:** Verify the portfolio value chart records snapshots over time.

**Steps:**
1. Load the app with a fresh state
2. Buy 5 shares of AAPL
3. Wait 60 seconds
4. Sell 2 shares of AAPL

**Expected:**
- P&L chart shows at least 2 data points after 60 seconds (snapshots every 30s)
- A data point appears immediately after each trade execution
- Chart line reflects the change in portfolio value after the sell

---

## TC-14: Add Ticker to Watchlist

**Goal:** Verify manually adding a ticker works.

**Steps:**
1. Add **PYPL** via the watchlist add UI
2. Wait 2 seconds

**Expected:**
- PYPL appears in the watchlist with a live price
- PYPL price begins updating via SSE
- Watchlist now shows 11 tickers

---

## TC-15: Add Duplicate Ticker

**Goal:** Verify adding an already-watched ticker is handled gracefully.

**Steps:**
1. Attempt to add **AAPL** (already in the default watchlist)

**Expected:**
- No duplicate row appears
- An appropriate message or no-op response (not a crash)

---

## TC-16: Remove Ticker from Watchlist

**Goal:** Verify removing a ticker works.

**Steps:**
1. Remove **NFLX** from the watchlist

**Expected:**
- NFLX row disappears from the watchlist
- NFLX price no longer updates
- Watchlist shows 9 tickers

---

## TC-17: Remove Ticker with Open Position

**Goal:** Verify removing a held ticker from the watchlist is handled.

**Preconditions:** Hold 5 shares of MSFT.

**Steps:**
1. Remove **MSFT** from the watchlist

**Expected:**
- Either: MSFT is removed from the watchlist but still appears in the positions table with its last known price
- Or: the UI prevents removal with an informative message
- No crash, no data loss on the position

---

## TC-18: AI Chat — Basic Message

**Goal:** Verify the chat panel sends a message and receives a mock response.

**Steps:**
1. Type "What is my portfolio worth?" in the chat input
2. Submit

**Expected:**
- A loading indicator appears while waiting
- A response appears in the conversation history within 5 seconds (mock LLM is fast)
- Response text is non-empty
- No error shown

---

## TC-19: AI Chat — Trade Execution via Chat

**Goal:** Verify the AI can execute a trade through natural language (mock mode).

**Preconditions:** `LLM_MOCK=true` returns a response with a buy trade for AAPL qty 5.

**Steps:**
1. Send a message that triggers the mock trade response (configure mock to return `{"trades": [{"ticker": "AAPL", "side": "buy", "quantity": 5}]}`)
2. Observe the result

**Expected:**
- Chat response message is shown
- An inline confirmation of the executed trade appears in the chat (e.g., "Bought 5 AAPL at $X")
- Cash balance decreases accordingly
- AAPL position appears in the positions table

---

## TC-20: AI Chat — Watchlist Change via Chat

**Goal:** Verify the AI can modify the watchlist through natural language (mock mode).

**Preconditions:** `LLM_MOCK=true` returns a response with `{"watchlist_changes": [{"ticker": "PYPL", "action": "add"}]}`.

**Steps:**
1. Send a message that triggers the mock watchlist-add response

**Expected:**
- PYPL appears in the watchlist after the response
- Chat shows an inline confirmation of the watchlist change
- PYPL price begins streaming

---

## TC-21: AI Chat — Conversation History Persists

**Goal:** Verify chat history is retained across the session.

**Steps:**
1. Send two messages: "Hello" then "What tickers am I watching?"
2. Scroll up in the chat panel

**Expected:**
- Both messages and both responses are visible in order
- User messages are visually distinguished from assistant responses

---

## TC-22: Header — Live Portfolio Value

**Goal:** Verify the header total value updates as prices change.

**Preconditions:** Hold at least one position.

**Steps:**
1. Buy 10 shares of AAPL
2. Observe the header total value for 5 seconds

**Expected:**
- Header shows a total portfolio value (cash + position value)
- Value updates as AAPL price ticks up or down (not frozen)

---

## TC-23: Health Endpoint

**Goal:** Verify the health check endpoint responds correctly.

**Steps:**
1. `GET /api/health`

**Expected:**
- HTTP 200
- Response body indicates healthy status (e.g., `{"status": "ok"}`)

---

## TC-24: Data Persistence Across Restart

**Goal:** Verify portfolio data survives a container restart (volume persistence).

**Preconditions:** Hold 10 AAPL, cash reduced from trades.

**Steps:**
1. Note current cash balance and AAPL position
2. Stop and restart the Docker container (without removing the volume)
3. Navigate to `http://localhost:8000`

**Expected:**
- Cash balance matches pre-restart value
- AAPL position (qty, avg cost) matches pre-restart value
- Watchlist matches pre-restart state
- Chat history is preserved

---

## TC-25: Static Asset Serving

**Goal:** Verify FastAPI correctly serves the Next.js static export.

**Steps:**
1. Navigate to `http://localhost:8000`
2. Navigate to `http://localhost:8000/` (root)
3. Hard-refresh the page

**Expected:**
- App loads on all three navigations
- No 404 errors for JS/CSS assets in the browser network tab
- No CORS errors in the browser console
