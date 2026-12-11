"""The forecasting service of the home PC (tools/windows/previsione/servizio.py) with a fake model: its HTTP contract
is the one the «banco di prova» calls (smtrading.banco.motori.prevedi), one model at a time, idle unload, the weights
checked before use. No torch, no network."""

import hashlib
import importlib.util
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from smtrading.banco import motori, usi
from smtrading.banco.motori import Contesto, NonDisponibile

ROOT = Path(__file__).resolve().parents[4] / "tools" / "windows" / "previsione"


def _load():
    spec = importlib.util.spec_from_file_location("smt_previsione_servizio", ROOT / "servizio.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


srv = _load()


class Orologio:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def gestore(tmp_path, orologio=None, rotto=None):
    loaded, freed = [], []

    def caricatore(spec, cartella):
        if rotto:
            raise RuntimeError(rotto)
        loaded.append(spec.repo)

        def prevedi(serie, orizzonte):
            step = serie[-1] - serie[-2]
            return [serie[-1] + step * (h + 1) for h in range(orizzonte)]

        return prevedi

    def scaricatore(spec, base):
        return base / spec.repo

    g = srv.Gestore(caricatore=caricatore, base=tmp_path, ttl_s=600, scaricatore=scaricatore,
                    dispositivo=lambda: "NVIDIA GeForce RTX 5060 Ti", orologio=orologio or Orologio())
    orig = g._libera

    def libera():
        if g.nome:
            freed.append(g.nome)
        orig()

    g._libera = libera
    return g, loaded, freed


def client(g):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=srv.crea_app(g)), base_url="http://prev.test")


def test_served_models_are_the_bench_candidates():
    assert set(srv.MODELLI) == set(usi.PREVISIONE) - set(usi.PREVISIONE_BASE)
    assert "moirai-2.0-r-small" in srv.NON_SERVITI
    for s in srv.MODELLI.values():
        assert len(s.revisione) == 40 and len(s.sha256) == 64 and s.byte > 0
    assert srv.PORTA == 8093 and srv.HOST == "127.0.0.1"


async def test_salute_and_prevedi(tmp_path):
    g, loaded, _ = gestore(tmp_path)
    async with client(g) as http:
        s = (await http.get("/salute")).json()
        r = await http.post("/prevedi", json={"modello": "chronos-bolt-small", "serie": [1.0, 2.0, 3.0],
                                              "orizzonte": 3})
        s2 = (await http.get("/salute")).json()
    assert s["ok"] and s["dispositivo"] == "NVIDIA GeForce RTX 5060 Ti" and s["caricato"] is None
    assert [m["modello"] for m in s["modelli"]] == list(srv.MODELLI)
    assert not any(m["scaricato"] for m in s["modelli"])
    assert r.status_code == 200
    body = r.json()
    assert body["modello"] == "chronos-bolt-small" and body["previsione"] == [4.0, 5.0, 6.0]
    assert loaded == ["amazon/chronos-bolt-small"] and s2["caricato"] == "chronos-bolt-small"


@pytest.mark.parametrize("body,status", [
    ({"modello": "moirai-2.0-r-small", "serie": [1.0, 2.0], "orizzonte": 5}, 404),
    ({"modello": "gpt-9", "serie": [1.0, 2.0], "orizzonte": 5}, 404),
    ({"modello": "chronos-2", "serie": [1.0], "orizzonte": 5}, 422),
    ({"modello": "chronos-2", "serie": [1.0, 2.0], "orizzonte": 0}, 422),
    ({"modello": "chronos-2", "serie": [1.0, 2.0], "orizzonte": 10_000}, 422),
    ({"modello": "chronos-2", "serie": [1.0, "x"], "orizzonte": 5}, 422),
])
async def test_bad_requests(tmp_path, body, status):
    g, loaded, _ = gestore(tmp_path)
    async with client(g) as http:
        r = await http.post("/prevedi", json=body)
    assert r.status_code == status and loaded == []
    if status == 404:
        assert r.json()["errore"]


async def test_one_model_at_a_time_and_idle_unload(tmp_path):
    clock = Orologio()
    g, loaded, freed = gestore(tmp_path, orologio=clock)
    req = {"serie": [1.0, 2.0], "orizzonte": 1}
    async with client(g) as http:
        await http.post("/prevedi", json={"modello": "chronos-2", **req})
        await http.post("/prevedi", json={"modello": "chronos-2", **req})
        await http.post("/prevedi", json={"modello": "timesfm-2.5-200m", **req})
    assert loaded == ["amazon/chronos-2", "google/timesfm-2.5-200m-pytorch"]  # loaded once, then swapped
    assert freed == ["chronos-2"]
    clock.t += 599
    assert not g.libera_se_inattivo()
    clock.t += 1
    assert g.libera_se_inattivo() and g.nome is None and freed == ["chronos-2", "timesfm-2.5-200m"]


async def test_model_that_does_not_load_is_503(tmp_path):
    g, _, _ = gestore(tmp_path, rotto="CUDA error: no kernel image is available")
    async with client(g) as http:
        r = await http.post("/prevedi", json={"modello": "chronos-2", "serie": [1.0, 2.0], "orizzonte": 1})
    assert r.status_code == 503 and "no kernel image" in r.json()["errore"]


async def test_the_bench_talks_to_the_service(tmp_path):
    """smtrading.banco.motori.prevedi against the real app: values through, Moirai «non disponibile» with the reason."""
    g, _, _ = gestore(tmp_path)
    async with client(g) as http:
        ctx = Contesto(http=http, llm_url="http://llm.test", fonte=None, fino_a=datetime(2026, 12, 11, tzinfo=UTC),
                       previsione_url="http://prev.test")
        out, secs = await motori.prevedi(ctx, "chronos-bolt-base", [10.0, 11.0, 12.0], 5)
        with pytest.raises(NonDisponibile, match="licenza non commerciale"):
            await motori.prevedi(ctx, "moirai-2.0-r-small", [10.0, 11.0], 5)
    assert out == [13.0, 14.0, 15.0, 16.0, 17.0] and secs >= 0


def _spec(data: bytes):
    return srv.Spec("chronos", "amazon/finto", "0" * 40, len(data), hashlib.sha256(data).hexdigest(), "finto")


def test_download_checks_size_and_sha256(tmp_path):
    good = b"pesi" * 100
    spec = _spec(good)
    calls = []

    def download(s, cartella, data=good):
        calls.append(s.repo)
        (cartella / srv.FILE_CONFIG).write_text("{}")
        (cartella / srv.FILE_PESI).write_bytes(data)

    cartella = srv.scarica(spec, tmp_path, download)
    assert cartella == tmp_path / "amazon--finto" / ("0" * 40)
    assert (cartella / ".verificato").read_text() == spec.sha256
    assert srv.scarica(spec, tmp_path, download) == cartella and calls == ["amazon/finto"]  # kept, not downloaded again

    bad = _spec(b"altro" * 80)  # the SHA-256 of another file: right size, wrong content
    with pytest.raises(srv.ErroreModello, match="SHA-256"):
        srv.scarica(srv.Spec("chronos", "amazon/rotto", "1" * 40, len(good), bad.sha256, "x"), tmp_path, download)
    assert not (tmp_path / "amazon--rotto" / ("1" * 40)).exists()  # wrong weights deleted

    with pytest.raises(srv.ErroreModello, match="byte"):
        srv.scarica(srv.Spec("chronos", "amazon/corto", "2" * 40, len(good) + 1, spec.sha256, "x"), tmp_path, download)

    def offline(s, cartella):
        raise OSError("rete assente")

    with pytest.raises(srv.ErroreModello, match="rete assente"):
        srv.scarica(srv.Spec("chronos", "amazon/altro", "3" * 40, 1, "a" * 64, "x"), tmp_path, offline)


def test_install_script():
    """install.ps1: UTF-8 with BOM (Windows PowerShell 5.1), the service's port, torch pinned by URL and SHA-256 for
    Python 3.12, the task runs `servizio.py --servi`."""
    import re

    raw = (ROOT / "install.ps1").read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    ps = raw.decode("utf-8-sig")
    assert f'[string]$Listen = "{srv.HOST}:{srv.PORTA}"' in ps
    assert re.search(r'\$TorchWheel = "https://download\.pytorch\.org/whl/cu13\d/torch-[\d.]+%2Bcu13\d-cp312-cp312-'
                     r'win_amd64\.whl#sha256=[0-9a-f]{64}"', ps)
    assert "--servi --porta $Port" in ps and '$TaskName = "SMTrading previsione"' in ps
    req = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    pins = [line.split("#")[0].strip() for line in req.splitlines() if line.split("#")[0].strip()]
    assert any(x.startswith("chronos-forecasting==") for x in pins) and any(x.startswith("timesfm==") for x in pins)
    assert not any(x.startswith("torch") for x in pins)  # torch only from the pinned CUDA wheel
