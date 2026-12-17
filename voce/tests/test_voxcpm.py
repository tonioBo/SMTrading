import json
import os
import re

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app import mix, voxcpm
from app.server import crea_app, stato
from app.voxcpm import (
    FILTRO_B,
    ISTRUZIONE,
    SchedaPiena,
    VoxCPMTTS,
    filtra_b,
    riferimento_da,
)

from .conftest import FintaTTS, richiede_ffmpeg

SR = 48000


class FintoModello:
    """Stand-in for VoxCPM2: 10 ms of tone per character; records every call."""

    class tts_model:
        sample_rate = SR

    def __init__(self):
        self.chiamate = []
        self.rif_esisteva = []

    def generate(self, text, reference_wav_path=None, cfg_value=None, inference_timesteps=None):
        self.chiamate.append({"text": text, "rif": reference_wav_path, "cfg": cfg_value,
                              "passi": inference_timesteps})
        self.rif_esisteva.append(reference_wav_path is not None and os.path.exists(reference_wav_path))
        n = int(0.01 * len(re.sub(r"^\([^)]*\)", "", text)) * SR)  # the description is not spoken
        return 0.3 * np.sin(2 * np.pi * 200 * np.arange(n) / SR)


def _motore(**kw):
    m = FintoModello()
    semi, filtrati, svuotati, fatti = [], [], [], []

    def fabbrica():
        fatti.append(1)
        return m

    t = VoxCPMTTS(fabbrica=fabbrica, memoria_libera=kw.pop("memoria", lambda: 12 * 2**30),
                  filtro=lambda x, sr: (filtrati.append(sr), x * 0.5)[1], semina=semi.append,
                  svuota=lambda: svuotati.append(1), **kw)
    return t, m, semi, filtrati, svuotati, fatti


def test_prima_voce_progettata_poi_il_suo_riferimento():
    t, m, semi, filtrati, _, _ = _motore(riferimento="")
    t.riferimento = None
    out = t.sintetizza_episodio(["Primo paragrafo.\n\nSecondo paragrafo.", "", "Terzo segmento."])
    assert len(out) == 3 and len(out[1]) == 0
    primo, *altri = m.chiamate
    assert primo["text"] == ISTRUZIONE + "Primo paragrafo." and primo["rif"] is None
    assert [c["text"] for c in altri] == ["Secondo paragrafo.", "Terzo segmento."]
    assert len({c["rif"] for c in altri}) == 1 and altri[0]["rif"].endswith(".wav")
    assert m.rif_esisteva[1:] == [True, True]
    assert not os.path.exists(altri[0]["rif"])  # the temporary reference is removed after the episode
    assert all(c["passi"] == 30 and c["cfg"] == 2.0 for c in m.chiamate)
    assert semi == [42, 42, 42]  # seeded before every call
    assert filtrati == [SR, SR, SR]  # voce B's filter on every segment, at the model's rate
    # paragraphs joined by the paragraph pause, then filtered (x 0.5 in the fake)
    atteso = 0.01 * len("Primo paragrafo.") + 0.65 + 0.01 * len("Secondo paragrafo.")
    assert abs(len(out[0]) / SR - atteso) < 0.01


def test_riferimento_fisso_per_tutti(tmp_path):
    rif = str(tmp_path / "voce.wav")
    open(rif, "wb").close()
    t, m, *_ = _motore(riferimento=rif)
    t.sintetizza_episodio(["Uno.", "Due.\n\nTre."])
    assert [c["rif"] for c in m.chiamate] == [rif, rif, rif]
    assert all(not c["text"].startswith("(") for c in m.chiamate)
    assert os.path.exists(rif)  # never deleted


def test_scheda_piena_non_carica():
    t, _m, _, _, _, fatti = _motore(memoria=lambda: 6 * 2**30)
    with pytest.raises(SchedaPiena, match="6.0 GB liberi"):
        t.sintetizza_episodio(["Ciao."])
    assert fatti == [] and not t.caricato


def test_libera_e_ricarica():
    t, _m, _, _, svuotati, fatti = _motore()
    t.sintetizza_episodio(["Ciao."])
    assert t.caricato
    t.libera()
    assert not t.caricato and svuotati == [1]
    t.libera()  # already free: nothing
    assert svuotati == [1]
    t.sintetizza_episodio(["Ciao."])
    assert fatti == [1, 1]


def test_riferimento_da_taglia_a_una_pausa():
    voce = 0.3 * np.ones(SR * 20, dtype=np.float32)
    voce[int(11 * SR):int(11.5 * SR)] = 0  # a pause at 11 s
    voce[int(5 * SR):int(5.5 * SR)] = 0  # one before RIF_MIN_S: ignored
    r = riferimento_da(voce, SR)
    assert 11 * SR < len(r) <= 11.5 * SR
    senza = riferimento_da(0.3 * np.ones(SR * 20, dtype=np.float32), SR)
    assert len(senza) == 15 * SR  # no pause: RIF_MAX_S
    corto = riferimento_da(0.3 * np.ones(SR * 5, dtype=np.float32), SR)
    assert len(corto) == 5 * SR


def test_filtro_b_argomenti():
    assert FILTRO_B == "deesser=i=0.4,highshelf=f=7000:g=-6,lowpass=f=12000"
    visti = []

    def esegui(args, dati):
        visti.append(args)
        return dati

    x = np.linspace(-0.5, 0.5, 100).astype(np.float32)
    assert np.allclose(filtra_b(x, SR, esegui), x)
    assert visti[0][visti[0].index("-af") + 1] == FILTRO_B and visti[0][visti[0].index("-ar") + 1] == str(SR)
    assert len(filtra_b(np.zeros(0, dtype=np.float32), SR, esegui)) == 0 and len(visti) == 1


@richiede_ffmpeg
def test_filtro_b_taglia_sopra_12k():
    n = SR
    tt = np.arange(n) / SR
    alto = (0.3 * np.sin(2 * np.pi * 15000 * tt)).astype(np.float32)
    basso = (0.3 * np.sin(2 * np.pi * 300 * tt)).astype(np.float32)
    assert np.sqrt(np.mean(filtra_b(alto, SR) ** 2)) < 0.1 * np.sqrt(np.mean(alto ** 2))
    assert np.sqrt(np.mean(filtra_b(basso, SR) ** 2)) > 0.7 * np.sqrt(np.mean(basso ** 2))


# --- the service ---------------------------------------------------------------------------------------------------


class FintoVox:
    motore = "voxcpm2"
    voce = "progettata-b"
    sr = 24000

    def __init__(self, piena=False):
        self.caricato = False
        self.liberato = 0
        self.episodi = []
        self.piena = piena

    def sintetizza_episodio(self, testi):
        if self.piena:
            raise SchedaPiena("scheda con 3.0 GB liberi")
        self.caricato = True
        self.episodi.append(list(testi))
        return [np.full(int(0.01 * len(x) * self.sr), 0.1, dtype=np.float32) for x in testi]

    def sintetizza(self, testo):
        return self.sintetizza_episodio([testo])[0]

    def libera(self):
        self.caricato = False
        self.liberato += 1


def _client(vox):
    stato.tts = None
    return TestClient(crea_app(tts=FintaTTS(), voxcpm=vox))


def test_spento_come_prima(monkeypatch):
    monkeypatch.delenv("VOCE_VOXCPM", raising=False)
    stato.tts = None
    with TestClient(crea_app(tts=FintaTTS())) as c:
        assert c.get("/salute").json()["motori"] == [{"motore": "finto", "voce": "if_sara"}]
        assert c.post("/parla", json={"testo": "Ciao.", "motore": "voxcpm2"}).status_code == 422
    assert stato.voxcpm is None


def test_salute_elenca_voxcpm():
    with _client(FintoVox()) as c:
        assert c.get("/salute").json()["motori"] == [
            {"motore": "finto", "voce": "if_sara"},
            {"motore": "voxcpm2", "voce": "progettata-b", "caricato": False}]


def test_parla_voxcpm_libera_la_scheda():
    v = FintoVox()
    with _client(v) as c:
        r = c.post("/parla", json={"testo": "Ciao a tutti.", "motore": "voxcpm2"})
        assert r.status_code == 200 and r.content[:4] == b"RIFF"
    assert v.liberato == 1 and not v.caricato


def test_scheda_piena_503_e_liberata():
    v = FintoVox(piena=True)
    with _client(v) as c:
        r = c.post("/parla", json={"testo": "Ciao.", "motore": "voxcpm2"})
        assert r.status_code == 503 and "liberi" in r.json()["detail"]
    assert v.liberato == 1


@richiede_ffmpeg
def test_episodio_voxcpm_una_chiamata():
    v = FintoVox()
    with _client(v) as c:
        body = {"edizione": "usa", "motore": "voxcpm2", "segmenti": [
            {"tipo": "apertura", "testo": "x" * 300}, {"tipo": "conti", "testo": ""},
            {"tipo": "chiusura", "testo": "z" * 100}]}
        r = c.post("/episodio", json=body)
        assert r.status_code == 200, r.text
        assert r.headers["x-motore"] == "voxcpm2"
    assert v.episodi == [["x" * 300, "z" * 100]] and v.liberato == 1


def test_episodio_voxcpm_scheda_piena_503(monkeypatch):
    v = FintoVox(piena=True)
    monkeypatch.setattr("app.mix.episodio", lambda *a, **k: pytest.fail("no mix without voice"))
    with _client(v) as c:
        r = c.post("/episodio", json={"motore": "voxcpm2", "segmenti": [{"tipo": "apertura", "testo": "Ciao."}]})
        assert r.status_code == 503
    assert v.liberato == 1


def test_libera_endpoint():
    v = FintoVox()
    v.caricato = True
    with _client(v) as c:
        assert c.post("/libera").json() == {"ok": True, "caricato": False}
    assert v.liberato == 1


def test_crea_da_ambiente(monkeypatch):
    monkeypatch.setenv("VOCE_VOXCPM", "1")
    stato.tts = None
    with TestClient(crea_app(tts=FintaTTS())) as c:
        motori = c.get("/salute").json()["motori"]
    assert motori[1] == {"motore": "voxcpm2", "voce": "progettata-b", "caricato": False}
    assert isinstance(stato.voxcpm, voxcpm.VoxCPMTTS)
    stato.voxcpm = None


# -- the OpenAI-shaped adapter for the SMMesh node (contract 0.5.0, 17/12) ------------------------------------------


def test_v1_models_solo_voxcpm2():
    with _client(FintoVox()) as c:
        assert c.get("/v1/models").json() == {"object": "list", "data": [{"id": "voxcpm2", "object": "model"}]}


def test_v1_models_vuoto_senza_voxcpm(monkeypatch):
    monkeypatch.delenv("VOCE_VOXCPM", raising=False)
    stato.tts = None
    with TestClient(crea_app(tts=FintaTTS())) as c:
        assert c.get("/v1/models").json() == {"object": "list", "data": []}  # never Kokoro
        r = c.post("/v1/audio/speech", json={"model": "voxcpm2", "input": "Ciao."})
        assert r.status_code == 404 and r.json()["error"]["code"] == "model_not_found"


def test_v1_speech_testo_wav_e_scheda_liberata():
    v = FintoVox()
    with _client(v) as c:
        r = c.post("/v1/audio/speech", json={"model": "voxcpm2", "input": "Ciao a tutti.", "voice": "b",
                                             "response_format": "wav", "qualcosa": "in più"})
        assert r.status_code == 200 and r.headers["content-type"] == "audio/wav" and r.content[:4] == b"RIFF"
        assert r.headers["x-motore"] == "voxcpm2"
    assert v.episodi == [["Ciao a tutti."]] and v.liberato == 1


def test_v1_speech_kokoro_mai():
    with _client(FintoVox()) as c:
        r = c.post("/v1/audio/speech", json={"model": "finto", "input": "Ciao."})
        assert r.status_code == 404 and r.json()["error"]["code"] == "model_not_found"


def test_v1_speech_solo_wav():
    with _client(FintoVox()) as c:
        r = c.post("/v1/audio/speech", json={"model": "voxcpm2", "input": "Ciao.", "response_format": "mp3"})
        assert r.status_code == 400 and r.json()["error"]["code"] == "unsupported_response_format"


def test_v1_speech_puntata_intera_una_richiesta(monkeypatch):
    v = FintoVox()
    visti = []

    def finto_mix(seg, sr, edizione, seed):
        visti.append(([t for t, _ in seg], sr, edizione, seed))
        return np.full(44100, 1.5, dtype=np.float32), {"apertura": 3.0, "chiusura": 1.0}  # a peak over 1

    monkeypatch.setattr("app.mix.episodio_pcm", finto_mix)
    with _client(v) as c:
        r = c.post("/v1/audio/speech", json={
            "model": "voxcpm2", "input": "tutto", "voice": "b", "response_format": "wav", "edizione": "ita",
            "seed": 9, "segmenti": [{"tipo": "apertura", "testo": "x" * 300}, {"tipo": "conti", "testo": ""},
                                    {"tipo": "chiusura", "testo": "z" * 100}]})
        assert r.status_code == 200, r.text
        assert json.loads(r.headers["x-segmenti-secondi"]) == {"apertura": 3.0, "chiusura": 1.0}
    assert v.episodi == [["x" * 300, "z" * 100]] and v.liberato == 1  # one call, the card freed
    assert visti == [(["apertura", "chiusura"], 24000, "ita", 9)]
    x, sr = mix.da_wav(r.content)
    assert sr == mix.SR and abs(float(np.max(np.abs(x))) - 0.98) < 0.01  # scaled under the clip, never clipped


def test_v1_speech_scheda_piena_503_openai():
    v = FintoVox(piena=True)
    with _client(v) as c:
        r = c.post("/v1/audio/speech", json={"model": "voxcpm2", "input": "Ciao."})
        assert r.status_code == 503
        assert r.json()["error"]["code"] == "vram_insufficient" and "liberi" in r.json()["error"]["message"]
    assert v.liberato == 1


def test_v1_speech_senza_testo_422():
    with _client(FintoVox()) as c:
        assert c.post("/v1/audio/speech", json={"model": "voxcpm2", "input": "  "}).status_code == 422


def test_v1_unload_sempre_200():
    v = FintoVox()
    with _client(v) as c:
        assert c.post("/v1/unload").status_code == 200  # not loaded: 200 too
        v.caricato = True
        assert c.post("/v1/unload").json() == {"ok": True, "caricato": False}
    assert v.liberato == 2 and not v.caricato


def test_da_wav_e_sotto_picco():
    x = np.array([0.0, 0.5, -0.5, 0.25], dtype=np.float32)
    y, sr = mix.da_wav(mix.wav_bytes(x, 22050))
    assert sr == 22050 and np.allclose(y, x, atol=1e-4)
    assert np.allclose(mix.sotto_picco(np.array([2.0, -1.0], dtype=np.float32)), [0.98, -0.49])
    assert np.allclose(mix.sotto_picco(x), x)
    with pytest.raises(ValueError):
        mix.da_wav(b"non un wav")


def test_codifica_wav_non_valido_422():
    with _client(FintoVox()) as c:
        assert c.post("/codifica", content=b"niente", headers={"content-type": "audio/wav"}).status_code == 422


@richiede_ffmpeg
def test_codifica_mp3_con_durata():
    wav = mix.wav_bytes(0.1 * np.sin(2 * np.pi * 220 * np.arange(2 * mix.SR) / mix.SR), mix.SR)
    with _client(FintoVox()) as c:
        r = c.post("/codifica", content=wav, headers={"content-type": "audio/wav"})
        assert r.status_code == 200 and r.headers["content-type"] == "audio/mpeg"
        assert abs(float(r.headers["x-durata-secondi"]) - 2.0) < 0.2


# -- short pieces (prova vera 17/12: the 1.768-character «conti» paragraph in one call read wrong numbers) ----------

CONTI_LUNGO = " ".join(f"Titolo numero {i}, una frazione di azione: una perdita latente di {i},{i}9 euro, meno {i},26 "
                       f"per cento, con lo stop a {i}.0{i}0 dollari." for i in range(1, 13))


def test_paragrafo_lungo_a_pezzi_corti_stesso_riferimento_e_seme(tmp_path):
    rif = str(tmp_path / "voce.wav")
    open(rif, "wb").close()
    t, m, semi, _, _, _ = _motore(riferimento=rif)
    assert len(CONTI_LUNGO) > 1000
    out = t.sintetizza_episodio([CONTI_LUNGO])
    testi = [c["text"] for c in m.chiamate]
    assert len(testi) >= 3 and all(len(x) <= voxcpm.MAX_PEZZO for x in testi)
    assert " ".join(testi) == CONTI_LUNGO  # whole sentences, in order, nothing lost
    assert {c["rif"] for c in m.chiamate} == {rif}
    assert semi == [42] * len(testi)
    # pieces of one paragraph joined by the short pause, not the paragraph pause
    atteso = sum(0.01 * len(x) for x in testi) + voxcpm.PAUSA_PEZZO * (len(testi) - 1)
    assert abs(len(out[0]) / SR - atteso) < 0.01
    assert 0 < voxcpm.PAUSA_PEZZO < voxcpm.PAUSA_PARAGRAFO


def test_pezzi_senza_riferimento_il_primo_pezzo_fa_da_riferimento():
    t, m, *_ = _motore(riferimento="")
    t.riferimento = None
    t.sintetizza_episodio([CONTI_LUNGO + "\n\nUltimo paragrafo."])
    primo, *altri = m.chiamate
    assert primo["text"].startswith(ISTRUZIONE) and primo["rif"] is None
    assert len(primo["text"]) - len(ISTRUZIONE) <= voxcpm.MAX_PEZZO
    assert len(altri) >= 3 and len({c["rif"] for c in altri}) == 1 and altri[0]["rif"] is not None
    assert altri[-1]["text"] == "Ultimo paragrafo."


def test_paragrafi_e_pezzi_pause_diverse(tmp_path):
    rif = str(tmp_path / "voce.wav")
    open(rif, "wb").close()
    t, m, *_ = _motore(riferimento=rif)
    out = t.sintetizza_episodio([CONTI_LUNGO + "\n\nFine."])
    testi = [c["text"] for c in m.chiamate]
    atteso = (sum(0.01 * len(x) for x in testi) + voxcpm.PAUSA_PEZZO * (len(testi) - 2)
              + voxcpm.PAUSA_PARAGRAFO)
    assert abs(len(out[0]) / SR - atteso) < 0.01


def test_riferimento_mancante_avvisa_e_usa_la_voce_progettata(tmp_path, caplog):
    t, m, *_ = _motore(riferimento=str(tmp_path / "non-esiste.wav"))
    with caplog.at_level("WARNING", logger="voce.voxcpm"):
        t.sintetizza_episodio(["Uno.", "Due."])
    assert "non-esiste.wav" in caplog.text
    assert m.chiamate[0]["text"] == ISTRUZIONE + "Uno." and m.chiamate[0]["rif"] is None
    assert m.chiamate[1]["rif"] is not None  # the first paragraph's voice, as without a reference
