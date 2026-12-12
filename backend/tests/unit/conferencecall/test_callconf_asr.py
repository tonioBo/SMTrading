"""The speech-to-text client (uso n. 8): an OpenAI-compatible `/v1/audio/transcriptions` on the home PC, «non
disponibile» without an address, quiet and URL-free when it does not answer."""

import httpx
import pytest

from smtrading.conferencecall.asr import DEFAULT_MODEL, AsrClient, AsrConfig, AsrUnavailable


def make(handler, **cfg) -> AsrClient:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return AsrClient(AsrConfig.of(cfg), http)


def test_config_defaults_and_cleanup():
    c = AsrConfig.of({})
    assert c.base_url is None and c.model == DEFAULT_MODEL and c.timeout_s == 1800.0
    c = AsrConfig.of({"base_url": " http://pc:8091/ ", "model": "w", "timeout_s": "60"})
    assert (c.base_url, c.model, c.timeout_s) == ("http://pc:8091", "w", 60.0)
    assert AsrConfig.of({"base_url": "", "timeout_s": "x"}).base_url is None
    assert AsrConfig.of({"timeout_s": "x"}).timeout_s == 1800.0


async def test_not_configured_is_unavailable_without_a_call():
    calls = []
    asr = make(lambda r: calls.append(r) or httpx.Response(200))
    assert not asr.configurato
    with pytest.raises(AsrUnavailable, match="non configurato"):
        await asr.trascrivi(b"x", "a.mp3")
    assert await asr.stato() == {"configurato": False, "disponibile": False, "errore": "non configurato"}
    assert calls == []


async def test_transcribe_posts_multipart_and_reads_text():
    seen = {}

    def handler(r: httpx.Request) -> httpx.Response:
        seen["path"] = r.url.path
        seen["body"] = r.content
        seen["ctype"] = r.headers["content-type"]
        return httpx.Response(200, json={"text": "  Good morning and welcome.  "})

    asr = make(handler, base_url="http://pc:8091", model="whisper-x")
    assert await asr.trascrivi(b"ID3audio", "call.mp3", language="en") == "Good morning and welcome."
    assert seen["path"] == "/v1/audio/transcriptions" and seen["ctype"].startswith("multipart/form-data")
    assert b'name="model"' in seen["body"] and b"whisper-x" in seen["body"]
    assert b'name="file"; filename="call.mp3"' in seen["body"] and b"ID3audio" in seen["body"]
    assert b'name="language"' in seen["body"]


@pytest.mark.parametrize("response", [httpx.Response(500), httpx.Response(200, json={"x": 1}),
                                      httpx.Response(200, text="not json"), httpx.Response(200, json={"text": "  "})])
async def test_bad_answers_are_unavailable(response):
    asr = make(lambda r: response, base_url="http://pc:8091")
    with pytest.raises(AsrUnavailable):
        await asr.trascrivi(b"x", "a.mp3")


async def test_connect_error_never_carries_the_address():
    def handler(r):
        raise httpx.ConnectError("refused")

    asr = make(handler, base_url="http://192.168.1.5:8091")
    with pytest.raises(AsrUnavailable) as e:
        await asr.trascrivi(b"x", "a.mp3")
    assert "192.168" not in str(e.value) and "ConnectError" in str(e.value)
    st = await asr.stato()
    assert st["configurato"] is True and st["disponibile"] is False and "192.168" not in st["errore"]


async def test_status_health_then_models():
    asr = make(lambda r: httpx.Response(200, json={"status": "ok"}), base_url="http://pc:8091")
    assert await asr.stato() == {"configurato": True, "disponibile": True, "errore": None}

    def only_models(r):
        return httpx.Response(404) if r.url.path == "/health" else httpx.Response(200, json={"data": []})

    assert (await make(only_models, base_url="http://pc:8091").stato())["disponibile"] is True
    st = await make(lambda r: httpx.Response(503), base_url="http://pc:8091").stato()
    assert st["disponibile"] is False and st["errore"] == "HTTP 503"


async def test_the_transcription_takes_its_turn_on_the_card(monkeypatch):
    """The whisper model is a model of llama-swap too: the request waits its turn (newsllm.regista) as the
    conference_call job; a turn given up is an AsrUnavailable (the job's retry)."""
    import contextlib

    from smtrading.newsllm import regista

    seen = []

    @contextlib.asynccontextmanager
    async def turno(redis, lavoro, modello, *, scadenza=None):
        seen.append((redis, lavoro, modello))
        if modello == "busy":
            raise regista.Rinuncia("banco di prova in corso")
        yield

    monkeypatch.setattr(regista, "turno", turno)
    http = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"text": "ciao"})))
    redis = object()
    asr = AsrClient(AsrConfig.of({"base_url": "http://pc:8091"}), http, redis)
    assert await asr.trascrivi(b"x", "a.wav") == "ciao"
    assert seen == [(redis, "conference_call", "whisper-large-v3-turbo")]
    busy = AsrClient(AsrConfig.of({"base_url": "http://pc:8091", "model": "busy"}), http, redis)
    with pytest.raises(AsrUnavailable, match="banco di prova"):
        await busy.trascrivi(b"x", "a.wav")
