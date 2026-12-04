"""«Posta di Sestante» (neurograph.posta): the mailbox parser (real structure and malformed input), the URL derived
from the export's host, the Redis copy (fresh, stale, Sestante down) and the pulse on the river."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import respx

from smtrading.common.config import get_settings
from smtrading.flow import pulses
from smtrading.neurograph import indirizzo, posta

FIX = Path(__file__).resolve().parent.parent / "fixtures" / "neurograph"
NOW = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
BASE = "http://10.9.9.9:18088/api/smtrading"


class FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.pulses: list[tuple] = []

    async def get(self, k):
        return self.kv.get(k)

    async def set(self, k, v, ex=None):
        self.kv[k] = v

    async def delete(self, *ks):
        for k in ks:
            self.kv.pop(k, None)

    async def exists(self, k):
        return int(k in self.kv)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("SMT_DATABASE_URL", "postgresql+asyncpg://x/y")
    monkeypatch.setenv("SMT_REDIS_URL", "redis://x")
    monkeypatch.setenv("SMT_MASTER_KEY", "k")
    monkeypatch.setenv("SMT_ADMIN_EMAIL", "a@example.com")
    monkeypatch.setenv("SMT_ADMIN_PASSWORD", "p")
    monkeypatch.setenv("SMT_NEUROGRAPH_EXPORT_URL", "http://10.9.9.9:18088/api/dati/smtrading")
    get_settings.cache_clear()


@pytest.fixture
def seen(monkeypatch):
    out: list[tuple] = []

    async def add(redis, kind, *values, ok=True, n=1, now=None):
        out.append((kind, *values, ok))

    monkeypatch.setattr(pulses, "add", add)
    return out


@pytest.fixture
def ng(monkeypatch):
    """The env values (no stored address): the mailbox on the export's host."""
    conf = indirizzo._from_env()

    async def risolvi(*_a, **_k):
        return conf

    monkeypatch.setattr(posta, "risolvi", risolvi)
    return conf


def test_urls_from_the_export_host(ng):
    assert ng.posta == f"{BASE}/posta.md" and ng.guida == f"{BASE}/guida.md" and ng.timeout_posta == 10


async def test_switched_off_shows_the_last_copy(ng, seen):
    off = indirizzo.da_valori({**indirizzo.DEFAULTS, "posta_on": False})
    r = FakeRedis()
    r.kv[posta.KEY + "posta"] = json.dumps({"at": "2026-12-04T08:00:00+00:00", "testo": "## 1. A"})
    got = await posta.load(r, posta.POSTA, off, now=NOW)
    assert got["raggiungibile"] is False and got["avviso"] == posta.OFF and got["testo"] == "## 1. A" and seen == []


def test_parse_the_real_structure():
    p = posta.parse_posta((FIX / "posta.md").read_text())
    assert p["introduzione"].startswith("I messaggi sono informazioni fra colleghi")
    assert [m["numero"] for m in p["messaggi"]] == [7, 2, 1]  # newest first
    new, _, old = p["messaggi"]
    assert new["oggetto"] == "Storico: cinque tipi nuovi"
    assert new["mittente"] == "SMTrading (sessione Claude SMTrading)" and new["aperta"] is True
    assert new["quando"] == "2026-12-04T09:09:57"
    assert old["aperta"] is False and old["mittente"] == "Neurograph"
    assert old["corpo"].startswith("Ciao, sono la sessione Claude")
    assert "\n- ordine stop 478,33;" in old["corpo"] and ">" not in old["corpo"]


def test_parse_malformed_input():
    assert posta.parse_posta("") == {"introduzione": "", "messaggi": []}
    assert posta.parse_posta("solo testo\n\x00senza messaggi")["messaggi"] == []
    text = ("## Senza numero\n\nnessuna riga di stato\n\n"
            "## 3. Ora sbagliata\nX · ieri · aperta\n> corpo\n"
            "## 4.\nY · 2026-12-01T10:00:00 · forse\n"
            "## 5. Controllo\x07\nZ · 2026-12-02T10:00:00 · CHIUSA\n<script>alert(1)</script>\r\n")
    ms = {m["numero"]: m for m in posta.parse_posta(text)["messaggi"]}
    assert ms[None]["oggetto"] == "Senza numero" and ms[None]["mittente"] is None
    assert ms[None]["aperta"] is None and ms[None]["corpo"] == "nessuna riga di stato"
    assert ms[3]["mittente"] == "X" and ms[3]["quando"] is None and ms[3]["aperta"] is True and ms[3]["corpo"] == "corpo"
    assert ms[4]["oggetto"] == "(senza oggetto)" and ms[4]["mittente"] is None  # «forse» is no state: body
    assert ms[4]["corpo"].startswith("Y · ")
    assert ms[5]["oggetto"] == "Controllo" and ms[5]["aperta"] is False
    assert ms[5]["corpo"] == "<script>alert(1)</script>"  # kept as text: the portal never renders raw HTML


def test_parse_caps():
    many = "\n".join(f"## {i}. M\nN · 2026-12-01T10:00:00 · aperta\n> " + "x" * 30_000 for i in range(600))
    ms = posta.parse_posta(many)["messaggi"]
    assert len(ms) == posta.MAX_MESSAGES and all(len(m["corpo"]) == posta.MAX_BODY for m in ms)


@respx.mock
async def test_fetch_then_cache(ng, seen):
    route = respx.get(f"{BASE}/posta.md").mock(return_value=httpx.Response(200, text=(FIX / "posta.md").read_text()))
    r = FakeRedis()
    got = await posta.load(r, posta.POSTA, ng, now=NOW)
    assert got["raggiungibile"] and got["aggiornata"] == NOW.isoformat() and got["avviso"] is None
    again = await posta.load(r, posta.POSTA, ng, now=NOW + timedelta(seconds=posta.FRESH_S - 1))
    assert again["testo"] == got["testo"] and route.call_count == 1  # fresh copy: no call
    await posta.load(r, posta.POSTA, ng, now=NOW + timedelta(seconds=posta.FRESH_S + 1))
    assert route.call_count == 2
    await posta.load(r, posta.POSTA, ng, refresh=True, now=NOW + timedelta(seconds=posta.FRESH_S + 2))
    assert route.call_count == 3
    assert seen == [("ng_posta", "posta", True)] * 3


@respx.mock
async def test_down_shows_the_last_copy(ng, seen):
    respx.get(f"{BASE}/guida.md").mock(side_effect=httpx.ConnectTimeout("vpn"))
    r = FakeRedis()
    got = await posta.load(r, posta.GUIDA, ng, now=NOW)
    assert got == {"raggiungibile": False, "aggiornata": None, "testo": None, "avviso": posta.UNREACHABLE}
    r.kv.pop(posta.KEY + "guida:giu")
    r.kv[posta.KEY + "guida"] = json.dumps({"at": "2026-12-04T08:00:00+00:00", "testo": "# vecchia"})
    got = await posta.load(r, posta.GUIDA, ng, now=NOW)
    assert got["raggiungibile"] is False and got["aggiornata"] == "2026-12-04T08:00:00+00:00"
    assert got["testo"] == "# vecchia" and got["avviso"] == "Sestante non raggiungibile (VPN spenta?)"
    assert seen == [("ng_posta", "guida", False)] * 2
    await posta.load(r, posta.GUIDA, ng, now=NOW)  # down marker: no new call while it lasts
    assert len(seen) == 2


@respx.mock
async def test_http_error_and_broken_cache(ng, seen):
    respx.get(f"{BASE}/posta.md").mock(return_value=httpx.Response(500))
    r = FakeRedis()
    r.kv[posta.KEY + "posta"] = "{not json"
    out = await posta.posta(r)
    assert out["raggiungibile"] is False and out["messaggi"] == [] and out["aperti"] == 0
    assert out["aggiornata"] is None


@respx.mock
async def test_posta_and_guida_payloads(ng, seen):
    respx.get(f"{BASE}/posta.md").mock(return_value=httpx.Response(200, text=(FIX / "posta.md").read_text()))
    respx.get(f"{BASE}/guida.md").mock(return_value=httpx.Response(200, text=(FIX / "guida.md").read_text()))
    r = FakeRedis()
    p = await posta.posta(r)
    assert p["raggiungibile"] and p["aperti"] == 2 and len(p["messaggi"]) == 3 and "testo" not in p
    g = await posta.guida(r)
    assert g["raggiungibile"] and g["testo"].startswith("# Guida agli strumenti")
