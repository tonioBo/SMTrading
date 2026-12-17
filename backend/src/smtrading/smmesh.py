"""SMMesh, the bus of the GPU (D2, owner's approval of 16/12; guide `smbus/docs/smtrading.md`): the node of the home
PC (`http://host.docker.internal:8471`) queues the requests of every program that uses the card, SMTrading's
included, with priority classes like the regista's. Behind the connector «SMMesh (bus della scheda)» (`smmesh`,
born OFF): off, or without the project's key, everything goes as before (llama-swap and the regista). On with its
key, SMTrading ALWAYS goes through the node and NEVER falls back by itself to llama-swap or the regista (owner's
decision of 16/12 23:05): a node that does not take the connection, or that has no node for the model (503
`no_node_available`), is a pause («in attesa»): each job waits or gives up as its class does when the regista's bench
holds the card, its work stays queued and is tried again next round; «Salute del sistema» shows the bus «attenzione».

- `Mesh`: where the node is, the project's key (never in a log, an error or an API answer: `repr` hides it), the
  PC's node name, and the bench's lease when one is held. `headers(lavoro)` are a request's headers: Bearer key,
  `X-Smmesh-Priority` / `X-Smmesh-Max-Wait` from the regista's job (`priorita`, the table of the guide's sec. 3).
- Errors: `InAttesa` (the bus cannot serve now: `NodoSpento`, connection refused or connect timeout, the node off or
  not installed; `NessunNodo`, 503 `no_node_available`, the PC paused or out of hours; `ModelloInScaricamento`, 503
  `model_downloading`, the bus downloading a model no node has, asked again after its Retry-After: never a
  fallback, the request waits or gives up by its class), `ChiaveRifiutata` (401/403: a configuration mistake, shown on
  «Connettori»), `MeshError` (anything else; never a fallback, sec. 5).
- `nodo`/`carico`/`vram`: the PC's node in `GET /smmesh/v1/nodes` (model loaded, answers running, requests
  waiting, of every program; the card's memory, node 0.5.0).
- `prenotazione`: the bench's lease of the PC's node (sec. 4: POST, PATCH every `rinnova_s`, DELETE at the end,
  errors included).
- `load(session)`: the `Mesh` of the connector when it is on, None when off; on with settings that cannot be used
  (not decryptable, no key) `ConfigIllegibile`, never None (M1: no way back to llama-swap). `carica`: the same as
  (mesh, reason).

Every call has a timeout (CONNECT_TIMEOUT_S to connect: a node switched off fails at once)."""

import asyncio
import contextlib
import dataclasses
import logging
import time
from collections.abc import AsyncIterator, Awaitable
from typing import Any

import httpx

from smtrading.common.logsetup import register_secret
from smtrading.datasources.base import DataSource, SourceError, register
from smtrading.newsllm import regista
from smtrading.worker.jobstate import job_tick

log = logging.getLogger(__name__)

CONNECTOR = "smmesh"
DEFAULT_URL = "http://host.docker.internal:8471"
DEFAULT_NODE = "DESKTOP-175KBOO"
CONNECT_TIMEOUT_S = 2.0
STATUS_TIMEOUT_S = 3.0
RETRY_AFTER_DEFAULT_S = 30.0
RETRY_AFTER_MIN_S = 1.0  # «Retry-After: 0» never makes a loop of requests without a pause
TICK_S = 15.0  # a request waiting in the node's queue reports `job_tick` this often (as the regista's turn did)
# the bus on, its node not taking connections: the requests wait (never llama-swap); the bus's health («attenzione»)
NODO_NON_RAGGIUNGIBILE = "nodo SMMesh non raggiungibile: richieste in attesa"
RIPROVA_S = 10.0  # a job that waits for the bus (chat, podcast: `aspetta_banco`) asks the node again this often
# the connector on, its settings not usable (M1 of 16/12): an error on the bus, the requests stop, never llama-swap
CONFIG_ILLEGGIBILE = ("SMMesh acceso ma impostazioni illeggibili (reinserisci la chiave del progetto nella pagina "
                      "Connettori): richieste ferme, mai llama-swap")
CONFIG_SENZA_CHIAVE = ("SMMesh acceso senza la chiave del progetto (pagina Connettori): richieste ferme, "
                       "mai llama-swap")


def nessun_nodo(modello: str) -> str:
    """The bus's health when the node answers 503 `no_node_available` (the PC paused or out of hours)."""
    return f"nessun nodo disponibile per {modello}"


def scaricando(modello: str) -> str:
    """The bus's health when the node answers 503 `model_downloading` (rules v2: no node has the model, the bus
    downloads it)."""
    return f"SMMesh sta scaricando {modello}"


LEASE_MINUTES = 60
LEASE_RENEW_S = 300.0  # like the regista's bench heartbeat: the lease is extended every 5 minutes
# the lease starts when the running answers end, within 5 minutes (regista.BANCO_SVUOTA_S); then 503 lease_timeout
LEASE_WAIT_S = regista.BANCO_SVUOTA_S + 30.0

# the regista's priority classes -> the bus's (sec. 3); the wait is the job's `rinuncia_s`
PRIORITA: dict[str, str] = {"notizie_gravi": "critica", "notizie": "alta", "chat": "interattiva",
                            "documenti": "normale", "fondo": "fondo"}

# SMMesh (16/12): a long answer comes with no size or run-time limit; a client read timeout under 6 minutes (better
# 15) cuts it. The long jobs (podcast, documents, calls, summaries: classes documenti and fondo) read at least this
LETTURA_LUNGA_S = 900.0
CLASSI_LUNGHE = frozenset({"documenti", "fondo"})


def lettura_s(lavoro: str, timeout_s: float, wait: float) -> float:
    """The read timeout of a request to the node: the job's answer time plus its Max-Wait in the node's queue, at
    least LETTURA_LUNGA_S for the long jobs."""
    read = timeout_s + wait
    if regista.lavoro_di(lavoro).classe in CLASSI_LUNGHE:
        read = max(read, LETTURA_LUNGA_S)
    return read


CONNECT_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout)


class MeshError(Exception):
    """The node answered something else than expected (or stopped answering mid-request): plain Italian, never the
    key nor the address. `status`/`code`: the node's HTTP status and error code when it answered."""

    def __init__(self, message: str, status: int | None = None, code: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


class InAttesa(MeshError):
    """The bus cannot serve now (node off, or no node for the model): a pause, never a fallback to llama-swap; the
    request waits or gives up as its job's class does while the regista's bench holds the card."""


class NodoSpento(InAttesa):
    """The node did not take the connection (off or not installed)."""


class NessunNodo(InAttesa):
    """503 `no_node_available`: no node may serve the model now (the PC paused, out of hours)."""


class ModelloInScaricamento(InAttesa):
    """503 `model_downloading` (rules v2, 17/12): no node has the model, the bus is downloading it; asked again
    after `retry_after_s` (the node's Retry-After, the download's estimate, at least RETRY_AFTER_MIN_S)."""

    def __init__(self, message: str, status: int | None = None, code: str | None = None, *,
                 retry_after_s: float = RETRY_AFTER_DEFAULT_S) -> None:
        super().__init__(message, status, code)
        self.retry_after_s = retry_after_s


class ChiaveRifiutata(MeshError):
    """401/403: the project's key is wrong, or the model is not allowed to the project."""


class ConfigIllegibile(MeshError):
    """The connector is ON but its settings cannot be used (not decryptable, the project's key missing): a
    configuration mistake shown on the bus, never a fallback to llama-swap (M1, rules v2 «Nessun ripiego»)."""


def priorita(lavoro: str, *, scadenza: float | None = None, now: float | None = None) -> tuple[str, int]:
    """(X-Smmesh-Priority, X-Smmesh-Max-Wait seconds) of a regista job; a deadline (the podcast's) shortens the
    wait (0: already past)."""
    spec = regista.lavoro_di(lavoro)
    wait = regista.rinuncia(lavoro)
    if scadenza is not None:
        wait = min(wait, scadenza - (now if now is not None else _now()))
    return PRIORITA[spec.classe], max(0, int(wait))


def _now() -> float:
    return time.time()


@dataclasses.dataclass(frozen=True)
class Mesh:
    url: str
    key: str = dataclasses.field(repr=False)
    node: str
    lease: str | None = None

    @classmethod
    def of(cls, raw: Any) -> "Mesh | None":
        """From a source's config (`as_config`); None without url or key."""
        if not isinstance(raw, dict) or not raw.get("url") or not raw.get("key"):
            return None
        return cls(str(raw["url"]).rstrip("/"), str(raw["key"]), str(raw.get("node") or DEFAULT_NODE),
                   str(raw["lease"]) if raw.get("lease") else None)

    @classmethod
    def of_connector(cls, config: dict[str, Any] | None) -> "Mesh | None":
        """From the connector's stored config (`project_key`, `base_url`, `node_name`); None without the key."""
        config = config or {}
        key = str(config.get("project_key") or "").strip()
        if not key:
            return None
        url = str(config.get("base_url") or "").strip().rstrip("/") or DEFAULT_URL
        return cls(url, key, str(config.get("node_name") or "").strip() or DEFAULT_NODE)

    def as_config(self) -> dict[str, Any]:
        return {"url": self.url, "key": self.key, "node": self.node, **({"lease": self.lease} if self.lease else {})}

    def with_lease(self, lease: str | None) -> "Mesh":
        return dataclasses.replace(self, lease=lease)

    def headers(self, lavoro: str | None = None, *, scadenza: float | None = None,
                now: float | None = None) -> dict[str, str]:
        h = {"Authorization": f"Bearer {self.key}"}
        if lavoro is not None:
            prio, wait = priorita(lavoro, scadenza=scadenza, now=now)
            h["X-Smmesh-Priority"], h["X-Smmesh-Max-Wait"] = prio, str(wait)
        if self.lease:
            h["X-Smmesh-Lease"] = self.lease
        return h


def error_code(r: httpx.Response) -> str | None:
    """The node's error code (`{"error": {"code": …}}`, or `{"error": "…"}`); None when there is none."""
    try:
        body = r.json()
    except ValueError:
        return None
    err = body.get("error") if isinstance(body, dict) else None
    if isinstance(err, dict):
        code = err.get("code") or err.get("type")
        return str(code) if code else None
    return str(err) if isinstance(err, str) and err else None


def retry_after(r: httpx.Response) -> float:
    try:
        return max(RETRY_AFTER_MIN_S, float(r.headers.get("Retry-After", "")))
    except ValueError:
        return RETRY_AFTER_DEFAULT_S


async def con_battito[T](aw: Awaitable[T]) -> T:
    """`aw` (a request to the node, that may wait in its queue up to Max-Wait) awaited while the worker job reports
    `job_tick` every TICK_S (no-op outside a worker job): the wait the regista's turn ticked is now inside the
    request. Cancelled with the caller."""
    task = asyncio.ensure_future(aw)
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=TICK_S)
            if done:
                return task.result()
            await job_tick()
    finally:
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task


def failure(e: httpx.HTTPError) -> MeshError:
    """An exception of httpx as ours: NodoSpento only when the connection was not taken."""
    if isinstance(e, CONNECT_ERRORS):
        return NodoSpento(f"SMMesh non risponde ({type(e).__name__}): nodo spento o non installato")
    return MeshError(f"SMMesh: richiesta interrotta ({type(e).__name__})")


def rejected(r: httpx.Response, *, modello: str | None = None) -> MeshError:
    """A node's answer >= 400 as an error (the caller handles the statuses it treats otherwise first); `modello`
    names the model being downloaded (503 model_downloading)."""
    code = error_code(r)
    if r.status_code in (401, 403):
        return ChiaveRifiutata(f"SMMesh: chiave del progetto non valida o modello non permesso "
                               f"(HTTP {r.status_code})", r.status_code, code)
    if r.status_code == 503 and code == "no_node_available":
        return NessunNodo("SMMesh: nessun nodo disponibile (PC in pausa o fuori orario)", r.status_code, code)
    if r.status_code == 503 and code == "model_downloading":
        return ModelloInScaricamento(scaricando(modello or "il modello"), r.status_code, code,
                                     retry_after_s=retry_after(r))
    return MeshError(f"SMMesh: HTTP {r.status_code}{f' {code}' if code else ''}", r.status_code, code)


async def _request(http: httpx.AsyncClient, mesh: Mesh, method: str, path: str, *,
                   json: dict[str, Any] | None = None, timeout: float = STATUS_TIMEOUT_S) -> httpx.Response:
    try:
        return await http.request(method, f"{mesh.url}{path}", json=json, headers=mesh.headers(),
                                  timeout=httpx.Timeout(timeout, connect=CONNECT_TIMEOUT_S))
    except httpx.HTTPError as e:  # never the URL
        raise failure(e) from None


async def nodi(http: httpx.AsyncClient, mesh: Mesh) -> list[dict[str, Any]]:
    """The nodes the project may use (`GET /smmesh/v1/nodes`)."""
    r = await _request(http, mesh, "GET", "/smmesh/v1/nodes")
    if r.status_code >= 400:
        raise rejected(r)
    try:
        items = r.json().get("nodes")
    except (ValueError, AttributeError):
        raise MeshError("SMMesh: risposta non leggibile") from None
    return [n for n in items if isinstance(n, dict)] if isinstance(items, list) else []


async def nodo(http: httpx.AsyncClient, mesh: Mesh) -> dict[str, Any] | None:
    """The PC's node (by its name), None when the project does not see it."""
    return next((n for n in await nodi(http, mesh) if n.get("name") == mesh.node), None)


def carico(node: dict[str, Any]) -> dict[str, Any]:
    """{caricato (the model loaded, None asleep), in_corso (answers running), in_coda (waiting, of every program)}
    over the node's cards; None values when the node does not say."""
    cards = [c for c in node.get("cards") or [] if isinstance(c, dict)]
    if not cards:
        return {"caricato": None, "in_corso": None, "in_coda": None}
    loaded = next((str(c["loaded"]) for c in cards if c.get("loaded")), None)
    return {"caricato": loaded, "in_corso": sum(int(c.get("running") or 0) for c in cards),
            "in_coda": sum(int(c.get("waiting") or 0) for c in cards)}


def vram(node: dict[str, Any], modello: str) -> dict[str, Any] | None:
    """The VRAM of `modello` on the PC's node (node 0.5.0, `smbus/docs/smtrading.md`: `cards[].vram_used_mb`,
    `vram_total_mb`, `vram_other_mb`, the memory used by programs that are not engines): {totale (MiB: used less
    other), strati (None: the node does not say), scheda_mib}, as `LocalLlm.vram_mib` gives it from llama-swap's log.
    None when no card has the model loaded or the node does not read the card (no NVIDIA)."""
    for c in node.get("cards") or []:
        if not isinstance(c, dict) or c.get("loaded") != modello:
            continue
        used, total, other = c.get("vram_used_mb"), c.get("vram_total_mb"), c.get("vram_other_mb")
        if not isinstance(used, int | float) or isinstance(used, bool):
            return None
        other = other if isinstance(other, int | float) and not isinstance(other, bool) and other >= 0 else 0
        return {"totale": max(0, round(used - other)), "strati": None,
                "scheda_mib": round(total) if isinstance(total, int | float) and not isinstance(total, bool) else None}
    return None


@contextlib.asynccontextmanager
async def prenotazione(http: httpx.AsyncClient, mesh: Mesh, *, minuti: int = LEASE_MINUTES,
                       rinnova_s: float = LEASE_RENEW_S) -> AsyncIterator[Mesh]:
    """The PC's node held for the bench (sec. 4): yields the Mesh with the lease (its requests carry
    `X-Smmesh-Lease`). NodoSpento when the node is off, MeshError when the lease is refused (e.g. 503
    lease_timeout). Extended every `rinnova_s`, deleted at the end, errors included."""
    node = await nodo(http, mesh)
    if node is None or not node.get("id"):
        raise MeshError(f"SMMesh: il nodo {mesh.node} non è tra i nodi del progetto")
    node_id = str(node["id"])
    r = await _request(http, mesh, "POST", "/smmesh/v1/leases", json={"node": node_id, "minutes": minuti},
                       timeout=LEASE_WAIT_S)
    if r.status_code != 201:
        raise rejected(r)
    try:
        lease = str(r.json()["id"])
    except (ValueError, KeyError, TypeError):
        raise MeshError("SMMesh: prenotazione non leggibile") from None

    async def renew() -> None:
        while True:
            await asyncio.sleep(rinnova_s)
            try:
                p = await _request(http, mesh, "PATCH", "/smmesh/v1/leases",
                                   json={"node": node_id, "id": lease, "minutes": minuti})
                if p.status_code >= 400:
                    log.warning("smmesh: lease not extended (HTTP %s)", p.status_code)
            except MeshError as e:
                log.warning("smmesh: lease not extended (%s)", e)

    task = asyncio.create_task(renew())
    try:
        yield mesh.with_lease(lease)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
        try:
            d = await _request(http, mesh, "DELETE", "/smmesh/v1/leases", json={"node": node_id, "id": lease})
            if d.status_code >= 400:
                log.warning("smmesh: lease not deleted (HTTP %s): it expires by itself", d.status_code)
        except MeshError as e:
            log.warning("smmesh: lease not deleted (%s): it expires by itself", e)


async def load(session: Any) -> Mesh | None:
    """The node to use when the connector is on; None when it is off (llama-swap and the regista as before).
    On, its settings must be usable: not decryptable or without the project's key is ConfigIllegibile, never None
    (M1: that None would send the traffic back to llama-swap). A database error reading the row propagates (the
    caller cannot know whether the bus is on)."""
    from smtrading.connectors import service
    from smtrading.connectors.models import Connector

    conn = await session.get(Connector, CONNECTOR)
    if conn is None or not conn.enabled:
        return None
    try:
        config = await service.get_connector_config(session, CONNECTOR)
    except Exception as e:  # noqa: BLE001 - the key not decryptable (another master key, a damaged row)
        log.warning("smmesh: on, settings unreadable (%s): requests stopped, never llama-swap", type(e).__name__)
        raise ConfigIllegibile(CONFIG_ILLEGGIBILE) from None
    mesh = Mesh.of_connector(config if isinstance(config, dict) else None)
    if mesh is None:
        raise ConfigIllegibile(CONFIG_SENZA_CHIAVE)
    register_secret(mesh.key)  # masked in every log text of the process, whatever logs it
    return mesh


async def carica(session: Any) -> tuple[Mesh | None, str | None]:
    """`load` as (mesh, None), or (None, the reason) when the connector is on and its settings cannot be used: the
    caller must not use llama-swap then."""
    try:
        return await load(session), None
    except ConfigIllegibile as e:
        return None, str(e)


@register
class SmmeshConnector(DataSource):
    """The connector of the bus: its switch and settings («Connettori»), its test (the node answers with the key and
    lists the PC), and the health the local model writes: the key refused, the node not reachable or without a node
    for the model («attenzione»: the requests wait), back to ok at the first answer."""

    name = CONNECTOR
    label = "SMMesh (bus della scheda)"
    description = ("Coda comune della scheda video del PC di casa (SMMesh): le richieste al modello locale passano "
                   "dal nodo del PC con la chiave del progetto (sempre: con il nodo spento o in pausa le richieste "
                   "aspettano, mai llama-swap diretto); spento, si usa llama-swap come prima")
    capabilities = frozenset({"coda della scheda video"})
    config_fields = ("project_key",)
    optional_config_fields = ("base_url", "node_name")
    default_rate_limit_per_min = 600

    async def health_check(self) -> None:
        mesh = Mesh.of_connector(self.config)
        if mesh is None:
            self.outcome = (False, "chiave del progetto mancante")
            raise SourceError("SMMesh: chiave del progetto mancante")
        try:
            node = await nodo(self.http, mesh)
        except MeshError as e:
            self.outcome = (False, str(e))
            raise SourceError(str(e), e.status) from None
        if node is None:
            msg = f"SMMesh: il nodo {mesh.node} non è tra i nodi del progetto (nome del nodo o progetto da controllare)"
            self.outcome = (False, msg)
            raise SourceError(msg)
        self.outcome = (True, None)


@contextlib.asynccontextmanager
async def banco(redis: Any, http: httpx.AsyncClient, mesh: Mesh | None, chi: str) -> AsyncIterator[Mesh | None]:
    """The whole card for the bench (`modelli-valuta`, `newsllm-valuta`), in place of `regista.banco_esclusivo`:
    with the bus, the lease of the PC's node (yields the Mesh with the lease: the bench's requests carry it);
    without the bus the regista's exclusive lease as before (yields None). With the bus on and its node off, never
    the regista and llama-swap (16/12 23:05): the bench does not start.
    `regista.BancoOccupato` when the lease is refused (another bench, 503 lease_timeout, a wrong key) or the node is
    not reachable."""
    if mesh is None:
        async with regista.banco_esclusivo(redis, chi):
            yield None
        return
    async with contextlib.AsyncExitStack() as stack:
        try:
            leased = await stack.enter_async_context(prenotazione(http, mesh))
        except NodoSpento:
            raise regista.BancoOccupato(f"{NODO_NON_RAGGIUNGIBILE}: il banco non parte") from None
        except MeshError as e:
            raise regista.BancoOccupato(f"prenotazione del nodo rifiutata: {e}") from None
        yield leased
