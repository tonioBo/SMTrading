"""get_bracket_odds on the live fixture server, against a fake Neurograph «serie» endpoint."""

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
                "p_obiettivo": 0.3258, "p_stop": 0.6397, "p_nessuno": 0.0345, "barre_medie_uscita": 2.68,
                "guadagno_pct": 6.0, "perdita_pct": 3.0, "risultato_atteso_pct": -0.164, "entrata": body["entrata"],
                "h": body["h"], "modello": "garch", "sigma_h": 0.07, "simulazioni": 20000, "eventi": []}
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
    assert "get_bracket_odds" in set(await mcp_list_tools(mcp_server.url, mcp_server.token))


async def test_not_configured(env, monkeypatch):
    _configure(monkeypatch, None)
    err, out = await env["call"]("get_bracket_odds", {"symbol": SYM, "side": "buy", "stop": "380", "target": "420"})
    assert err and out["code"] == "PROVIDER_UNAVAILABLE"


async def test_odds_buy(env, neurograph, monkeypatch):
    url, seen = neurograph
    _configure(monkeypatch, url)
    env["qs"].set_bars(SYM, _bars(300))  # last close 399
    err, out = await env["call"]("get_bracket_odds", {"symbol": SYM, "side": "buy", "stop": "387", "target": "423",
                                                      "horizon": 7})
    assert not err, out
    sent = seen[-1]
    assert sent["path"] == "/api/serie/bracket" and sent["lato"] == "long" and sent["h"] == 7
    assert sent["chiamante"]["tipo"] == "agente" and sent["chiamante"]["nome"]  # the agent's name, for Neurograph's log
    assert set(sent["chiamante"]) == {"tipo", "nome"}  # never its id or token
    assert sent["entrata"] == 399.0 and sent["stop"] == 387.0 and sent["obiettivo"] == 423.0
    assert sent["classe"] == "crypto" and len(sent["barre"]) == 300 and sent["barre"][-1]["c"] == 399.0
    assert out["side"] == "buy" and out["entry"] == "399" and out["p_target_first"] == "0.326"
    assert out["p_stop_first"] == "0.640" and out["p_neither"] == "0.035" and out["avg_bars_to_exit"] == "2.7"
    assert out["expected_pct_after_costs"] == "-0.16" and out["model"] == "garch" and out["events"] == []
    assert "never" in out["note"] and "33" in out["note"] and "64" in out["note"]


async def test_odds_sell_with_entry(env, neurograph, monkeypatch):
    url, seen = neurograph
    _configure(monkeypatch, url)
    env["qs"].set_bars(SYM, _bars(300))
    err, out = await env["call"]("get_bracket_odds", {"symbol": SYM, "side": "sell", "entry": "400", "stop": "410",
                                                      "target": "380"})
    assert not err, out
    assert seen[-1]["lato"] == "short" and seen[-1]["entrata"] == 400.0 and seen[-1]["h"] == 10


async def test_bad_brackets_never_reach_neurograph(env, neurograph, monkeypatch):
    url, seen = neurograph
    _configure(monkeypatch, url)
    env["qs"].set_bars(SYM, _bars(300))
    for args in ({"side": "buy", "stop": "410", "target": "420"},      # stop above the entry
                 {"side": "sell", "stop": "380", "target": "370"},     # stop below the entry
                 {"side": "hold", "stop": "380", "target": "420"},
                 {"side": "buy", "stop": "-1", "target": "420"},
                 {"side": "buy", "stop": "380", "target": "420", "horizon": 21}):
        err, out = await env["call"]("get_bracket_odds", {"symbol": SYM, **args})
        assert err and out["code"] == "INVALID_ORDER", (args, out)
    assert not seen


async def test_short_history(env, neurograph, monkeypatch):
    url, seen = neurograph
    _configure(monkeypatch, url)
    env["qs"].set_bars(SYM, _bars(50))
    err, out = await env["call"]("get_bracket_odds", {"symbol": SYM, "side": "buy", "stop": "140", "target": "160"})
    assert err and out["code"] == "PROVIDER_UNAVAILABLE" and out["details"]["bars"] == 50
    assert not seen


async def test_neurograph_down(env, monkeypatch):
    _configure(monkeypatch, "http://127.0.0.1:9/api/serie")
    env["qs"].set_bars(SYM, _bars(300))
    err, out = await env["call"]("get_bracket_odds", {"symbol": SYM, "side": "buy", "stop": "380", "target": "420"})
    assert err and out["code"] == "PROVIDER_UNAVAILABLE"


async def test_neurograph_unexpected_answer(env, neurograph_odd, monkeypatch):
    url, seen = neurograph_odd
    _configure(monkeypatch, url)
    env["qs"].set_bars(SYM, _bars(300))
    err, out = await env["call"]("get_bracket_odds", {"symbol": SYM, "side": "buy", "stop": "380", "target": "420"})
    assert seen and err and out["code"] == "PROVIDER_UNAVAILABLE"


async def test_cost_bp_absent_leaves_the_request_unchanged(env, neurograph, monkeypatch):
    url, seen = neurograph
    _configure(monkeypatch, url)
    env["qs"].set_bars(SYM, _bars(300))
    err, out = await env["call"]("get_bracket_odds", {"symbol": SYM, "side": "buy", "stop": "387", "target": "423"})
    assert not err, out
    assert "costo_pb" not in seen[-1] and "cost_bp_per_side" not in out


@pytest.mark.parametrize("cost", [1, "1.5", 0, 200])
async def test_cost_bp_is_sent(env, neurograph, monkeypatch, cost):
    url, seen = neurograph
    _configure(monkeypatch, url)
    env["qs"].set_bars(SYM, _bars(300))
    err, out = await env["call"]("get_bracket_odds", {"symbol": SYM, "side": "buy", "stop": "387", "target": "423",
                                                      "cost_bp": cost})
    assert not err, out
    assert seen[-1]["costo_pb"] == float(cost) and out["cost_bp_per_side"] == float(cost)


@pytest.mark.parametrize("cost", [-1, 200.5, "abc", "nan"])
async def test_bad_cost_bp_never_reaches_neurograph(env, neurograph, monkeypatch, cost):
    url, seen = neurograph
    _configure(monkeypatch, url)
    env["qs"].set_bars(SYM, _bars(300))
    err, out = await env["call"]("get_bracket_odds", {"symbol": SYM, "side": "buy", "stop": "387", "target": "423",
                                                      "cost_bp": cost})
    assert err and out["code"] == "INVALID_ORDER" and not seen
