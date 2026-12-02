"""get_short_check and get_trend_status on the live fixture server, against a fake Neurograph «serie» endpoint."""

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
# the shapes of Neurograph's live answers for AAPL on 02/12/2026
SHORT = {"simbolo": SYM, "semaforo": "giallo",
         "pericoli": [{"nome": "volatilita", "acceso": False, "valore": 0.344, "soglia": 0.8, "perche": "T0-bp …"},
                      {"nome": "utili", "acceso": True, "valore": None, "soglia": "15 giorni", "perche": "trimestrale"}],
         "volatilita21_pct": 27.1, "percentile_volatilita": 0.344, "titoli_confronto": 826,
         "utili_entro_15_giorni": "2026-12-10", "utili_noti": True, "al": "2026-12-01", "nota": "Toglie gli short peggiori"}
TREND = {"simbolo": SYM, "sopra": True, "distanza_pct": 15.02, "media200": 305.3228, "giorni_dall_incrocio": 169,
         "giorni_osservati": 301, "incroci_ultimo_anno": 2, "al": "2026-12-01", "nota": "Contesto per le posizioni lunghe"}


def _bars(n: int) -> list[Bar]:
    return [Bar(NOW - timedelta(days=n - i), D(100 + i), D(101 + i), D(99 + i), D(100 + i), D(10)) for i in range(n)]


def _fake(answers: dict, status: int = 200):
    seen: list[dict] = []

    class Fake(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            seen.append({"path": self.path, **json.loads(self.rfile.read(int(self.headers["Content-Length"])))})
            b = json.dumps(answers.get(self.path.rsplit("/", 1)[-1], {})).encode()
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
    yield from _fake({"short": SHORT, "tendenza": TREND})


@pytest.fixture
def neurograph_odd():
    yield from _fake({"short": {**SHORT, "semaforo": "blu"}, "tendenza": {**TREND, "sopra": None, "media200": "x"}})


@pytest.fixture
def neurograph_refuses():
    yield from _fake({"short": {"errore": "barre"}, "tendenza": {"errore": "barre"}}, 400)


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


TOOLS = ("get_short_check", "get_trend_status")


async def test_listed(mcp_server, mcp_list_tools):
    assert set(TOOLS) <= set(await mcp_list_tools(mcp_server.url, mcp_server.token))


@pytest.mark.parametrize("tool", TOOLS)
async def test_not_configured(env, monkeypatch, tool):
    _configure(monkeypatch, None)
    err, out = await env["call"](tool, {"symbol": SYM})
    assert err and out["code"] == "PROVIDER_UNAVAILABLE"


async def test_short_check(env, neurograph, monkeypatch):
    url, seen = neurograph
    _configure(monkeypatch, url)
    env["qs"].set_bars(SYM, _bars(600))
    err, out = await env["call"]("get_short_check", {"symbol": SYM})
    assert not err, out
    sent = seen[-1]
    assert sent["path"] == "/api/serie/short" and sent["classe"] == "us_equity" and sent["timeframe"] == "1d"
    assert sent["simbolo"] == SYM and len(sent["barre"]) == 500 and set(sent["barre"][0]) == {"t", "o", "h", "l", "c"}
    assert sent["chiamante"]["tipo"] == "agente" and set(sent["chiamante"]) == {"tipo", "nome"}
    note = out.pop("note")
    assert out == {"symbol": SYM, "light": "yellow",
                   "dangers": [{"name": "volatility", "on": False, "value": 0.344, "threshold": 0.8, "why_it": "T0-bp …"},
                               {"name": "earnings", "on": True, "value": None, "threshold": "15 giorni",
                                "why_it": "trimestrale"}],
                   "vol21_pct": 27.1, "vol_percentile": 0.344, "stocks_compared": 826,
                   "earnings_within_15_days": "2026-12-10", "earnings_known": True, "as_of": "2026-12-01",
                   "note_it": "Toglie gli short peggiori"}
    assert "4.4x" in note and "2.2x" in note and "never an order signal" in note


@pytest.mark.parametrize("symbol", ["BTC-USD", "EURUSD"])
async def test_short_check_equities_only(env, neurograph, monkeypatch, symbol):
    url, seen = neurograph
    _configure(monkeypatch, url)
    env["qs"].set_bars(symbol, _bars(600))
    err, out = await env["call"]("get_short_check", {"symbol": symbol})
    assert err and out["code"] == "INVALID_ORDER" and not seen


async def test_trend_status(env, neurograph, monkeypatch):
    url, seen = neurograph
    _configure(monkeypatch, url)
    env["qs"].set_bars("BTC-USD", _bars(600))  # any symbol with daily bars
    err, out = await env["call"]("get_trend_status", {"symbol": "BTC-USD"})
    assert not err, out
    sent = seen[-1]
    assert sent["path"] == "/api/serie/tendenza" and sent["timeframe"] == "1d" and len(sent["barre"]) == 500
    assert "classe" not in sent and set(sent["chiamante"]) == {"tipo", "nome"}
    note = out.pop("note")
    assert out == {"symbol": "BTC-USD", "above_200d": True, "distance_pct": 15.02, "ma200": 305.3228,
                   "days_since_cross": 169, "days_observed": 301, "crosses_last_year": 2, "as_of": "2026-12-01",
                   "note_it": "Contesto per le posizioni lunghe"}
    assert "long positions only" in note and "not for shorts" in note


@pytest.mark.parametrize(("tool", "n"), [("get_short_check", 69), ("get_trend_status", 219)])
async def test_short_history(env, neurograph, monkeypatch, tool, n):
    url, seen = neurograph
    _configure(monkeypatch, url)
    env["qs"].set_bars(SYM, _bars(n))
    err, out = await env["call"](tool, {"symbol": SYM})
    assert err and out["code"] == "PROVIDER_UNAVAILABLE" and out["details"]["bars"] == n and not seen


@pytest.mark.parametrize("tool", TOOLS)
async def test_neurograph_down(env, monkeypatch, tool):
    _configure(monkeypatch, "http://127.0.0.1:9/api/serie")
    env["qs"].set_bars(SYM, _bars(600))
    err, out = await env["call"](tool, {"symbol": SYM})
    assert err and out["code"] == "PROVIDER_UNAVAILABLE"


@pytest.mark.parametrize("tool", TOOLS)
async def test_neurograph_refuses(env, neurograph_refuses, monkeypatch, tool):
    url, seen = neurograph_refuses
    _configure(monkeypatch, url)
    env["qs"].set_bars(SYM, _bars(600))
    err, out = await env["call"](tool, {"symbol": SYM})
    assert seen and err and out["code"] == "PROVIDER_UNAVAILABLE"


@pytest.mark.parametrize("tool", TOOLS)
async def test_neurograph_unexpected_answer(env, neurograph_odd, monkeypatch, tool):
    url, seen = neurograph_odd
    _configure(monkeypatch, url)
    env["qs"].set_bars(SYM, _bars(600))
    err, out = await env["call"](tool, {"symbol": SYM})
    assert seen and err and out["code"] == "PROVIDER_UNAVAILABLE"
