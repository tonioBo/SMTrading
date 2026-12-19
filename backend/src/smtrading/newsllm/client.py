"""The connector of the local model (`local_llm`): llama-swap on the Windows PC, reached from the containers at
`http://host.docker.internal:8091` (Docker Desktop; verified on 08/12). llama-swap starts llama-server on the first
question and stops it after 10 minutes without questions, so the GPU is busy only while the model works.

A data source like the agents' ones (a `connectors` row: on/off, health, last error, rate limit, the «Connettori»
page and its test) but not an agent tool: only the worker job `newsllm.job` asks it. Its requests never go through
`DataSource._get` (no copy for Sestante's «raccolta»: what the PC answers stays here).

- `chat`: one `/v1/chat/completions`, in its turn on the card (`regista.turno`: the job of the config's `lavoro`,
  the request's model; `GpuOccupata` when the turn is given up) (the request's `model` picks the model in llama-swap), at most `timeout_s`
  (config, default 60: the first question also loads the model, ~5 s) and CONNECT_TIMEOUT_S to connect, so a PC
  switched off ends the round at once. Any failure is `LlmUnavailable` (plain Italian, no address).
- `running`: llama-swap's `/running` (is the model loaded now, or asleep), never raises, never loads the model.
- `occupato`: is the model working now (the panel «Adesso»): `/running`, then llama-server's slots through
  `/upstream/<model>/slots` only when the model is «ready» (that path would load a model that is not), BUSY_TIMEOUT_S
  each, never raises.
- `health_check` (the «Connettori» test): `/health`, answered by llama-swap without loading the model.

The bus (SMMesh, D2 of 16/12, guide smbus/docs/smtrading.md): when the connector `smmesh` is on and has its key,
`session_config` puts it in the config (`smmesh`) and every request goes ONLY to the PC's node, with the project's
key and the job's class (`smmesh.priorita`), and without a regista turn (the node queues the requests of every
program). NEVER back to llama-swap or the regista by itself (owner's decision of 16/12 23:05: a fallback would go
around the common queue and the pauses): the node not taking the connection (ConnectError / ConnectTimeout) and 503
`no_node_available` (the PC paused or out of hours) and 503 `model_downloading` (rules v2: the bus downloading a model
no node has; asked again not before its Retry-After) are a pause, as the regista's bench: a job that waits for the
bench (`aspetta_banco`: chat, podcast) asks the node again every `smmesh.RIPROVA_S` up to its give-up time (its
deadline), any other gives up at once; both end in GpuOccupata (the round stays due, the work stays queued, the
local model's health is left alone) and the `smmesh` connector's health «attenzione» («nodo SMMesh non raggiungibile:
richieste in attesa» / «nessun nodo disponibile per <modello>» / «SMMesh sta scaricando <modello>»), back to ok at
the node's first answer. The connector on with settings that cannot be used (`smmesh.ConfigIllegibile`, M1): every
request fails at once, nothing sent (never llama-swap), the bus's health «error». Any other answer of the node
stands (sec. 5): 400/413/422 LlmRejected; 401/403 LlmUnavailable and the `smmesh` connector's health in error (wrong
key: «Connettori», «Salute del sistema»); 404 (`model_not_found`) a model not served; 429 waits Retry-After within
the job's wait; 503 `queue_timeout` GpuOccupata (as a regista's Rinuncia).
`serves_model`/`running`/`occupato`/`health_check` read only the node (`/v1/models`, `/smmesh/v1/nodes`; the node
not reachable: unknown / not reachable, never llama-swap). `vram_mib` with the bus reads the card's memory of the
PC's node (`cards[].vram_used_mb` less `vram_other_mb`, while the model is loaded; «n.d.» when the node does not
say; llama-swap's `/logs` is never read).

Config (all optional, the portal's «Connettori» page): `base_url`, `model`, `timeout_s`. The model of each job
(classification, podcast) is chosen on «Elaborazioni GPU» among MODELS (`settings.job_model`), the names of
tools/windows/llm/config.yaml.

Hybrid thinking models (HYBRID_THINKING, e.g. Qwen3 14B): every request carries
`chat_template_kwargs.enable_thinking = false` and `reasoning_effort = none` (llama-swap also starts them with
`--reasoning off`); always-reasoning
models (ALWAYS_REASONING: gpt-oss, LFM2.5) get their settings and room for the reasoning; any reasoning left in the
answer is stripped, whatever the model (`strip_thinking`). `chat_timed` also returns llama-server's `timings`
(tokens per second) for the evaluation (`newsllm.valuta`)."""

import asyncio
import re
import time
from typing import Any

import httpx

from smtrading import smmesh
from smtrading.datasources.base import DataSource, SourceError, register
from smtrading.newsllm import regista
from smtrading.worker.jobstate import job_tick

BASE_URL = "http://host.docker.internal:8091"
MODEL = "qwen3-4b-instruct-2507"
# The models a news job may use (llama-swap serves them: tools/windows/llm/config.yaml, same names), in the order they
# are worth evaluating on the 16 GB card (fully on the GPU first, then those partly in the PC's RAM). Checked on their
# Hugging Face cards and chat templates on 10/12.
MODELS: dict[str, str] = {
    "qwen3-4b-instruct-2507": "Qwen3 4B Instruct 2507 (2,5 GB)",
    "qwen3.5-9b": "Qwen3.5 9B (5,7 GB)",
    "gemma-4-12b-it": "Gemma 4 12B (7,1 GB)",
    "qwen3-14b": "Qwen3 14B (9 GB)",
    "gpt-oss-20b": "gpt-oss 20B (13,8 GB; ragiona sempre, sforzo basso)",
    "gemma-4-26b-a4b-it": "Gemma 4 26B-A4B (13,6 GB)",
    "lfm2.5-24b-a2b": "LFM2.5 24B-A2B (14,9 GB; ragiona sempre, limitato)",
    "qwen3.6-35b-a3b": "Qwen3.6 35B-A3B (17,7 GB; in parte nella memoria del PC)",
    "qwen3.8-27b": "Qwen3.8 27B (14,4 GB)",
    "qwen3.5-27b": "Qwen3.5 27B (15 GB; qualche strato sul processore)",
    "qwen4-35b-a3b-iq3": "Qwen4 35B-A3B IQ3 (28,7 GB; gran parte nella memoria del PC)",
    "qwen4-35b-a3b-q4": "Qwen4 35B-A3B Q4 (35,2 GB; gran parte nella memoria del PC)",
}
# Served by llama-swap but never for the news: code assistants and embedding models (news grouping, later).
OTHER_MODELS: dict[str, str] = {
    "qwen3-coder-30b-a3b-instruct": "codice",
    "qwen3-coder-next": "codice",
    "qwen3-embedding-4b": "embedding",
    "embeddinggemma-2": "embedding",
    "qwen3-vl-8b-instruct": "visione",
    "whisper-large-v3-turbo": "trascrizione",
    "whisper-large-v3": "trascrizione",
}
# The vision models a job may use (`settings.VISION_JOBS`), the only ones offered to it: tried on 19/12 on real pages of
# companies' documents (`documenti.visione`).
VISIONE: dict[str, str] = {
    "qwen3-vl-8b-instruct": "Qwen3-VL 8B Instruct (9,9 GB; legge le immagini)",
}
# Hybrid models whose template turns thinking off with `enable_thinking: false` (llama-swap also starts them with
# `--reasoning off`). Gemma 4 and Qwen3.5 already default to off, Qwen3/3.6/3.8/4 default to on.
# Not every SMMesh node runs llama-server: Luca's ignores that switch and reads `reasoning_effort: none` (19/12, gemma
# spent all its tokens reasoning and answered nothing). The request carries both.
HYBRID_THINKING = frozenset({"qwen3-14b", "qwen3.5-9b", "gemma-4-12b-it", "gemma-4-26b-a4b-it", "qwen3.6-35b-a3b",
                             "qwen3.8-27b", "qwen3.5-27b", "qwen4-35b-a3b-iq3", "qwen4-35b-a3b-q4"})
# Models that always reason before answering (no switch in their template): what the request adds, and room for the
# reasoning in max_tokens (llama-server returns it apart, `reasoning_content`; the answer is `content`).
#   gpt-oss: harmony format, `reasoning_effort` low; LFM2.5: the template always opens <think> (llama-swap caps it
#   with `--reasoning-budget 0`).
ALWAYS_REASONING: dict[str, dict[str, Any]] = {
    "gpt-oss-20b": {"chat_template_kwargs": {"reasoning_effort": "low"}},
    "lfm2.5-24b-a2b": {},
}
REASONING_MIN_TOKENS = 1024
_THINK = re.compile(r"<think>.*?</think>|<\|channel>.*?<channel\|>", re.DOTALL | re.IGNORECASE)
_HARMONY_FINAL = "<|channel|>final<|message|>"
TIMEOUT_S = 60.0
CONNECT_TIMEOUT_S = 3.0
STATUS_TIMEOUT_S = 3.0
BUSY_TIMEOUT_S = 2.0


class LlmUnavailable(SourceError):
    """The local model did not answer, or answered something that is not a chat completion."""


class GpuOccupata(LlmUnavailable):
    """The request gave up its turn on the card (`regista`: waited past its job's limit, or the bench holds the card;
    the bus: 503 queue_timeout, or the node not reachable / no node for the model, a pause): the job's error path of an
    unavailable model, but the round stays due (the connector's health is left alone).
    `retry_after_s`: the bus's Retry-After of a model on its way (503 model_downloading), 0 when not said."""

    def __init__(self, message: str, *, retry_after_s: float = 0.0) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s


TICK_S = 15.0  # a wait for the bus's Retry-After reports `job_tick` this often (the worker job is not frozen)


async def _sleep(seconds: float) -> None:
    """An async wait (never blocking the worker's loop) that keeps the worker job alive."""
    end = time.monotonic() + seconds
    while (left := end - time.monotonic()) > 0:
        await asyncio.sleep(min(left, TICK_S))
        await job_tick()


REJECTED_STATUSES = frozenset({400, 413, 422})  # about the request (one headline), not about the server


class LlmRejected(Exception):
    """llama-swap refused this one request (HTTP 400/413/422): about the news item when the model is served
    (see `LocalLlm.serves_model`), a configuration mistake otherwise."""

    def __init__(self, status: int):
        super().__init__(f"HTTP {status}")
        self.status = status


def strip_thinking(text: str) -> str:
    """The answer without any reasoning: `<think>…</think>` (Qwen, LFM; an empty one from a hybrid model with thinking
    off), Gemma 4's `<|channel>thought…<channel|>`, and anything before gpt-oss's final channel when it leaks into the
    content."""
    if "<" not in text:
        return text
    if _HARMONY_FINAL in text:
        text = text.rsplit(_HARMONY_FINAL, 1)[1]
        for end in ("<|return|>", "<|end|>"):
            text = text.replace(end, "")
    return _THINK.sub("", text).strip()


def without_thinking(body: dict[str, Any]) -> dict[str, Any]:
    """The request as the model needs it: a hybrid thinking model with thinking off, an always-reasoning one with its
    settings and room for the reasoning; any other model's unchanged."""
    model = body.get("model")
    if model in HYBRID_THINKING:
        return {**body, "reasoning_effort": "none",
                "chat_template_kwargs": {**(body.get("chat_template_kwargs") or {}), "enable_thinking": False}}
    if model in ALWAYS_REASONING:
        extra = ALWAYS_REASONING[model]
        out = {**body, "max_tokens": max(int(body.get("max_tokens") or 0), REASONING_MIN_TOKENS)}
        if "chat_template_kwargs" in extra:
            out["chat_template_kwargs"] = {**(body.get("chat_template_kwargs") or {}), **extra["chat_template_kwargs"]}
        return out
    return body


_BUFFER = re.compile(r"CUDA0 (model|KV|compute) buffer size\s*=\s*([\d.]+) MiB")
_OFFLOADED = re.compile(r"offloaded (\d+)/(\d+) layers to GPU")
_LOAD_START = re.compile(r"llama_model_loader: loaded meta data")


def parse_vram(log: str) -> dict[str, Any] | None:
    """{model, kv, compute, totale (MiB), strati: "X/Y"} of the last model load in a llama-server log; None if none."""
    starts = [m.end() for m in _LOAD_START.finditer(log)]
    last = log[starts[-1]:] if starts else log
    found: dict[str, float] = {}
    for kind, mib in _BUFFER.findall(last):
        found[kind.lower()] = found.get(kind.lower(), 0.0) + float(mib)
    if not found:
        return None
    off = _OFFLOADED.findall(last)
    return {**{k: round(v) for k, v in found.items()}, "totale": round(sum(found.values())),
            "strati": f"{off[-1][0]}/{off[-1][1]}" if off else None}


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

    @property
    def lavoro(self) -> str:
        """The job asking (`regista.LAVORI`; `settings.prepare` puts it in the config): its place in the GPU's queue."""
        return str(self.config.get("lavoro") or "").strip() or regista.ALTRO

    @property
    def scadenza(self) -> float | None:
        """An epoch time after which a request waiting for the card gives up (the podcast's deadline)."""
        v = self.config.get("scadenza")
        return float(v) if isinstance(v, int | float) else None

    @classmethod
    async def session_config(cls, session) -> dict:
        mesh, errore = await smmesh.carica(session)
        if errore is not None:  # on, settings unusable: the bus broken, never llama-swap (M1)
            return {"smmesh": {"errore": errore}}
        return {"smmesh": mesh.as_config()} if mesh is not None else {}

    @property
    def mesh(self) -> "smmesh.Mesh | None":
        """The PC's node of the bus (None: the bus is off, or broken: `_bus_guasto`)."""
        return smmesh.Mesh.of(self.config.get("smmesh"))

    def _bus_guasto(self) -> str | None:
        """The bus is on but its settings cannot be used (`session_config`, M1): the reason, written as the bus's
        health («error»); nothing may then go to llama-swap or the regista. None otherwise."""
        raw = self.config.get("smmesh")
        errore = raw.get("errore") if isinstance(raw, dict) else None
        if not errore:
            return None
        self.other_outcomes[smmesh.CONNECTOR] = (False, str(errore))
        return str(errore)

    def _mesh_failed(self, e: "smmesh.MeshError") -> None:
        if isinstance(e, smmesh.ChiaveRifiutata | smmesh.ModelloTroppoGrande):
            self.other_outcomes[smmesh.CONNECTOR] = (False, str(e))

    def _mesh_off(self, e: "smmesh.InAttesa | None" = None, modello: str | None = None) -> str:
        """The bus cannot serve now (node not reachable, or no node for the model): «attenzione» on the bus, the
        requests wait (never llama-swap). The reason, as written in the bus's health."""
        if isinstance(e, smmesh.NessunNodo):
            why = smmesh.nessun_nodo(modello or self.model)
        elif isinstance(e, smmesh.ModelloInScaricamento):
            why = smmesh.scaricando(modello or self.model)
        else:
            why = smmesh.NODO_NON_RAGGIUNGIBILE
        self.other_outcomes[smmesh.CONNECTOR] = (False, why)
        return why

    def _fail(self, short: str) -> LlmUnavailable:
        self.outcome = (False, short)
        return LlmUnavailable(f"{self.label} non risponde ({short})")

    async def chat(self, body: dict[str, Any]) -> tuple[str, float]:
        """(the answer's text, seconds it took)."""
        text, secs, _ = await self.chat_timed(body)
        return text, secs

    async def chat_timed(self, body: dict[str, Any]) -> tuple[str, float, dict[str, Any]]:
        """(the answer's text, seconds it took, llama-server's `timings` or {})."""
        if (guasto := self._bus_guasto()) is not None:
            raise self._fail(guasto)
        if self.admit is not None:
            await self.admit()
        mesh = self.mesh
        if mesh is not None:
            return await self._chat_bus(body, mesh)
        try:
            async with regista.turno(self.redis, self.lavoro, str(body.get("model") or self.model),
                                     scadenza=self.scadenza):
                return await self._post_chat(body)
        except regista.Rinuncia as e:
            raise GpuOccupata(str(e)) from None

    async def _chat_bus(self, body: dict[str, Any], mesh: "smmesh.Mesh") -> tuple[str, float, dict[str, Any]]:
        """The bus only (never llama-swap): node not reachable or no node for the model = a pause, as the regista's
        bench: a job with `aspetta_banco` asks again every RIPROVA_S up to its give-up time (or deadline), any other
        gives up at once; GpuOccupata either way (the round stays due)."""
        spec = regista.lavoro_di(self.lavoro)
        t0 = time.monotonic()
        limit = regista.rinuncia(self.lavoro)
        while True:
            try:
                return await self._post_chat(body, mesh)
            except smmesh.InAttesa as e:
                why = self._mesh_off(e, str(body.get("model") or self.model))
                # a model being downloaded: not asked again before the node's Retry-After (the download's estimate)
                chiesta = getattr(e, "retry_after_s", 0.0)
                pause = max(smmesh.RIPROVA_S, chiesta)
            if not spec.aspetta_banco:
                raise GpuOccupata(f"{why}: {spec.etichetta} salta il giro", retry_after_s=chiesta) from None
            left = limit - (time.monotonic() - t0)
            if self.scadenza is not None:
                left = min(left, self.scadenza - time.time())
            if left < pause:
                raise GpuOccupata(f"{why}: {spec.etichetta} ha aspettato {round(time.monotonic() - t0)} s") from None
            await _sleep(pause)

    async def _ask_bus(self, body: dict[str, Any], mesh: "smmesh.Mesh") -> httpx.Response:
        """The node's answer (any status but 429, waited within the job's limit); NodoSpento when it does not take
        the connection; LlmUnavailable on any other failure (never a fallback)."""
        t0 = time.monotonic()
        limit = regista.rinuncia(self.lavoro)
        while True:
            _prio, wait = smmesh.priorita(self.lavoro, scadenza=self.scadenza)
            if self.scadenza is not None and wait <= 0:
                raise GpuOccupata("SMMesh: scadenza passata, richiesta non inviata")
            try:  # the first node that answers (rules v4: another node only when it does not answer)
                r = await smmesh.con_battito(smmesh.invia(
                    self.http, mesh, "POST", "/v1/chat/completions", json=without_thinking(body),
                    headers=mesh.headers(self.lavoro, scadenza=self.scadenza),
                    # the node may keep the request in its queue up to Max-Wait (the job beats meanwhile); the long
                    # jobs read at least 15 minutes (smmesh.lettura_s)
                    timeout=smmesh.lettura_s(self.lavoro, self.timeout_s, wait)))
            except smmesh.NodoSpento:
                raise
            except smmesh.MeshError as e:  # never the URL nor the key
                raise self._fail(str(e)) from None
            if r.status_code != 429:
                return r
            pause = smmesh.retry_after(r)
            if time.monotonic() - t0 + pause > min(limit, wait):
                raise GpuOccupata("SMMesh: limite di richieste del progetto, riprova più tardi")
            await _sleep(pause)

    async def _post_chat(self, body: dict[str, Any],
                         mesh: "smmesh.Mesh | None" = None) -> tuple[str, float, dict[str, Any]]:
        t0 = time.monotonic()
        if mesh is not None:
            r = await self._ask_bus(body, mesh)
            if r.status_code == 422 and smmesh.error_code(r) == "model_too_large":  # rules v3: never asked again
                msg = str(smmesh.rejected(r, modello=str(body.get("model") or self.model)))
                self.other_outcomes[smmesh.CONNECTOR] = (False, msg)
                raise self._fail(msg)
            if r.status_code in REJECTED_STATUSES:
                raise LlmRejected(r.status_code)
            if r.status_code >= 400:
                err = smmesh.rejected(r, modello=str(body.get("model") or self.model))
                self._mesh_failed(err)
                if err.code == "queue_timeout":  # as the regista's Rinuncia: the round ends, the news stay queued
                    raise GpuOccupata("SMMesh: attesa in coda scaduta")
                # the PC paused or out of hours, or the bus downloading the model: a pause (`_chat_bus`)
                if isinstance(err, smmesh.InAttesa):
                    raise err
                if r.status_code == 404:
                    raise self._fail(f"modello non disponibile su SMMesh (HTTP 404{f' {err.code}' if err.code else ''})")
                raise self._fail(str(err))
            self.other_outcomes[smmesh.CONNECTOR] = (True, None)
        else:
            try:
                r = await self.http.post(f"{self.base_url}/v1/chat/completions", json=without_thinking(body),
                                         timeout=httpx.Timeout(self.timeout_s, connect=CONNECT_TIMEOUT_S))
            except httpx.HTTPError as e:  # never the URL
                raise self._fail(type(e).__name__) from None
            if r.status_code in REJECTED_STATUSES:
                raise LlmRejected(r.status_code)
            if r.status_code >= 400:
                raise self._fail(f"HTTP {r.status_code}")
        try:
            payload = r.json()
            text = payload["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError):
            raise self._fail("risposta non leggibile") from None
        if not isinstance(text, str):
            raise self._fail("risposta non leggibile")
        text = strip_thinking(text)
        if self.outcome is None or self.outcome[0]:
            self.outcome = (True, None)
        timings = payload.get("timings") if isinstance(payload, dict) else None
        return text, time.monotonic() - t0, timings if isinstance(timings, dict) else {}

    async def vram_mib(self) -> dict[str, Any] | None:
        """What the last model load put on the GPU, read from llama-swap's log (`/logs`: llama-server's «CUDA0 model /
        KV / compute buffer size = N MiB» and «offloaded X/Y layers»); None when the log cannot be read. Best effort,
        never raises. With the bus: the PC's node in `/smmesh/v1/nodes` (`smmesh.vram`: the card's memory less the
        programs that are not engines, while this model is loaded there; never llama-swap's `/logs`); None when the
        node is not reachable or does not say (the bench's tables show «n.d.»)."""
        if self._bus_guasto() is not None:
            return None
        mesh = self.mesh
        if mesh is not None:
            try:
                return smmesh.vram(await self._node(mesh), self.model)
            except smmesh.MeshError:
                return None
        try:
            r = await self.http.get(f"{self.base_url}/logs", timeout=STATUS_TIMEOUT_S,
                                    headers={"Accept": "text/plain"})
            text = r.text if r.status_code < 400 else ""
        except httpx.HTTPError:
            return None
        return parse_vram(text)

    async def _node(self, mesh: "smmesh.Mesh", *, servente: bool = False) -> dict[str, Any]:
        """The PC's node in the bus; MeshError when it cannot be read (NodoSpento: no node answers, the bus
        «attenzione»), or when the project does not see it, or the PC is paused (NessunNodo, the bus «attenzione»).
        `servente` (the news job's probe, rules v4: where the work runs is the bus's business): the PC's node off or
        paused, another node on and not paused that has this model stands in for it."""
        try:
            nodes = await smmesh.nodi(self.http, mesh)
        except smmesh.InAttesa as e:
            self._mesh_off(e)
            raise
        except smmesh.MeshError as e:
            self._mesh_failed(e)
            raise
        node = next((n for n in nodes if n.get("name") == mesh.node), None)
        if servente and (node is None or node.get("paused") or node.get("online") is False):
            node = next((n for n in nodes if n.get("online") is not False and not n.get("paused")
                         and self.model in (n.get("models") or [])), node)
        if node is None:
            raise smmesh.MeshError(f"SMMesh: il nodo {mesh.node} non è tra i nodi del progetto")
        if node.get("paused") or node.get("online") is False:
            err = smmesh.NessunNodo("SMMesh: PC in pausa o fuori orario")
            self._mesh_off(err)
            raise err
        self.other_outcomes[smmesh.CONNECTOR] = (True, None)
        return node

    async def serves_model(self) -> bool | None:
        """Whether llama-swap (the bus: the node, for the project) lists this model (`/v1/models`); None when that
        cannot be read (with the bus, the node not reachable too: never llama-swap). Never raises."""
        if self._bus_guasto() is not None:
            return None
        mesh = self.mesh
        if mesh is not None:
            try:
                r = await smmesh.invia(self.http, mesh, "GET", "/v1/models", headers=mesh.headers(),
                                       timeout=STATUS_TIMEOUT_S)
                ids = ({m.get("id") for m in r.json().get("data", []) if isinstance(m, dict)}
                       if r.status_code < 400 else None)
                if r.status_code >= 400:
                    self._mesh_failed(smmesh.rejected(r))
                return None if ids is None else self.model in ids
            except smmesh.NodoSpento:
                self._mesh_off()  # no node answers: unknown (the requests wait)
                return None
            except (smmesh.MeshError, ValueError, AttributeError):
                return None
        try:
            r = await self.http.get(f"{self.base_url}/v1/models", timeout=STATUS_TIMEOUT_S)
            ids = {m.get("id") for m in r.json().get("data", []) if isinstance(m, dict)} if r.status_code < 400 else None
        except (httpx.HTTPError, ValueError, AttributeError):
            return None
        return None if ids is None else self.model in ids

    async def running(self) -> dict[str, Any]:
        """{raggiungibile, caricato (None: unknown), errore?}; never raises. `caricato`: a model is loaded, this one
        or another job's (llama-swap holds one at a time). The bus: the PC's node, `cards[].loaded`."""
        if (guasto := self._bus_guasto()) is not None:
            return {"raggiungibile": False, "caricato": None, "errore": guasto}
        mesh = self.mesh
        if mesh is not None:  # only the bus: not reachable, the round waits (never llama-swap)
            try:
                node = await self._node(mesh, servente=True)
                return {"raggiungibile": True, "caricato": smmesh.carico(node)["caricato"] is not None
                        if node.get("cards") else None}
            except smmesh.NodoSpento:
                return {"raggiungibile": False, "caricato": None, "errore": smmesh.NODO_NON_RAGGIUNGIBILE}
            except smmesh.MeshError as e:
                return {"raggiungibile": False, "caricato": None, "errore": str(e)}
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
        names = {str(i.get("model") or i.get("name") or "") for i in items if isinstance(i, dict)} - {""}
        return {"raggiungibile": True, "caricato": bool(names)}

    async def occupato(self) -> dict[str, Any]:
        """{occupato, richieste_in_corso}: the slots processing a request now (of the model loaded, whichever job's
        it is); both None when that cannot be told. Never raises, never loads a model. The bus: the PC's node, its
        answers running and (`in_coda`) the requests waiting, of every program."""
        unknown: dict[str, Any] = {"occupato": None, "richieste_in_corso": None}
        if self._bus_guasto() is not None:
            return {**unknown, "in_coda": None}
        mesh = self.mesh
        if mesh is not None:  # only the node (not reachable: unknown, never llama-swap)
            try:
                load = smmesh.carico(await self._node(mesh))
            except smmesh.MeshError:
                return {**unknown, "in_coda": None}
            n = load["in_corso"]
            return {"occupato": None if n is None else n > 0, "richieste_in_corso": n, "in_coda": load["in_coda"]}
        try:
            r = await self.http.get(f"{self.base_url}/running", timeout=BUSY_TIMEOUT_S)
            body = r.json() if r.status_code < 400 else None
        except (httpx.HTTPError, ValueError):
            return unknown
        items = body.get("running") if isinstance(body, dict) else None
        if not isinstance(items, list):
            return unknown
        ready = next((str(i.get("model") or i.get("name") or "") for i in items
                      if isinstance(i, dict) and i.get("state") == "ready" and (i.get("model") or i.get("name"))), None)
        if ready is None:  # asleep or still loading: no request is being answered, and the slots would load it
            return {"occupato": False, "richieste_in_corso": 0}
        try:
            r = await self.http.get(f"{self.base_url}/upstream/{ready}/slots", timeout=BUSY_TIMEOUT_S)
            slots = r.json() if r.status_code < 400 else None
        except (httpx.HTTPError, ValueError):
            return unknown
        if not isinstance(slots, list):
            return unknown
        n = sum(1 for sl in slots if isinstance(sl, dict) and sl.get("is_processing"))
        return {"occupato": n > 0, "richieste_in_corso": n}

    async def health_check(self) -> None:
        if (guasto := self._bus_guasto()) is not None:
            raise self._fail(guasto)
        mesh = self.mesh
        if mesh is not None:  # 200 with the key: the node is on and the key is valid (never llama-swap's /health)
            try:
                await self._node(mesh)
            except smmesh.NodoSpento:
                raise self._fail(smmesh.NODO_NON_RAGGIUNGIBILE) from None
            except smmesh.MeshError as e:
                raise self._fail(str(e)) from None
            self.outcome = (True, None)
            return
        try:
            r = await self.http.get(f"{self.base_url}/health",
                                    timeout=httpx.Timeout(10.0, connect=CONNECT_TIMEOUT_S))
        except httpx.HTTPError as e:
            raise self._fail(type(e).__name__) from None
        if r.status_code >= 400:
            raise self._fail(f"HTTP {r.status_code}")
        self.outcome = (True, None)
