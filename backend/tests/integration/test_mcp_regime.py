"""get_regime on the live fixture server, against a fake Neurograph «serie» endpoint."""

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
SYM = "BTC-USD"
NOW = datetime.now(UTC).replace(second=0, microsecond=0)


def _bars(n: int) -> list[Bar]:
    return [Bar(NOW - timedelta(days=n - i), D(100 + i), D(101 + i), D(99 + i), D(100 + i), D(10))
            for i in range(n)]


def _fake(good: bool):
    seen: list[dict] = []

    class Fake(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append({"path": self.path, **body})
            out = {} if not good else {
                "modello": "garch", "h": body["h"],
                "volatilita": {"sigma_h_pct": 6.1, "recente_h_pct": 5.2, "percentile": 0.81, "livello": "alta", "storia_barre": 280},
                "movimento": {"rend_20_pct": 4.0, "rend_60_pct": 12.5, "dal_massimo_20_pct": -1.2, "dal_massimo_252_pct": -1.2,
                              "posizione_252": 0.98, "barre_usate": 252},
                "insieme": {"correlazione_media_20": 0.58, "percentile": 0.7, "livello": "alta", "titoli": 23, "al": "2026-11-28"},
                "eventi": [{"tipo": "fed", "data": "2026-12-10", "fra_barre": 3}], "apertura": None,
                "nota": "descrizione"}
            b = json.dumps(out).encode()
            self.send_response(200)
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
    yield from _fake(good=True)


@pytest.fixture
def neurograph_odd():
    yield from _fake(good=False)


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



async def test_listed(mcp_server, mcp_list_tools):
    assert "get_regime" in set(await mcp_list_tools(mcp_server.url, mcp_server.token))


async def test_not_configured(env, monkeypatch):
    _configure(monkeypatch, None)
    err, out = await env["call"]("get_regime", {"symbol": SYM})
    assert err and out["code"] == "PROVIDER_UNAVAILABLE"


async def test_regime(env, neurograph, monkeypatch):
    url, seen = neurograph
    _configure(monkeypatch, url)
    env["qs"].set_bars(SYM, _bars(300))
    err, out = await env["call"]("get_regime", {"symbol": SYM, "horizon": 3})
    assert not err, out
    sent = seen[-1]
    assert sent["path"] == "/api/serie/regime" and sent["h"] == 3 and sent["classe"] == "crypto" and len(sent["barre"]) == 300
    assert sent["chiamante"]["tipo"] == "agente" and sent["chiamante"]["nome"]  # the agent's name, for Neurograph's log
    assert set(sent["chiamante"]) == {"tipo", "nome"}  # never its id or token
    assert out["volatility"] == {"sigma_pct": 6.1, "recent_pct": 5.2, "percentile": 0.81, "level": "high", "history_bars": 280}
    assert out["movement"]["position_252"] == 0.98 and out["movement"]["return_60_pct"] == 12.5
    assert out["together"] == {"avg_correlation_20": 0.58, "percentile": 0.7, "level": "high", "symbols": 23, "as_of": "2026-11-28"}
    assert out["events"] == [{"type": "fed", "date": "2026-12-10", "in_bars": 3}] and out["open_gap"] is None
    assert "not a forecast" in out["note"] and "open_gap" not in out["note"]


async def test_short_history(env, neurograph, monkeypatch):
    url, seen = neurograph
    _configure(monkeypatch, url)
    env["qs"].set_bars(SYM, _bars(50))
    err, out = await env["call"]("get_regime", {"symbol": SYM})
    assert err and out["code"] == "PROVIDER_UNAVAILABLE" and out["details"]["bars"] == 50
    assert not seen


async def test_neurograph_down(env, monkeypatch):
    _configure(monkeypatch, "http://127.0.0.1:9/api/serie")
    env["qs"].set_bars(SYM, _bars(300))
    err, out = await env["call"]("get_regime", {"symbol": SYM})
    assert err and out["code"] == "PROVIDER_UNAVAILABLE"


async def test_neurograph_unexpected_answer(env, neurograph_odd, monkeypatch):
    url, seen = neurograph_odd
    _configure(monkeypatch, url)
    env["qs"].set_bars(SYM, _bars(300))
    err, out = await env["call"]("get_regime", {"symbol": SYM})
    assert seen and err and out["code"] == "PROVIDER_UNAVAILABLE"
