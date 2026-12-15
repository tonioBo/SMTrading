"""The TV screens' API, opened by a user's display link only (no portal session, no
password). The TV page is `/tv#token=<link>`: the fragment never reaches a server (nor
its access logs); the page posts it once to `/session`, which checks it and sets the
`smt_tv` cookie (HttpOnly, Secure, SameSite=Strict, path /api/tv-display). Every other
route accepts that cookie or the `X-SMT-TV-Token` header (the «SMTrading TV» app, on the
plain-http LAN entry `tv-app` of nginx: no cookie there); a `?token=` query is ignored. The
header wins over the cookie and is checked the same way. Read only; the data that
user sees in the portal, nothing else. A missing, revoked or foreign link is 401 at once
(each request checks the stored link, also behind a cookie set before).

    POST /api/tv-display/session {token}   {"ok": true} + the cookie (401 if invalid)
    POST /api/tv-display/code              {poll_id, code, expires_in_s, poll_s}: a pairing
                                           code to show (no login; CREATE_LIMIT per
                                           client address, `tv.codes`)
    GET  /api/tv-display/code/{poll_id}    {state: pending | claimed | expired}; claimed
                                           (once): the cookie of the claiming user's link;
                                           for the app (`X-SMT-TV-App: 1` on the nginx
                                           entry `tv-app` only): {state, token}, no cookie

    GET /api/tv-display/selection?after=   {screen, rotation, interval_s, version,
                                           screens, updated_at, poll_s, now, sound,
                                           sound_events, sound_cursor}
    GET /api/tv-display/flow?after=&window=
                                           the river (admins only, like its page): the
                                           portal page's flows (`flow.live`), the summary
                                           of `window` (1|5|15; none: 5)
    GET /api/tv-display/campaign           «Conti reali»: equity, portfolios, positions,
                                           fills
    GET /api/tv-display/health             health sections, nodes (admins), alerts
    GET /api/tv-display/markets            «Mercati di oggi»: indices, followed titles, the
                                           sector map (closed markets: the last close, said)
    GET /api/tv-display/orders             «Ordini ed esecuzioni»: the day's decisions with
                                           their orders, orders, fills (or the last day
                                           that has some)
    GET /api/tv-display/campaign_chart     «Andamento dei conti reali»: the last 30 days,
                                           the total value day by day, each portfolio
    GET /api/tv-display/lab                «Sperimentatore»: the Laboratorio at a glance
                                           (strategies by state, the latest trials, last
                                           night and the next, the cage: `tv.lab_screen`)

Every screen read counts on the «Fiume dei flussi» (`flow.pulses`, Database or Prezzi → Schermo TV).
"""

from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from smtrading.admin.auth import ENTRY_HEADER, DbSession, RedisClient
from smtrading.admin.common import DisplayQuotes
from smtrading.admin.models import AdminUser
from smtrading.common.errors import ErrorCode
from smtrading.flow import pulses
from smtrading.flow.health import flow_health
from smtrading.flow.summary import WINDOWS
from smtrading.mcp.dto import to_jsonable
from smtrading.tv import codes, display, lab_screen, link, sounds
from smtrading.tv import service as tv
from smtrading.tv.models import TvDisplay

router = APIRouter(prefix="/api/tv-display", tags=["tv-display"])

COOKIE = "smt_tv"
TOKEN_HEADER = "X-SMT-TV-Token"
APP_HEADER = "X-SMT-TV-App"
# set by nginx on its plain-http LAN entry for the TV app only (every other entry
# overwrites a client-sent X-SMT-Entry with its own name: proxy-common.conf)
ENTRY_TV_APP = "tv-app"
COOKIE_MAX_AGE_S = 400 * 24 * 3600
OVERLAP_S = 10
INVALID_LINK = "link della TV non valido o revocato: apri di nuovo l'indirizzo dal portale"


class DisplayRefused(Exception):
    def __init__(self, status: int, message: str) -> None:
        self.status, self.message = status, message


def refused_response(e: DisplayRefused) -> JSONResponse:
    """Also the app's handler of DisplayRefused (api.main)."""
    return JSONResponse({"code": str(ErrorCode.FORBIDDEN), "message": e.message,
                         "details": {}}, status_code=e.status)


class SessionIn(BaseModel):
    token: str = Field(max_length=link.TOKEN_MAX)


async def _owner(request: Request, session: DbSession) -> tuple[TvDisplay, AdminUser]:
    token = request.headers.get(TOKEN_HEADER) or request.cookies.get(COOKIE)
    owner = await tv.display_owner(session, token)
    if owner is None:
        raise DisplayRefused(401, INVALID_LINK)
    return owner


Owner = Annotated[tuple[TvDisplay, AdminUser], Depends(_owner)]


def _time(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        t = datetime.fromisoformat(raw.strip().replace(" ", "+"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


async def _sound_events(session, redis, admin: bool, after: datetime | None,
                        now: datetime) -> list[dict]:
    """Fills, the activity feed's sounds and health transitions since `after` (minus OVERLAP_S: the page drops the ids
    it has seen). Commits (the shared health incidents)."""
    if after is None:  # the first poll: nothing from the past
        return []
    since = max(after - timedelta(seconds=OVERLAP_S), now - sounds.LOOKBACK)
    events = await sounds.fill_events(session, since, now)
    events += await sounds.activity_events(session, since, now)
    sysh = await display.system_health_cached(session, redis, now)
    nodes = None
    if admin:
        fh = await flow_health(session, redis)
        nodes = fh["nodes"]
    state = await sounds.update_incidents(session, sysh["health"], nodes, now)
    events += sounds.health_events(state, since, now, admin=admin)
    events.sort(key=lambda e: (e["at"], e["id"]))
    return events[-sounds.EVENTS_MAX:]


@router.post("/session")
async def open_session(body: SessionIn, response: Response, session: DbSession) -> dict:
    """The TV page's first call: the link from the URL fragment becomes the cookie."""
    if await tv.display_owner(session, body.token) is None:
        raise DisplayRefused(401, INVALID_LINK)
    _set_cookie(response, body.token)
    return {"ok": True}


def _set_cookie(response: Response, token: str) -> None:
    response.set_cookie(COOKIE, token, max_age=COOKIE_MAX_AGE_S, httponly=True,
                        secure=True, samesite="strict", path="/api/tv-display")


@router.post("/code")
async def new_code(request: Request, redis: RedisClient) -> dict:
    """A code for the TV page to show (`/tv` without a session): the user writes it in
    the portal; the page polls `GET /code/{poll_id}`."""
    return await codes.create(redis, request.client.host if request.client else None)


def _is_tv_app(request: Request) -> bool:
    """The app asks for the token in the body: only on the nginx `tv-app` entry."""
    return (request.headers.get(APP_HEADER) == "1"
            and request.headers.get(ENTRY_HEADER) == ENTRY_TV_APP)


@router.get("/code/{poll_id}")
async def code_state(poll_id: str, request: Request, response: Response,
                     session: DbSession, redis: RedisClient) -> dict:
    state, user_id = await codes.poll(redis, poll_id)
    if state != "claimed":
        return {"state": state}
    user = await session.get(AdminUser, user_id)
    if user is None or not user.active:
        return {"state": "expired"}
    d = await tv.get_display(session, user_id, lock=True)
    tv.ensure_link(d)  # the claim made it; revoked since: a new one
    token = link.token_for(d.link_id, d.link_secret_encrypted)
    await session.commit()
    if _is_tv_app(request):
        return {"state": "claimed", "token": token}
    _set_cookie(response, token)
    return {"state": "claimed"}


@router.get("/selection")
async def selection(owner: Owner, session: DbSession, redis: RedisClient,
                    after: str | None = None) -> dict:
    d, user = owner
    now = datetime.now(UTC)
    out = {**tv.display_dto(d, user), "screens": tv.allowed_screens(user),
           "poll_s": tv.POLL_S, "now": now, "sound": sounds.settings_dto(d, now)}
    del out["portal_url"]
    events = []
    if d.sound_enabled:
        events = await _sound_events(session, redis, user.is_admin, _time(after), now)
    out.update(sound_events=events, sound_cursor=now)
    return to_jsonable(out)


def _flow_window(raw: str | None) -> int:
    """1, 5 or 15 minutes, like the portal page (its «oggi» is not read every 2 s); else
    (none: the app installed before 04/12, or a bad value) the screen's old 5 minutes."""
    try:
        w = int(raw or "")
    except ValueError:
        return display.FLOW_WINDOW
    return w if w in WINDOWS else display.FLOW_WINDOW


@router.get("/flow")
async def flow(owner: Owner, session: DbSession, redis: RedisClient,
               after: str | None = None, window: str | None = None):
    _, user = owner
    if not user.is_admin:
        return refused_response(DisplayRefused(403, "il Fiume dei flussi è solo per gli "
                                              "amministratori"))
    await pulses.add(redis, pulses.TV_READ, "flow")
    return to_jsonable(await display.flow_screen(session, redis, after=_time(after),
                                                 now=datetime.now(UTC),
                                                 window=_flow_window(window)))


@router.get("/campaign")
async def campaign(owner: Owner, session: DbSession, redis: RedisClient,
                   qs: DisplayQuotes) -> dict:
    await pulses.add(redis, pulses.TV_READ, "campaign")
    return to_jsonable(await display.campaign_screen(session, now=datetime.now(UTC), qs=qs))


@router.get("/health")
async def health(owner: Owner, session: DbSession, redis: RedisClient) -> dict:
    _, user = owner
    await pulses.add(redis, pulses.TV_READ, "health")
    return to_jsonable(await display.health_screen(session, redis, now=datetime.now(UTC),
                                                   with_nodes=user.is_admin))


@router.get("/markets")
async def markets(owner: Owner, request: Request, session: DbSession,
                  redis: RedisClient) -> dict:
    from smtrading.admin.routes_markets_v2 import services

    runtime = getattr(request.app.state, "mcp_runtime", None)
    await pulses.add(redis, pulses.TV_READ, "markets")
    return to_jsonable(await display.markets_screen(
        session, redis, services(request).overview, getattr(runtime, "router", None),
        now=datetime.now(UTC)))


@router.get("/orders")
async def orders(owner: Owner, session: DbSession, redis: RedisClient) -> dict:
    await pulses.add(redis, pulses.TV_READ, "orders")
    return to_jsonable(await display.orders_screen(session, now=datetime.now(UTC)))


@router.get("/campaign_chart")
async def campaign_chart(owner: Owner, session: DbSession, redis: RedisClient,
                         qs: DisplayQuotes) -> dict:
    await pulses.add(redis, pulses.TV_READ, "campaign_chart")
    return to_jsonable(await display.campaign_chart_screen(session, now=datetime.now(UTC),
                                                           qs=qs))


@router.get("/lab")
async def lab(owner: Owner, session: DbSession, redis: RedisClient,
              qs: DisplayQuotes) -> dict:
    await pulses.add(redis, pulses.TV_READ, "lab")
    return to_jsonable(await lab_screen.lab_screen(session, redis, qs, now=datetime.now(UTC)))
