"""get_portfolio_risk on the live fixture server, against a fake Sestante «serie» endpoint (05/12/2026); and the key
SMTrading presents to Sestante's tools (`SMT_SESTANTE_KEY`)."""

import json
import threading
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.config import get_settings
from smtrading.common.db import make_engine
from smtrading.engine.execution import execute_fill
from smtrading.engine.models import Order, OrderSide, OrderStatus, OrderType
from smtrading.events import discard_post_commit
from smtrading.seed import run_seed

D = Decimal
# the shape of Sestante's live answer of 05/12/2026
RISK = {"var95_pct": 1.253, "es95_pct": 1.55, "sigma_pct": 0.667,
        "posizioni": [{"simbolo": "ENI.MI", "peso_pct": 1.6, "volatilita_giorno_pct": 1.038, "contributo_rischio_pct": 100.0}],
        "coppie_legate": [], "esposizione_lorda_pct": 1.6, "esposizione_netta_pct": 1.6, "posizioni_effettive": 1.0,
        "storica_var95_pct": 1.157, "sforamenti_ultimi_250": 5.2, "pesi_su": "patrimonio", "al": "2026-12-04",
        "metodo": "har_aci", "nota": "Perdita che il portafoglio supera", "var95": 1253.0, "es95": 1550.0, "esclusi": []}


def _fake(answers: dict, status: int = 200):
    seen: list[dict] = []

    class Fake(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append({"path": self.path, "auth": self.headers.get("Authorization"), **body})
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
def sestante():
    yield from _fake({"portafoglio": RISK, "short": {"semaforo": "verde"}})


@pytest.fixture
def sestante_odd():
    yield from _fake({"portafoglio": {**RISK, "var95_pct": None}})


def _configure(monkeypatch, url, key=None):
    monkeypatch.setenv("SMT_NEUROGRAPH_URL", url)
    if key is None:
        monkeypatch.delenv("SMT_SESTANTE_KEY", raising=False)
    else:
        monkeypatch.setenv("SMT_SESTANTE_KEY", key)
    get_settings.cache_clear()


async def _with_position(srv):
    qs = srv.qs
    qs.set_quote("ENI.MI", D(16), D(16), D(16))
    engine = make_engine(srv.db_url)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        await run_seed(s)
        o = Order(portfolio_id=srv.demo_id, symbol="ENI.MI", side=OrderSide.buy, type=OrderType.market,
                  qty=D(100), status=OrderStatus.new)
        s.add(o)
        await s.flush()
        quote = (await qs.get_quotes(["ENI.MI"]))["ENI.MI"]
        assert await execute_fill(s, qs, o.id, quote=quote) is not None
        await s.commit()
        discard_post_commit(s)
    await engine.dispose()


async def test_listed(mcp_server, mcp_list_tools):
    assert "get_portfolio_risk" in await mcp_list_tools(mcp_server.url, mcp_server.token)


async def test_portfolio_risk(mcp_server, mcp_call, sestante, monkeypatch):
    url, seen = sestante
    _configure(monkeypatch, url, key="sst_test_key_0123456789")
    await _with_position(mcp_server)
    err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_portfolio_risk",
                              {"portfolio_id": str(mcp_server.demo_id)})
    assert not err, out
    sent = seen[-1]
    assert sent["path"] == "/api/serie/portafoglio" and sent["auth"] == "Bearer sst_test_key_0123456789"
    assert sent["posizioni"] == [{"simbolo": "ENI.MI", "valore": 1600.0}] and sent["escludi_mancanti"] is True
    assert sent["valore_totale"] > 90000 and set(sent["chiamante"]) == {"tipo", "nome"}
    assert out["var95_pct"] == 1.253 and out["es95_pct"] == 1.55 and out["var95_eur"] == 1253.0
    assert out["positions"] == [{"symbol": "ENI.MI", "weight_pct": 1.6, "daily_vol_pct": 1.038, "risk_share_pct": 100.0}]
    assert out["breaches_last_250_pct"] == 5.2 and out["excluded"] == [] and out["as_of"] == "2026-12-04"
    assert "never an order signal" in out["note"] and out["note_it"].startswith("Perdita")


async def test_portfolio_risk_no_positions(mcp_server, mcp_call, sestante, monkeypatch):
    url, seen = sestante
    _configure(monkeypatch, url)
    err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_portfolio_risk",
                              {"portfolio_id": str(mcp_server.demo_id)})
    assert not err, out
    assert out["positions"] == [] and out["var95_pct"] == 0.0 and not seen


async def test_portfolio_risk_unexpected(mcp_server, mcp_call, sestante_odd, monkeypatch):
    url, seen = sestante_odd
    _configure(monkeypatch, url)
    await _with_position(mcp_server)
    err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_portfolio_risk",
                              {"portfolio_id": str(mcp_server.demo_id)})
    assert seen and err and out["code"] == "PROVIDER_UNAVAILABLE"


async def test_no_key_no_header(mcp_server, mcp_call, sestante, monkeypatch):
    """Without SMT_SESTANTE_KEY the call goes as before, with no Authorization header."""
    url, seen = sestante
    _configure(monkeypatch, url)
    await _with_position(mcp_server)
    err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_portfolio_risk",
                              {"portfolio_id": str(mcp_server.demo_id)})
    assert not err, out
    assert seen[-1]["auth"] is None
