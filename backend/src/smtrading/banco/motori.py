"""The engines the «banco di prova» calls, directly (never through the connectors' gateway: no health, rate-limit
count or river pulse is recorded) and only to read:

- llama-swap (llm, visione, embedding): `/v1/chat/completions` through `newsllm.client.LocalLlm.chat_timed` (thinking
  off as the jobs ask it, reasoning stripped, llama-server's `timings`), `/v1/embeddings`, `/logs` for the VRAM;
- the `voce` service (tts): `GET /salute` (its engines), `POST /parla` {testo, motore} → WAV;
- whisper.cpp (asr): `POST /v1/audio/transcriptions` (multipart `file`, `model`, `response_format=json`,
  `language=it`) → {text}, the OpenAI shape. llama-swap serves it (tools/windows/llm/config.yaml: one whisper-server per
  model, picked by `model`, started with `--inference-path /v1/audio/transcriptions`), so --asr-url defaults to the
  llama-swap URL; a bare whisper-server with its defaults has only `POST /inference` (same form, same answer): on a
  404 the bench tries that too;
- the forecasting service (previsione, tools/windows/previsione): `POST /prevedi` {modello, serie, orizzonte} →
  {previsione: [...]}, 404 {errore} for a model it does not serve; the baselines `ingenuo` (the last close) and
  `deriva` (the last close plus the mean daily change of the last DERIVA_GIORNI days) run here.

The bus (SMMesh, `Contesto.mesh`: the node's lease held by the bench, `smmesh.banco`): chat, embeddings and the
transcription on the llama-swap URL go ONLY to the PC's node with the project's key and `X-Smmesh-Lease`, never back
to llama-swap (owner's decision of 16/12 23:05): the node not taking the connection is `Irraggiungibile`. The VRAM with
the bus is the PC's node card memory (`LocalLlm.vram_mib`, `smmesh.vram`; «n.d.» when the node does not say).

An engine that is missing or not configured raises `NonDisponibile` (a plain Italian reason), one that does not answer
`Irraggiungibile`: the run goes on with the next model."""

import io
import time
import wave
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

import httpx

from smtrading import smmesh
from smtrading.newsllm.regista import BANCO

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

    async def leggi_notizia(self, src: Any, voce: dict[str, Any]) -> Any:
        """One gold news item read by the model as the job reads it (`newsllm.valuta.Reading`)."""

    async def schede_salvate(self, ids: list[int]) -> dict[int, dict[str, Any]]:
        """The current saved cards of these news: {news_id: {simbolo, tipo, direzione, importanza, grave}}."""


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
    oro: str | None = None  # notizie: the gold set's file (None: casi/notizie_oro.json)
    notizie_salvate: bool = False  # notizie: the old agreement with the saved cards instead of the gold set
    stop_dopo: int | None = None  # early stop «fuori range» after this many cases (None: off; the CLI: 8)
    mesh: smmesh.Mesh | None = None  # the bus with the bench's lease (None: llama-swap as before)

    def llm_bus(self) -> dict[str, Any]:
        """The bus in a `LocalLlm` config ({} without it)."""
        return {"smmesh": self.mesh.as_config()} if self.mesh is not None else {}

    async def via_bus(self, path: str, **kw: Any) -> httpx.Response | None:
        """A bench request to the node with the lease; None when there is no bus (the caller asks llama-swap);
        Irraggiungibile on any failure, the node not taking the connection included (never llama-swap)."""
        if self.mesh is None:
            return None
        _prio, wait = smmesh.priorita(BANCO)
        try:
            return await self.http.post(f"{self.mesh.url}{path}", headers=self.mesh.headers(BANCO),
                                        timeout=httpx.Timeout(self.timeout_s + wait, connect=smmesh.CONNECT_TIMEOUT_S),
                                        **kw)
        except smmesh.CONNECT_ERRORS:
            raise Irraggiungibile(smmesh.NODO_NON_RAGGIUNGIBILE) from None
        except httpx.HTTPError as e:  # never the URL nor the key
            raise Irraggiungibile(f"SMMesh ({type(e).__name__})") from None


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


ASR_PATHS = ("/v1/audio/transcriptions", "/inference")  # llama-swap / OpenAI first, a bare whisper-server second


async def trascrivi(ctx: Contesto, audio: bytes, modello: str | None = None) -> tuple[str, float]:
    """(text, seconds) from whisper.cpp; NonDisponibile without --asr-url or when the server does not serve `modello`
    (llama-swap without the whisper models answers 400/404)."""
    if not ctx.asr_url:
        raise NonDisponibile("nessun server di trascrizione (--asr-url): whisper.cpp non è ancora installato")
    base = ctx.asr_url.rstrip("/")
    form = {"model": modello, "response_format": "json", "language": "it", "temperature": "0"}
    data = {k: v for k, v in form.items() if v is not None}
    t0 = time.monotonic()
    r = None
    if base == ctx.llm_url.rstrip("/"):  # llama-swap's whisper: through the bus when there is one
        r = await ctx.via_bus(ASR_PATHS[0], files={"file": ("audio.wav", audio, "audio/wav")}, data=data)
    for path in ASR_PATHS if r is None else ():
        try:
            r = await ctx.http.post(f"{base}{path}", files={"file": ("audio.wav", audio, "audio/wav")}, data=data,
                                    timeout=httpx.Timeout(ctx.timeout_s, connect=CONNECT_S))
        except httpx.HTTPError as e:
            raise Irraggiungibile(f"trascrizione ({type(e).__name__})") from None
        if r.status_code != 404:
            break
    if r.status_code in (400, 404):
        raise NonDisponibile(f"trascrizione: {base} non serve «{modello or 'whisper'}» (HTTP {r.status_code}: "
                             f"{r.text[:120]})")
    text = _json(r).get("text")
    if r.status_code != 200 or not isinstance(text, str):
        raise Irraggiungibile(f"trascrizione: HTTP {r.status_code}")
    return text, time.monotonic() - t0


async def embedding(ctx: Contesto, modello: str, testi: list[str]) -> tuple[list[list[float]], float]:
    t0 = time.monotonic()
    r = await ctx.via_bus("/v1/embeddings", json={"model": modello, "input": testi})
    try:
        if r is None:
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
    body = _json(r)
    if r.status_code == 404:
        raise NonDisponibile(f"servizio di previsione: {body.get('errore') or f'modello «{modello}» non servito'}")
    out = body.get("previsione")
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
