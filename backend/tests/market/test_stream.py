"""Tests for the SSE streaming module."""

import asyncio
import json

from fastapi import FastAPI

from app.market import PriceCache, create_stream_router
from app.market.stream import _generate_events


class FakeRequest:
    """Minimal Request stand-in: disconnects after N is_disconnected() checks."""

    def __init__(self, disconnect_after: int = 1, client=True):
        self._checks = 0
        self._after = disconnect_after
        self.client = type("C", (), {"host": "1.2.3.4"})() if client else None

    async def is_disconnected(self) -> bool:
        self._checks += 1
        return self._checks > self._after


async def _collect(cache, request, interval=0.001):
    return [chunk async for chunk in _generate_events(cache, request, interval=interval)]


async def test_first_event_is_retry_directive():
    chunks = await _collect(PriceCache(), FakeRequest(disconnect_after=0))
    assert chunks == ["retry: 1000\n\n"]


async def test_empty_cache_emits_no_data():
    chunks = await _collect(PriceCache(), FakeRequest(disconnect_after=2))
    assert all(not c.startswith("data:") for c in chunks)


async def test_emits_prices_as_json():
    cache = PriceCache()
    cache.update("AAPL", 190.0)
    cache.update("AAPL", 191.0)
    chunks = await _collect(cache, FakeRequest(disconnect_after=1))
    data = [c for c in chunks if c.startswith("data: ")]
    assert len(data) == 1
    assert data[0].endswith("\n\n")
    payload = json.loads(data[0][len("data: "):])
    assert payload["AAPL"]["price"] == 191.0
    assert payload["AAPL"]["previous_price"] == 190.0
    assert payload["AAPL"]["direction"] == "up"


async def test_unchanged_version_not_resent():
    cache = PriceCache()
    cache.update("MSFT", 400.0)
    chunks = await _collect(cache, FakeRequest(disconnect_after=3))
    assert len([c for c in chunks if c.startswith("data:")]) == 1


async def test_new_update_triggers_new_event():
    cache = PriceCache()
    cache.update("MSFT", 400.0)
    request = FakeRequest(disconnect_after=50)
    events = []
    async for chunk in _generate_events(cache, request, interval=0.001):
        if chunk.startswith("data:"):
            events.append(chunk)
            if len(events) == 1:
                cache.update("MSFT", 401.0)
            else:
                break
    assert len(events) == 2
    assert json.loads(events[1][6:])["MSFT"]["price"] == 401.0


async def test_no_client_info_ok():
    chunks = await _collect(PriceCache(), FakeRequest(disconnect_after=0, client=False))
    assert chunks == ["retry: 1000\n\n"]


async def test_cancellation_is_handled():
    gen = _generate_events(PriceCache(), FakeRequest(disconnect_after=10**6), interval=10)

    async def consume():
        async for _ in gen:
            pass

    task = asyncio.create_task(consume())
    await asyncio.sleep(0.05)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    assert task.done()


def test_router_registers_prices_route():
    router = create_stream_router(PriceCache())
    paths = {r.path for r in router.routes}
    assert "/api/stream/prices" in paths
    FastAPI().include_router(router)  # must be includable in an app
