# FinAlly — AI Trading Workstation

An AI-powered trading workstation that streams live market data, lets you trade a simulated $10k portfolio, and includes an LLM chat assistant that can analyze positions and execute trades for you. Built entirely by coding agents as the capstone for an agentic AI coding course.

## Stack

- **Frontend**: Next.js + TypeScript + Tailwind (static export)
- **Backend**: FastAPI (Python, managed with `uv`), SSE price streaming
- **Database**: SQLite, initialized lazily on first run
- **AI**: `openai` library → OpenRouter, with structured outputs
- **Market data**: built-in GBM simulator by default, or the Massive (Polygon.io) API

Everything runs in a single Docker container on port 8000.

## Status

The market data component (`backend/app/market/`) is complete. The portfolio, chat, frontend and Docker setup are still being built. See [planning/PLAN.md](planning/PLAN.md) for the full spec.

## Getting Started

```bash
# Backend tests
cd backend
uv sync --dev
uv run pytest

# Terminal demo of the market simulator
uv run market_data_demo.py
```

Once the app is containerized:

```bash
cp .env.example .env   # add your OPENROUTER_API_KEY
docker build -t finally .
docker run -v finally-data:/app/db -p 8000:8000 --env-file .env finally
# open http://localhost:8000
```

## Environment Variables

| Variable | Required | Description |
|---|---|---|
| `OPENROUTER_API_KEY` | Yes | API key for the AI chat |
| `MASSIVE_API_KEY` | No | Real market data; leave empty to use the simulator |
| `LLM_MOCK` | No | `true` for deterministic mock LLM responses (testing) |

## License

See [LICENSE](LICENSE).
