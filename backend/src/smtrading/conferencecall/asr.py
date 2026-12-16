"""The speech-to-text client (uso n. 8): an OpenAI-compatible `POST /v1/audio/transcriptions` (multipart: `file`,
`model`, `response_format=json`, `language` optional) on the home PC — e.g. whisper.cpp's `whisper-server` behind
llama-swap, or speaches (faster-whisper). Nothing is installed by SMTrading: see the spec for the proposal.

Config (`app_settings` `conferencecall.asr`, `settings.load_asr`): `base_url` (none: «non configurato», the audio
calls wait in the queue), `model` (default DEFAULT_MODEL), `timeout_s` (default 1800: an hour of audio).

`trascrivi` waits its turn on the card (`newsllm.regista`, job «conference_call», the whisper model: llama-swap
serves it as any other model) and raises AsrUnavailable on any failure (plain Italian, never the address); `stato` never raises and never
sends audio (`/health`, then `/v1/models`).

The bus (SMMesh, `mesh`: the connector `smmesh` on with its key, `smmesh.load`): the transcription goes FIRST to the
PC's node (same multipart, the project's key, `normale` / 900 s, no regista turn), back to `base_url` and the regista
only when the node does not take the connection; any answer of the node stands (503 queue_timeout / no_node_available,
401/403, 429: AsrUnavailable, the job retries later). With the bus on, the client is «configurato» without a
`base_url` too. `stato` reads the node's `/v1/models` (the model listed)."""

from dataclasses import dataclass
from typing import Any

import httpx

from smtrading import smmesh
from smtrading.newsllm import regista

LAVORO = "conference_call"  # its place in the GPU's queue

DEFAULT_MODEL = "whisper-large-v3-turbo"
TIMEOUT_S = 1800.0
CONNECT_TIMEOUT_S = 3.0
STATUS_TIMEOUT_S = 3.0


class AsrUnavailable(Exception):
    """The speech-to-text server is not configured, did not answer, or answered something else."""


def _timeout(v: Any) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return TIMEOUT_S
    return f if 0 < f <= 4 * 3600 else TIMEOUT_S


@dataclass(frozen=True)
class AsrConfig:
    base_url: str | None
    model: str
    timeout_s: float

    @classmethod
    def of(cls, raw: dict[str, Any] | None) -> "AsrConfig":
        raw = raw if isinstance(raw, dict) else {}
        url = str(raw.get("base_url") or "").strip().rstrip("/")
        return cls(url or None, str(raw.get("model") or "").strip() or DEFAULT_MODEL, _timeout(raw.get("timeout_s")))


class AsrClient:
    def __init__(self, config: AsrConfig, http: httpx.AsyncClient, redis: Any = None,
                 mesh: smmesh.Mesh | None = None) -> None:
        self.config = config
        self.http = http
        self.redis = redis
        self.mesh = mesh

    @property
    def configurato(self) -> bool:
        return self.config.base_url is not None or self.mesh is not None

    async def _via_bus(self, mesh: smmesh.Mesh, data: dict[str, str], filename: str, audio: bytes) -> httpx.Response:
        """The node's answer (200 only); NodoSpento when it does not take the connection; AsrUnavailable otherwise."""
        _prio, wait = smmesh.priorita(LAVORO)
        try:
            r = await self.http.post(f"{mesh.url}/v1/audio/transcriptions", data=data,
                                     files={"file": (filename or "audio", audio)},
                                     headers=mesh.headers(LAVORO),
                                     timeout=httpx.Timeout(self.config.timeout_s + wait,
                                                           connect=smmesh.CONNECT_TIMEOUT_S))
        except httpx.HTTPError as e:  # never the URL nor the key
            err = smmesh.failure(e)
            if isinstance(err, smmesh.NodoSpento):
                raise err from None
            raise AsrUnavailable(f"riconoscimento vocale: {err}") from None
        if r.status_code < 400:
            return r
        err = smmesh.rejected(r)
        if err.code == "queue_timeout":
            raise AsrUnavailable("riconoscimento vocale: attesa in coda scaduta su SMMesh")
        if err.code == "no_node_available":
            raise AsrUnavailable("riconoscimento vocale: PC in pausa o fuori orario su SMMesh")
        if r.status_code == 429:
            raise AsrUnavailable("riconoscimento vocale: limite di richieste del progetto su SMMesh, riprova più tardi")
        raise AsrUnavailable(f"riconoscimento vocale: {err}")

    async def trascrivi(self, audio: bytes, filename: str, *, language: str | None = None) -> str:
        """The transcript's text."""
        if not self.configurato:
            raise AsrUnavailable("riconoscimento vocale non configurato")
        data = {"model": self.config.model, "response_format": "json"}
        if language:
            data["language"] = language
        r = None
        if self.mesh is not None:
            try:
                r = await self._via_bus(self.mesh, data, filename, audio)
            except smmesh.NodoSpento as e:
                if self.config.base_url is None:
                    raise AsrUnavailable(f"riconoscimento vocale: {e}") from None
        if r is None:
            r = await self._direct(data, filename, audio)
        return self._text(r)

    async def _direct(self, data: dict[str, str], filename: str, audio: bytes) -> httpx.Response:
        try:
            async with regista.turno(self.redis, LAVORO, self.config.model):
                r = await self.http.post(f"{self.config.base_url}/v1/audio/transcriptions", data=data,
                                         files={"file": (filename or "audio", audio)},
                                         timeout=httpx.Timeout(self.config.timeout_s, connect=CONNECT_TIMEOUT_S))
        except regista.Rinuncia as e:
            raise AsrUnavailable(f"riconoscimento vocale in attesa della scheda: {e}") from None
        except httpx.HTTPError as e:  # never the URL
            raise AsrUnavailable(f"riconoscimento vocale non risponde ({type(e).__name__})") from None
        if r.status_code >= 400:
            raise AsrUnavailable(f"riconoscimento vocale: errore HTTP {r.status_code}")
        return r

    @staticmethod
    def _text(r: httpx.Response) -> str:
        try:
            text = r.json()["text"]
        except (ValueError, KeyError, TypeError):
            raise AsrUnavailable("riconoscimento vocale: risposta non leggibile") from None
        if not isinstance(text, str) or not text.strip():
            raise AsrUnavailable("riconoscimento vocale: trascrizione vuota")
        return text.strip()

    async def stato(self) -> dict[str, Any]:
        """{configurato, disponibile, errore}; never raises."""
        if not self.configurato:
            return {"configurato": False, "disponibile": False, "errore": "non configurato"}
        if self.mesh is not None:
            out = await self._stato_bus(self.mesh)
            if out is not None:
                return out
            if self.config.base_url is None:
                return {"configurato": True, "disponibile": False, "errore": "SMMesh non risponde"}
        errore = None
        for path in ("/health", "/v1/models"):
            try:
                r = await self.http.get(f"{self.config.base_url}{path}", timeout=STATUS_TIMEOUT_S)
            except httpx.HTTPError as e:
                return {"configurato": True, "disponibile": False, "errore": f"non risponde ({type(e).__name__})"}
            if r.status_code < 400:
                return {"configurato": True, "disponibile": True, "errore": None}
            errore = f"HTTP {r.status_code}"
            if r.status_code != 404:
                break
        return {"configurato": True, "disponibile": False, "errore": errore}

    async def _stato_bus(self, mesh: smmesh.Mesh) -> dict[str, Any] | None:
        """The node's `/v1/models` (the model listed for the project); None when the node is off."""
        try:
            r = await self.http.get(f"{mesh.url}/v1/models", headers=mesh.headers(),
                                    timeout=httpx.Timeout(STATUS_TIMEOUT_S, connect=smmesh.CONNECT_TIMEOUT_S))
        except smmesh.CONNECT_ERRORS:
            return None
        except httpx.HTTPError as e:
            return {"configurato": True, "disponibile": False, "errore": f"SMMesh non risponde ({type(e).__name__})"}
        if r.status_code >= 400:
            return {"configurato": True, "disponibile": False, "errore": str(smmesh.rejected(r))}
        try:
            ids = {m.get("id") for m in r.json().get("data", []) if isinstance(m, dict)}
        except (ValueError, AttributeError):
            return {"configurato": True, "disponibile": False, "errore": "SMMesh: risposta non leggibile"}
        if self.config.model not in ids:
            return {"configurato": True, "disponibile": False,
                    "errore": f"SMMesh: {self.config.model} non disponibile per il progetto"}
        return {"configurato": True, "disponibile": True, "errore": None}
