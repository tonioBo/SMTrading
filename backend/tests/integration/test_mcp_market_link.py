"""get_market_link on the live fixture server, against a fake Neurograph «serie» endpoint."""

import json
import threading
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.config import get_settings
from smtrading.common.db import make_engine
from smtrading.marketdata.types import Bar
from smtrading.seed import run_seed

D = Decimal
SYM = "AAPL"
NOW = datetime.now(UTC).replace(second=0, microsecond=0)
GOOD = {"simbolo": SYM, "classe": "us_equity", "indice": "S&P 500", "movimento_indice_pct": -2.0, "atteso_pct": -2.6,
        "fascia80_pct": [-4.5, -0.7], "beta": 1.3, "quota_mercato": 0.41, "z": -2.1, "massimo_visto_pct": 4.73,
        "estrapolato": False, "giorni_usati": 250, "al": "2026-11-30", "modello": "legame_t0an2", "nota": "…"}


def _bars(n: int) -> list[Bar]:
    return [Bar(NOW - timedelta(days=n - i), D(100 + i), D(101 + i), D(99 + i), D(100 + i), D(10)) for i in range(n)]


def _fake(answer: dict, status: int = 200):
    seen: list[dict] = []

    class Fake(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            seen.append({"path": self.path, **json.loads(self.rfile.read(int(self.headers["Content-Length"])))})
            b = json.dumps(answer).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/api/serie", seen
    srv.shutdown()


@pytest.fixture
def neurograph():
    yield from _fake(GOOD)


@pytest.fixture
def neurograph_odd():
    yield from _fake({**GOOD, "fascia80_pct": [1.0]})


@pytest.fixture
def neurograph_refuses():
    yield from _fake({"errore": "l'ultimo giorno comune è troppo vecchio"}, 400)


@pytest.fixture
async def env(mcp_server, mcp_call):
    engine = make_engine(mcp_server.db_url)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        await run_seed(s)
        await s.commit()
    await engine.dispose()

    async def call(tool, args=None):
        return await mcp_call(mcp_server.url, mcp_server.token, tool, args or {})

    return {"call": call, "qs": mcp_server.qs}


def _configure(monkeypatch, url):
    if url is None:
        monkeypatch.delenv("SMT_NEUROGRAPH_URL", raising=False)
    else:
        monkeypatch.setenv("SMT_NEUROGRAPH_URL", url)
    get_settings.cache_clear()


ARGS = {"symbol": SYM, "index_move_pct": -2}


async def test_listed(mcp_server, mcp_list_tools):
    assert "get_market_link" in set(await mcp_list_tools(mcp_server.url, mcp_server.token))


async def test_not_configured(env, monkeypatch):
    _configure(monkeypatch, None)
    err, out = await env["call"]("get_market_link", ARGS)
    assert err and out["code"] == "PROVIDER_UNAVAILABLE"


@pytest.mark.parametrize("move", [-2, "-2"])
async def test_link(env, neurograph, monkeypatch, move):
    url, seen = neurograph
    _configure(monkeypatch, url)
    env["qs"].set_bars(SYM, _bars(320))
    err, out = await env["call"]("get_market_link", {"symbol": SYM, "index_move_pct": move})
    assert not err, out
    sent = seen[-1]
    assert sent["path"] == "/api/serie/legame" and sent["movimento_pct"] == -2.0 and sent["classe"] == "us_equity"
    assert sent["timeframe"] == "1d" and len(sent["barre"]) == 320
    assert sent["chiamante"]["tipo"] == "agente" and sent["chiamante"]["nome"]
    assert set(sent["chiamante"]) == {"tipo", "nome"}  # never the agent's id or token
    note = out.pop("note")
    assert out == {"symbol": SYM, "index": "S&P 500", "index_move_pct": -2.0, "expected_pct": -2.6, "range80_pct": [-4.5, -0.7],
                   "beta": 1.3, "market_share": 0.41, "index_move_sigma": -2.1, "largest_index_move_seen_pct": 4.73,
                   "extrapolated": False, "days_used": 250, "as_of": "2026-11-30"}
    assert "does not forecast" in note and "never a signal" in note


@pytest.mark.parametrize("move", [0, 0.001, 15.1, -20, "nan", "inf", "abc"])
async def test_bad_move(env, neurograph, monkeypatch, move):
    url, seen = neurograph
    _configure(monkeypatch, url)
    env["qs"].set_bars(SYM, _bars(320))
    err, _out = await env["call"]("get_market_link", {"symbol": SYM, "index_move_pct": move})
    assert err and not seen


@pytest.mark.parametrize("symbol", ["BTC-USD", "EURUSD"])
async def test_equities_only(env, neurograph, monkeypatch, symbol):
    url, seen = neurograph
    _configure(monkeypatch, url)
    env["qs"].set_bars(symbol, _bars(320))
    err, out = await env["call"]("get_market_link", {"symbol": symbol, "index_move_pct": -2})
    assert err and out["code"] == "INVALID_ORDER" and not seen


async def test_short_history(env, neurograph, monkeypatch):
    url, seen = neurograph
    _configure(monkeypatch, url)
    env["qs"].set_bars(SYM, _bars(200))
    err, out = await env["call"]("get_market_link", ARGS)
    assert err and out["code"] == "PROVIDER_UNAVAILABLE" and out["details"]["bars"] == 200 and not seen


async def test_neurograph_down(env, monkeypatch):
    _configure(monkeypatch, "http://127.0.0.1:9/api/serie")
    env["qs"].set_bars(SYM, _bars(320))
    err, out = await env["call"]("get_market_link", ARGS)
    assert err and out["code"] == "PROVIDER_UNAVAILABLE"


async def test_neurograph_refuses(env, neurograph_refuses, monkeypatch):
    url, seen = neurograph_refuses
    _configure(monkeypatch, url)
    env["qs"].set_bars(SYM, _bars(320))
    err, out = await env["call"]("get_market_link", ARGS)
    assert seen and err and out["code"] == "PROVIDER_UNAVAILABLE"


async def test_neurograph_unexpected_answer(env, neurograph_odd, monkeypatch):
    url, seen = neurograph_odd
    _configure(monkeypatch, url)
    env["qs"].set_bars(SYM, _bars(320))
    err, out = await env["call"]("get_market_link", ARGS)
    assert seen and err and out["code"] == "PROVIDER_UNAVAILABLE"
