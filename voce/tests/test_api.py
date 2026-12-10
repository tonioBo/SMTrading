import json

from fastapi.testclient import TestClient

from app.server import crea_app, stato

from .conftest import FintaTTS, richiede_ffmpeg


def _client():
    stato.tts = None
    return TestClient(crea_app(tts=FintaTTS()))


def test_salute():
    with _client() as c:
        r = c.get("/salute")
        assert r.status_code == 200 and r.json() == {"ok": True, "voce": "if_sara", "motore": "finto",
                                                     "motori": [{"motore": "finto", "voce": "if_sara"}],
                                                     "provider": "CPUExecutionProvider", "provider_nota": None}


def test_motore_non_installato_422():
    with _client() as c:
        assert c.post("/parla", json={"testo": "Ciao.", "motore": "xtts"}).status_code == 422
        assert c.post("/parla", json={"testo": "Ciao.", "motore": "finto"}).status_code == 200


def test_validazione():
    with _client() as c:
        assert c.post("/episodio", json={"segmenti": []}).status_code == 422
        assert c.post("/episodio", json={"edizione": "fra", "segmenti": [{"tipo": "conti", "testo": "a"}]}).status_code == 422
        assert c.post("/episodio", json={"segmenti": [{"tipo": "boh", "testo": "a"}]}).status_code == 422
        assert c.post("/episodio", json={"segmenti": [{"tipo": "conti", "testo": "  "}]}).status_code == 422
        lungo = [{"tipo": "conti", "testo": "a" * 7000}, {"tipo": "notizie", "testo": "b" * 6000}]
        assert c.post("/episodio", json={"segmenti": lungo}).status_code == 422
        assert c.post("/parla", json={"testo": ""}).status_code == 422


def test_parla_wav():
    with _client() as c:
        r = c.post("/parla", json={"testo": "Ciao a tutti."})
        assert r.status_code == 200 and r.headers["content-type"] == "audio/wav" and r.content[:4] == b"RIFF"


def test_non_pronto_503():
    stato.tts = None
    c = TestClient(crea_app(tts=None))  # no lifespan run -> no model
    assert c.get("/salute").status_code == 503


@richiede_ffmpeg
def test_episodio():
    with _client() as c:
        body = {"edizione": "usa", "seed": 5, "segmenti": [
            {"tipo": "apertura", "testo": "x" * 300}, {"tipo": "conti", "testo": ""},
            {"tipo": "segnali", "testo": "y" * 200}, {"tipo": "chiusura", "testo": "z" * 100}]}
        r = c.post("/episodio", json=body)
        assert r.status_code == 200, r.text
        assert r.headers["content-type"] == "audio/mpeg"
        assert float(r.headers["X-Durata-Secondi"]) > 6
        assert json.loads(r.headers["X-Segmenti-Secondi"]) == {"apertura": 3.0, "segnali": 2.0, "chiusura": 1.0}
