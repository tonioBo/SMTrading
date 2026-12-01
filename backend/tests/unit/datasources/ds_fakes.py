"""Shared fakes of the data-source tests: an in-memory Redis (get/set with nx and ex) and an
HTTP client over a handler (httpx.MockTransport): no live HTTP in tests."""

import json
import time
from pathlib import Path

import httpx

FIX = Path(__file__).parents[2] / "fixtures" / "datasources"


class MemRedis:
    """get/set with nx, ex (seconds, kept in `ttl`) and px (milliseconds: the key really
    expires, on the monotonic clock, for the pacing gates)."""

    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.ttl: dict[str, int | None] = {}
        self.expires: dict[str, float] = {}

    def _alive(self, key) -> bool:
        at = self.expires.get(key)
        if at is not None and time.monotonic() >= at:
            self.data.pop(key, None)
            self.expires.pop(key, None)
        return key in self.data

    async def get(self, key):
        return self.data.get(key) if self._alive(key) else None

    async def set(self, key, value, ex=None, nx=False, px=None):
        if nx and self._alive(key):
            return None
        self.data[key] = value
        self.ttl[key] = ex
        if px is not None:
            self.expires[key] = time.monotonic() + px / 1000
        else:
            self.expires.pop(key, None)
        return True


class BrokenRedis:
    async def get(self, key):
        raise ConnectionError("redis down")

    async def set(self, *a, **kw):
        raise ConnectionError("redis down")


def fixture_text(name: str) -> str:
    return (FIX / name).read_text()


def fixture_json(name: str):
    return json.loads(fixture_text(name))


class Recorder:
    """An httpx client whose answers come from `routes` (URL prefix -> handler or
    (status, body)); every request is kept in `requests`."""

    def __init__(self, routes: dict) -> None:
        self.routes = routes
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = str(request.url)
        for prefix, answer in self.routes.items():
            if url.startswith(prefix):
                if callable(answer):
                    return answer(request)
                status, body = answer
                if isinstance(body, (dict, list)):
                    return httpx.Response(status, json=body)
                return httpx.Response(status, text=body)
        return httpx.Response(404, text="not found")

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))
