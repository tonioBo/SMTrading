"""The engines the «banco di prova» calls, directly (never through the connectors' gateway: no health, rate-limit
count or river pulse is recorded) and only to read:

- llama-swap (llm, visione, embedding): `/v1/chat/completions` through `newsllm.client.LocalLlm.chat_timed` (thinking
  off as the jobs ask it, reasoning stripped, llama-server's `timings`), `/v1/embeddings`, `/logs` for the VRAM;
- the `voce` service (tts): `GET /salute` (its engines), `POST /parla` {testo, motore} → WAV;
- a whisper.cpp server (asr): `POST /inference` (multipart `file`, `response_format=json`, `language=it`) → {text};
- a forecasting service (previsione, to be built): `POST /prevedi` {modello, serie, orizzonte} → {previsione: [...]};
  the baselines `ingenuo` (the last close) and `deriva` (the last close plus the mean daily change of the last
  DERIVA_GIORNI days) run here.

An engine that is missing or not configured raises `NonDisponibile` (a plain Italian reason), one that does not answer
`Irraggiungibile`: the run goes on with the next model."""

import io
import time
import wave
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

import httpx

TIMEOUT_S = 600.0  # the first request loads the model: up to 35 GB from the SSD
CONNECT_S = 3.0
DERIVA_GIORNI = 60


class NonDisponibile(Exception):
    """The engine or the model is not installed / not configured: a «non disponibile» row, not a failure."""


class Irraggiungibile(Exception):
    """The engine did not answer."""


class Fonte(Protocol):
    """What the banco reads from our data (the database, read-only: `dati.DbFonte`)."""

    async def notizie(self, fino_a: datetime, n: int) -> list[dict[str, Any]]:
        """The n newest news before fino_a: [{titolo, simboli, lingua?}]."""

    async def barre(self, simbolo: str, fino_a: datetime, giorni: int) -> list[float]:
        """The last `giorni` daily closes of `simbolo` before fino_a, oldest first."""

    async def notizie_classificate(self, http: httpx.AsyncClient, modello: str, n: int,
                                   fino_a: datetime) -> dict[str, Any]:
        """`newsllm.valuta`'s report of `modello` on the frozen sample."""


@dataclass
class Contesto:
    http: httpx.AsyncClient
    llm_url: str
    fonte: Fonte
    fino_a: datetime
    n: int | None = None  # at most n cases per use (notizie: n news, default 200)
    timeout_s: float = TIMEOUT_S
    voce_url: str | None = None
    asr_url: str | None = None
    previsione_url: str | None = None
    simboli: list[str] = field(default_factory=lambda: list(SIMBOLI))
    vram: dict[str, dict[str, Any] | None] = field(default_factory=dict)  # per model, read once after its load
    audio: list[tuple[str, bytes]] | None = None  # the test sentences spoken once (for the transcription)


# Daily bars of these symbols (both edition's markets, liquid): previsione and visione; --simbolo overrides.
SIMBOLI = ("SPY", "QQQ", "AAPL", "MSFT", "NVDA", "ENI.MI", "ISP.MI", "STLA.MI")


def durata_wav(data: bytes) -> float:
    with wave.open(io.BytesIO(data), "rb") as w:
        return w.getnframes() / float(w.getframerate())


async def voce_motori(ctx: Contesto) -> list[str]:
    """The engines of the voice service; NonDisponibile when it is not configured or not ready."""
    if not ctx.voce_url:
        raise NonDisponibile("servizio voce non configurato (--voce-url)")
    try:
        r = await ctx.http.get(f"{ctx.voce_url.rstrip('/')}/salute", timeout=httpx.Timeout(10.0, connect=CONNECT_S))
    except httpx.HTTPError as e:
        raise NonDisponibile(f"servizio voce non raggiungibile ({type(e).__name__})") from None
    body = _json(r)
    if r.status_code != 200 or not body.get("ok"):
        raise NonDisponibile(f"servizio voce non pronto ({body.get('errore') or f'HTTP {r.status_code}'})")
    return [str(m.get("motore")) for m in body.get("motori") or [] if isinstance(m, dict) and m.get("motore")]


async def parla(ctx: Contesto, testo: str, motore: str | None) -> tuple[bytes, float]:
    """(WAV, seconds of synthesis)."""
    t0 = time.monotonic()
    try:
        r = await ctx.http.post(f"{ctx.voce_url.rstrip('/')}/parla", json={"testo": testo, "motore": motore},
                                timeout=httpx.Timeout(ctx.timeout_s, connect=CONNECT_S))
    except httpx.HTTPError as e:
        raise Irraggiungibile(f"servizio voce ({type(e).__name__})") from None
    if r.status_code != 200 or not r.content:
        raise Irraggiungibile(f"servizio voce: HTTP {r.status_code}")
    return r.content, time.monotonic() - t0


async def trascrivi(ctx: Contesto, audio: bytes) -> tuple[str, float]:
    """(text, seconds) from the whisper.cpp server; NonDisponibile without --asr-url."""
    if not ctx.asr_url:
        raise NonDisponibile("nessun server di trascrizione (--asr-url): whisper.cpp non è ancora installato")
    t0 = time.monotonic()
    try:
        r = await ctx.http.post(f"{ctx.asr_url.rstrip('/')}/inference",
                                files={"file": ("audio.wav", audio, "audio/wav")},
                                data={"response_format": "json", "language": "it", "temperature": "0"},
                                timeout=httpx.Timeout(ctx.timeout_s, connect=CONNECT_S))
    except httpx.HTTPError as e:
        raise Irraggiungibile(f"trascrizione ({type(e).__name__})") from None
    text = _json(r).get("text")
    if r.status_code != 200 or not isinstance(text, str):
        raise Irraggiungibile(f"trascrizione: HTTP {r.status_code}")
    return text, time.monotonic() - t0


async def embedding(ctx: Contesto, modello: str, testi: list[str]) -> tuple[list[list[float]], float]:
    t0 = time.monotonic()
    try:
        r = await ctx.http.post(f"{ctx.llm_url.rstrip('/')}/v1/embeddings", json={"model": modello, "input": testi},
                                timeout=httpx.Timeout(ctx.timeout_s, connect=CONNECT_S))
    except httpx.HTTPError as e:
        raise Irraggiungibile(f"modello locale ({type(e).__name__})") from None
    if r.status_code >= 400:
        raise Irraggiungibile(f"modello locale: HTTP {r.status_code}")
    data = _json(r).get("data")
    try:
        vecs = [list(map(float, d["embedding"])) for d in sorted(data, key=lambda d: d.get("index", 0))]
    except (TypeError, KeyError, ValueError):
        raise Irraggiungibile("modello locale: risposta non leggibile") from None
    if len(vecs) != len(testi):
        raise Irraggiungibile("modello locale: numero di vettori sbagliato")
    return vecs, time.monotonic() - t0


async def prevedi(ctx: Contesto, modello: str, serie: list[float], orizzonte: int) -> tuple[list[float], float]:
    t0 = time.monotonic()
    if modello == "ingenuo":
        return [serie[-1]] * orizzonte, time.monotonic() - t0
    if modello == "deriva":
        tail = serie[-DERIVA_GIORNI - 1:]
        step = (tail[-1] - tail[0]) / (len(tail) - 1) if len(tail) > 1 else 0.0
        return [serie[-1] + step * (h + 1) for h in range(orizzonte)], time.monotonic() - t0
    if not ctx.previsione_url:
        raise NonDisponibile("nessun servizio di previsione (--previsione-url): Chronos, TimesFM e Moirai non sono "
                             "ancora installati")
    try:
        r = await ctx.http.post(f"{ctx.previsione_url.rstrip('/')}/prevedi",
                                json={"modello": modello, "serie": serie, "orizzonte": orizzonte},
                                timeout=httpx.Timeout(ctx.timeout_s, connect=CONNECT_S))
    except httpx.HTTPError as e:
        raise Irraggiungibile(f"servizio di previsione ({type(e).__name__})") from None
    out = _json(r).get("previsione")
    if r.status_code != 200 or not isinstance(out, list) or len(out) != orizzonte:
        raise Irraggiungibile(f"servizio di previsione: HTTP {r.status_code}")
    try:
        return [float(x) for x in out], time.monotonic() - t0
    except (TypeError, ValueError):
        raise Irraggiungibile("servizio di previsione: risposta non leggibile") from None


def _json(r: httpx.Response) -> dict[str, Any]:
    try:
        body = r.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}
