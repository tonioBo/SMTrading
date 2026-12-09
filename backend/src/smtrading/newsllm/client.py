"""The connector of the local model (`local_llm`): llama-swap on the Windows PC, reached from the containers at
`http://host.docker.internal:8091` (Docker Desktop; verified on 08/12). llama-swap starts llama-server on the first
question and stops it after 10 minutes without questions, so the GPU is busy only while the model works.

A data source like the agents' ones (a `connectors` row: on/off, health, last error, rate limit, the «Connettori»
page and its test) but not an agent tool: only the worker job `newsllm.job` asks it. Its requests never go through
`DataSource._get` (no copy for Sestante's «raccolta»: what the PC answers stays here).

- `chat`: one `/v1/chat/completions` (the request's `model` picks the model in llama-swap), at most `timeout_s`
  (config, default 60: the first question also loads the model, ~5 s) and CONNECT_TIMEOUT_S to connect, so a PC
  switched off ends the round at once. Any failure is `LlmUnavailable` (plain Italian, no address).
- `running`: llama-swap's `/running` (is the model loaded now, or asleep), never raises, never loads the model.
- `occupato`: is the model working now (the panel «Adesso»): `/running`, then llama-server's slots through
  `/upstream/<model>/slots` only when the model is «ready» (that path would load a model that is not), BUSY_TIMEOUT_S
  each, never raises.
- `health_check` (the «Connettori» test): `/health`, answered by llama-swap without loading the model.

Config (all optional, the portal's «Connettori» page): `base_url`, `model`, `timeout_s`."""

import time
from typing import Any

import httpx

from smtrading.datasources.base import DataSource, SourceError, register

BASE_URL = "http://host.docker.internal:8091"
MODEL = "qwen3-4b-instruct-2507"
TIMEOUT_S = 60.0
CONNECT_TIMEOUT_S = 3.0
STATUS_TIMEOUT_S = 3.0
BUSY_TIMEOUT_S = 2.0


class LlmUnavailable(SourceError):
    """The local model did not answer, or answered something that is not a chat completion."""


REJECTED_STATUSES = frozenset({400, 413, 422})  # about the request (one headline), not about the server


class LlmRejected(Exception):
    """llama-swap refused this one request (HTTP 400/413/422): about the news item when the model is served
    (see `LocalLlm.serves_model`), a configuration mistake otherwise."""

    def __init__(self, status: int):
        super().__init__(f"HTTP {status}")
        self.status = status


def _float(v: Any, default: float) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    return f if 0 < f <= 600 else default


@register
class LocalLlm(DataSource):
    name = "local_llm"
    label = "Modello locale"
    description = ("Modello linguistico sul PC di casa (scheda grafica, llama-swap): legge e classifica le "
                   "notizie per la sentinella dei conti reali e per il Laboratorio; si accende dalla pagina "
                   "«Elaborazioni GPU»")
    capabilities = frozenset({"lettura notizie"})
    optional_config_fields = ("base_url", "model", "timeout_s")
    default_rate_limit_per_min = 60

    @property
    def base_url(self) -> str:
        url = str(self.config.get("base_url") or "").strip()
        return (url or BASE_URL).rstrip("/")

    @property
    def model(self) -> str:
        return str(self.config.get("model") or "").strip() or MODEL

    @property
    def timeout_s(self) -> float:
        return _float(self.config.get("timeout_s"), TIMEOUT_S)

    def _fail(self, short: str) -> LlmUnavailable:
        self.outcome = (False, short)
        return LlmUnavailable(f"{self.label} non risponde ({short})")

    async def chat(self, body: dict[str, Any]) -> tuple[str, float]:
        """(the answer's text, seconds it took)."""
        if self.admit is not None:
            await self.admit()
        t0 = time.monotonic()
        try:
            r = await self.http.post(f"{self.base_url}/v1/chat/completions", json=body,
                                     timeout=httpx.Timeout(self.timeout_s, connect=CONNECT_TIMEOUT_S))
        except httpx.HTTPError as e:  # never the URL
            raise self._fail(type(e).__name__) from None
        if r.status_code in REJECTED_STATUSES:
            raise LlmRejected(r.status_code)
        if r.status_code >= 400:
            raise self._fail(f"HTTP {r.status_code}")
        try:
            text = r.json()["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError):
            raise self._fail("risposta non leggibile") from None
        if not isinstance(text, str):
            raise self._fail("risposta non leggibile")
        if self.outcome is None or self.outcome[0]:
            self.outcome = (True, None)
        return text, time.monotonic() - t0

    async def serves_model(self) -> bool | None:
        """Whether llama-swap lists this model (`/v1/models`); None when that cannot be read. Never raises."""
        try:
            r = await self.http.get(f"{self.base_url}/v1/models", timeout=STATUS_TIMEOUT_S)
            ids = {m.get("id") for m in r.json().get("data", []) if isinstance(m, dict)} if r.status_code < 400 else None
        except (httpx.HTTPError, ValueError, AttributeError):
            return None
        return None if ids is None else self.model in ids

    async def running(self) -> dict[str, Any]:
        """{raggiungibile, caricato (None: unknown), errore?}; never raises."""
        try:
            r = await self.http.get(f"{self.base_url}/running", timeout=STATUS_TIMEOUT_S)
        except httpx.HTTPError as e:
            return {"raggiungibile": False, "caricato": None, "errore": f"non risponde ({type(e).__name__})"}
        if r.status_code >= 400:
            return {"raggiungibile": False, "caricato": None, "errore": f"HTTP {r.status_code}"}
        try:
            body = r.json()
        except ValueError:
            return {"raggiungibile": True, "caricato": None}
        items = body.get("running") if isinstance(body, dict) else None
        if not isinstance(items, list):
            return {"raggiungibile": True, "caricato": None}
        names = {str(i.get("model") or i.get("name") or "") for i in items if isinstance(i, dict)}
        return {"raggiungibile": True, "caricato": self.model in names}

    async def occupato(self) -> dict[str, Any]:
        """{occupato, richieste_in_corso}: the slots processing a request now; both None when that cannot be told.
        Never raises, never loads the model."""
        unknown: dict[str, Any] = {"occupato": None, "richieste_in_corso": None}
        try:
            r = await self.http.get(f"{self.base_url}/running", timeout=BUSY_TIMEOUT_S)
            body = r.json() if r.status_code < 400 else None
        except (httpx.HTTPError, ValueError):
            return unknown
        items = body.get("running") if isinstance(body, dict) else None
        if not isinstance(items, list):
            return unknown
        ready = any(isinstance(i, dict) and str(i.get("model") or i.get("name") or "") == self.model
                    and i.get("state") == "ready" for i in items)
        if not ready:  # asleep or still loading: no request is being answered, and the slots would load it
            return {"occupato": False, "richieste_in_corso": 0}
        try:
            r = await self.http.get(f"{self.base_url}/upstream/{self.model}/slots", timeout=BUSY_TIMEOUT_S)
            slots = r.json() if r.status_code < 400 else None
        except (httpx.HTTPError, ValueError):
            return unknown
        if not isinstance(slots, list):
            return unknown
        n = sum(1 for sl in slots if isinstance(sl, dict) and sl.get("is_processing"))
        return {"occupato": n > 0, "richieste_in_corso": n}

    async def health_check(self) -> None:
        try:
            r = await self.http.get(f"{self.base_url}/health",
                                    timeout=httpx.Timeout(10.0, connect=CONNECT_TIMEOUT_S))
        except httpx.HTTPError as e:
            raise self._fail(type(e).__name__) from None
        if r.status_code >= 400:
            raise self._fail(f"HTTP {r.status_code}")
        self.outcome = (True, None)
