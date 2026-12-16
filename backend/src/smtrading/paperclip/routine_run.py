"""Starting a controlled routine (E19 «giri semplici», owner 16/12/2026): the only write of this
client is `POST /api/routines/{id}/run` for the routine ids of `giri.routines.ROUTINE_IDS` (an
explicit allowlist: any other routine, path or method but GET is refused before any network
I/O), plus GET `/api/routines/{id}` to see whether the routine's own schedule trigger is still on.

The run is `source: "api"` with an idempotency key per scheduled fire: Paperclip returns the run
already created for the same key (verified on its code, `dispatchRoutineRun`), so a retry after a
crash or a timeout never starts a second run. A routine with an execution still open coalesces
the new run into it (its concurrency policy), as its schedule trigger did. Errors are short
Italian texts that never contain the key."""

import re
from typing import Any, Self
from urllib.parse import quote

import httpx

from smtrading.common.logsetup import register_secret
from smtrading.paperclip.client import PaperclipError
from smtrading.paperclip.config import PaperclipConfig

WRITE_REFUSED = "Paperclip: avvio di routine non consentito"


class RoutineRunTransport(httpx.AsyncBaseTransport):
    """GET always; POST only to `{prefix}/api/routines/{id}/run` with `id` in `allowed`."""

    def __init__(self, allowed: frozenset[str], inner: httpx.AsyncBaseTransport | None = None, *,
                 prefix: str = "") -> None:
        self._allowed = frozenset(allowed)
        self._inner = inner or httpx.AsyncHTTPTransport()
        self._run = re.compile(rf"^{re.escape(prefix.rstrip('/'))}/api/routines/([^/]+)/run$")

    def _ok(self, request: httpx.Request) -> bool:
        if request.method == "GET":
            return True
        if request.method != "POST":
            return False
        path = request.url.raw_path.split(b"?", 1)[0].decode("ascii", "replace")
        m = self._run.match(path)
        return m is not None and m.group(1) in self._allowed

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if not self._ok(request):
            raise RuntimeError(WRITE_REFUSED)
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()


class RoutineRunner:
    def __init__(self, cfg: PaperclipConfig, allowed: frozenset[str], *,
                 transport: httpx.AsyncBaseTransport | None = None, timeout: float = 15.0) -> None:
        if not cfg.complete:
            raise PaperclipError("configurazione incompleta: URL, id azienda e chiave board")
        register_secret(cfg.board_key or "")
        base = str(cfg.base_url).rstrip("/")
        prefix = httpx.URL(base).raw_path.decode("ascii").rstrip("/")
        self._http = httpx.AsyncClient(
            base_url=base, transport=RoutineRunTransport(allowed, transport, prefix=prefix),
            timeout=timeout, follow_redirects=False,
            headers={"Authorization": f"Bearer {cfg.board_key}", "Accept": "application/json"})

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._http.aclose()

    async def _call(self, method: str, path: str, body: dict | None = None) -> Any:
        try:
            r = await self._http.request(method, path, json=body)
        except httpx.TimeoutException:
            raise PaperclipError("timeout") from None
        except httpx.HTTPError:
            raise PaperclipError("non raggiungibile") from None
        if r.status_code >= 300:
            raise PaperclipError(f"HTTP {r.status_code}")
        try:
            return r.json()
        except ValueError:
            raise PaperclipError("risposta non JSON") from None

    async def schedule_on(self, routine_id: str) -> bool:
        """Whether the routine has an enabled, not archived schedule trigger in Paperclip (it
        then starts the routine itself)."""
        body = await self._call("GET", f"/api/routines/{quote(routine_id, safe='')}")
        if not isinstance(body, dict):
            raise PaperclipError("risposta inattesa")
        return any(isinstance(t, dict) and t.get("kind") == "schedule" and t.get("enabled")
                   and not t.get("archived") for t in body.get("triggers") or [])

    async def run(self, routine_id: str, idempotency_key: str, payload: dict[str, Any]) -> str | None:
        """Start the routine; the run's id (None if Paperclip gave none)."""
        body = await self._call("POST", f"/api/routines/{quote(routine_id, safe='')}/run",
                                {"source": "api", "idempotencyKey": idempotency_key[:255],
                                 "payload": payload})
        run_id = body.get("id") if isinstance(body, dict) else None
        return str(run_id)[:64] if run_id else None
