# How to Run FinAlly

## What you can run today

Only the market data component (`backend/app/market/`) is built. There is no web server entry point, frontend or Dockerfile yet, so you can't open the app in a browser. You can run the terminal demo and the backend tests.

## Prerequisites

- Python 3.12 or newer
- [uv](https://docs.astral.sh/uv/getting-started/installation/)

## Setup

From the project root:

```bash
cd backend
uv sync --extra dev
```

## Run the market demo

```bash
uv run market_data_demo.py
```

This shows a live terminal dashboard of simulated prices for 10 tickers. It runs for 60 seconds, or until you press Ctrl+C. No API key is needed.

## Run the tests

```bash
uv run --extra dev pytest
```

## Run the full app (not available yet)

The [project plan](planning/PLAN.md) describes a single Docker container serving the app at `http://localhost:8000`. Once the Dockerfile exists, the planned steps are:

1. Create a `.env` file in the project root:

   ```bash
   OPENROUTER_API_KEY=your-key-here   # for the AI chat
   MASSIVE_API_KEY=                   # optional; empty uses the simulator
   LLM_MOCK=false                     # true returns mock AI responses
   ```

2. Build and start the container:

   ```bash
   docker build -t finally .
   docker run -v finally-data:/app/db -p 8000:8000 --env-file .env finally
   ```

3. Open `http://localhost:8000`.
