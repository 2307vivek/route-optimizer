from __future__ import annotations

import fakeredis
import pytest

from routing.services import route_store


@pytest.fixture(autouse=True)
def fake_route_store(monkeypatch):
    """Run every test against an in-process Redis instead of the local server."""
    client = fakeredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr(route_store, "get_redis", lambda: client)
    yield client
    client.flushall()
