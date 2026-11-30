"""`/api/neurograph-lab`: the «Neurograph» page, the agents' Neurograph tools by hand (admin only, never MCP),
against a fake Neurograph «serie» endpoint."""

# ruff: noqa: F811  (the `admin` fixture of test_admin_markets_explore, imported then requested)

import json
import threading
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from test_admin_markets_explore import admin  # noqa: F401

from smtrading.common.config import get_settings
from smtrading.marketdata.types import Bar

D = Decimal
SYM = "BTC-USD"
NOW = datetime.now(UTC).replace(second=0, microsecond=0)


def _bars(n: int) -> list[Bar]:
    return [Bar(NOW - timedelta(days=n - i), D(100 + i), D(101 + i), D(99 + i), D(100 + i), D(10))
            for i in range(n)]


RISCHIO = {"quantili": [0.1, 0.5, 0.9], "ultimo": 399.0, "prezzi": [[390, 399, 408], [386, 399, 412]],
           "forchetta80": [-0.033, 0.033], "modello": "garch", "barre_usate": 300, "sigma_h": 0.03,
           "eventi": [{"tipo": "fed", "data": "2026-12-10", "fra_barre": 2}]}
REGIME = {"modello": "garch", "volatilita": {"sigma_h_pct": 6.1, "recente_h_pct": 5.2, "percentile": 0.81, "livello": "alta", "storia_barre": 280},
          "movimento": {"rend_20_pct": 4.0, "rend_60_pct": 12.5, "dal_massimo_20_pct": -1.2, "dal_massimo_252_pct": -1.2,
                        "posizione_252": 0.98, "barre_usate": 252},
          "insieme": None, "eventi": [], "apertura": None, "nota": "descrizione"}
BRACKET = {"p_obiettivo": 0.3258, "p_stop": 0.6397, "p_nessuno": 0.0345, "barre_medie_uscita": 2.68,
           "guadagno_pct": 6.0, "perdita_pct": 3.0, "risultato_atteso_pct": -0.164, "modello": "garch", "eventi": []}


@pytest.fixture
def neurograph(monkeypatch):
    seen: list[dict] = []

    class Fake(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append({"path": self.path, **body})
            out = RISCHIO if self.path.endswith("/rischio") else REGIME if self.path.endswith("/regime") else BRACKET
            b = json.dumps(out).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("SMT_NEUROGRAPH_URL", f"http://127.0.0.1:{srv.server_address[1]}/api/serie")
    get_settings.cache_clear()
    yield seen
    srv.shutdown()
    get_settings.cache_clear()


async def test_bars_and_forecast(admin, neurograph):
    admin.qs.set_bars(SYM, _bars(300))
    r = await admin.client.get(f"/api/neurograph-lab/{SYM.lower()}", params={"horizon": 2})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["symbol"] == SYM and b["asset_class"] == "crypto" and b["timeframe"] == "1d" and b["horizon"] == 2
    assert len(b["bars"]) == 300 and b["bars"][-1]["close"] == "399" and b["error"] is None
    f = b["forecast"]
    assert f["model"] == "garch" and f["range80_pct"] == ["-3.30", "3.30"] and len(f["steps"]) == 2
    assert f["events"] == [{"type": "fed", "date": "2026-12-10", "in_bars": 2}]
    assert [s["path"] for s in neurograph] == ["/api/serie/rischio", "/api/serie/regime"] and neurograph[0]["h"] == 2
    assert len(neurograph[0]["barre"]) == 300
    assert all(s["chiamante"] == {"tipo": "pagina", "nome": "Pagina Neurograph"} for s in neurograph)
    assert b["regime"]["volatility"]["level"] == "high" and b["regime"]["movement"]["position_252"] == 0.98


async def test_neurograph_down_keeps_the_bars(admin, monkeypatch):
    monkeypatch.setenv("SMT_NEUROGRAPH_URL", "http://127.0.0.1:9/api/serie")
    get_settings.cache_clear()
    admin.qs.set_bars(SYM, _bars(300))
    r = await admin.client.get(f"/api/neurograph-lab/{SYM}")
    assert r.status_code == 200, r.text
    b = r.json()
    assert len(b["bars"]) == 300 and b["forecast"] is None and b["regime"] is None
    assert b["error"]["code"] == "PROVIDER_UNAVAILABLE"
    get_settings.cache_clear()


async def test_bracket(admin, neurograph):
    admin.qs.set_bars(SYM, _bars(300))
    r = await admin.client.post(f"/api/neurograph-lab/{SYM}/bracket",
                                json={"side": "buy", "stop": 387, "target": 423, "horizon": 7})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["p_target_first"] == "0.326" and out["p_stop_first"] == "0.640" and out["entry"] == "399"
    sent = neurograph[-1]
    assert sent["path"] == "/api/serie/bracket" and sent["lato"] == "long" and sent["h"] == 7


async def test_bad_bracket_never_reaches_neurograph(admin, neurograph):
    admin.qs.set_bars(SYM, _bars(300))
    for body in ({"side": "buy", "stop": 410, "target": 420},
                 {"side": "hold", "stop": 380, "target": 420},
                 {"side": "buy", "stop": 380, "target": 420, "horizon": 21}):
        r = await admin.client.post(f"/api/neurograph-lab/{SYM}/bracket", json=body)
        assert r.status_code == 400 and r.json()["code"] == "INVALID_ORDER", (body, r.text)
    assert not neurograph


async def test_unknown_symbol(admin, neurograph):
    r = await admin.client.get("/api/neurograph-lab/ZZ-UNKNOWN")
    assert r.status_code == 404
    assert not neurograph
