"""The social sources whose terms allow automated reading (spec «Fonti»): two connectors born OFF, each switched on
by the owner on the «Connettori» page once he has put his own credentials there (none is created here).

- `social_bluesky` (Bluesky, AT Protocol): `com.atproto.server.createSession` with the account's handle and an *app
  password*, then `app.bsky.feed.searchPosts` (sort latest). Posts with moderation labels are skipped (the developer
  guidelines ask to respect labels and deletions: we keep only a short excerpt, no author, for KEEP_DAYS).
- `social_reddit` (Reddit Data API, OAuth «application only»: client_credentials with the app's id and secret; new
  apps need Reddit's approval since 11/2025): `/r/<subreddits>/search` (restrict_sr, sort new, last week). NSFW,
  pinned and removed posts are skipped.

Requests: a generic User-Agent (USER_AGENT; Reddit's `user_agent` config can replace it, the owner's choice), never a
name or an email of the owner. They never go through `DataSource._get`: the posts are not copied to Sestante's
«raccolta». Every request takes its token from the connector's rate limit (`admit`); a failure is a SourceError in
plain Italian without URLs or credentials."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx

from smtrading.datasources.base import DataSource, NotConfigured, SourceError, register

USER_AGENT = "SMTrading-umore/1.0"
BLUESKY_PDS = "https://bsky.social"
REDDIT_AUTH = "https://www.reddit.com/api/v1/access_token"
REDDIT_API = "https://oauth.reddit.com"
REDDIT_SUBREDDITS = "stocks+investing+wallstreetbets+ItaliaPersonalFinance+borsaitaliana"
MAX_LIMIT = 25


@dataclass(frozen=True)
class Post:
    id: str  # the post's id at the source (only its fingerprint is stored)
    testo: str
    postato_at: datetime


def _ts(v: Any) -> datetime | None:
    try:
        if isinstance(v, (int, float)):
            return datetime.fromtimestamp(float(v), UTC)
        t = datetime.fromisoformat(str(v))
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


class _Social(DataSource):
    capabilities = frozenset({"umore dei social"})
    requires_key = True
    default_rate_limit_per_min = 30

    def headers(self) -> dict[str, str]:
        return {"User-Agent": USER_AGENT}

    async def _send(self, method: str, url: str, **kw: Any) -> httpx.Response:
        if self.admit is not None:
            await self.admit()
        try:
            r = await self.http.request(method, url, timeout=self.timeout_s, **kw)
        except httpx.HTTPError as e:
            self.outcome = (False, type(e).__name__)
            raise SourceError(f"{self.label} non risponde ({type(e).__name__})") from None
        if r.status_code >= 400:
            self.outcome = (False, f"HTTP {r.status_code}")
            what = "credenziali rifiutate" if r.status_code in (401, 403) else "errore"
            raise SourceError(f"{self.label}: {what} (HTTP {r.status_code})", r.status_code)
        if self.outcome is None or self.outcome[0]:
            self.outcome = (True, None)
        return r

    def _json(self, r: httpx.Response) -> dict[str, Any]:
        try:
            body = r.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            self.outcome = (False, "risposta non leggibile")
            raise SourceError(f"{self.label}: risposta non leggibile")
        return body

    def _need(self, *keys: str) -> list[str]:
        vals = [str(self.config.get(k) or "").strip() for k in keys]
        if not all(vals):
            raise NotConfigured(f"{self.label}: mancano le credenziali nella pagina Connettori")
        return vals

    async def cerca(self, term: str, limit: int = MAX_LIMIT) -> list[Post]:
        raise NotImplementedError

    async def health_check(self) -> None:
        await self._login()

    async def _login(self) -> str:
        raise NotImplementedError


@register
class Bluesky(_Social):
    name = "social_bluesky"
    label = "Bluesky (social)"
    description = ("Post pubblici di Bluesky sui nostri titoli (ricerca per cashtag), letti dal modello locale per "
                   "l'umore dei social. Serve un account con una app password; nasce spento")
    config_fields = ("handle", "app_password")
    optional_config_fields = ("pds_url",)

    _token: str | None = None

    @property
    def pds(self) -> str:
        return (str(self.config.get("pds_url") or "").strip() or BLUESKY_PDS).rstrip("/")

    async def _login(self) -> str:
        if self._token:
            return self._token
        handle, password = self._need("handle", "app_password")
        body = self._json(await self._send("POST", f"{self.pds}/xrpc/com.atproto.server.createSession",
                                           json={"identifier": handle, "password": password},
                                           headers=self.headers()))
        token = body.get("accessJwt")
        if not isinstance(token, str) or not token:
            raise SourceError(f"{self.label}: accesso non riuscito")
        self._token = token
        return token

    async def cerca(self, term: str, limit: int = MAX_LIMIT) -> list[Post]:
        token = await self._login()
        body = self._json(await self._send(
            "GET", f"{self.pds}/xrpc/app.bsky.feed.searchPosts",
            params={"q": term, "limit": min(limit, MAX_LIMIT), "sort": "latest"},
            headers={**self.headers(), "Authorization": f"Bearer {token}"}))
        out = []
        for p in body.get("posts") or []:
            if not isinstance(p, dict) or p.get("labels"):  # moderation labels: skipped
                continue
            rec = p.get("record") if isinstance(p.get("record"), dict) else {}
            text, at, uri = rec.get("text"), _ts(rec.get("createdAt") or p.get("indexedAt")), p.get("uri")
            if isinstance(text, str) and text.strip() and at and isinstance(uri, str):
                out.append(Post(uri, text, at))
        return out


@register
class Reddit(_Social):
    name = "social_reddit"
    label = "Reddit (social)"
    description = ("Post pubblici di Reddit sui nostri titoli (API ufficiale, sola lettura), letti dal modello "
                   "locale per l'umore dei social. Serve un'app approvata da Reddit; nasce spento")
    config_fields = ("client_id", "client_secret")
    optional_config_fields = ("user_agent", "subreddits")

    _token: str | None = None

    def headers(self) -> dict[str, str]:
        return {"User-Agent": str(self.config.get("user_agent") or "").strip() or USER_AGENT}

    async def _login(self) -> str:
        if self._token:
            return self._token
        cid, secret = self._need("client_id", "client_secret")
        body = self._json(await self._send("POST", REDDIT_AUTH, data={"grant_type": "client_credentials"},
                                           auth=(cid, secret), headers=self.headers()))
        token = body.get("access_token")
        if not isinstance(token, str) or not token:
            raise SourceError(f"{self.label}: accesso non riuscito")
        self._token = token
        return token

    async def cerca(self, term: str, limit: int = MAX_LIMIT) -> list[Post]:
        token = await self._login()
        subs = str(self.config.get("subreddits") or "").strip() or REDDIT_SUBREDDITS
        body = self._json(await self._send(
            "GET", f"{REDDIT_API}/r/{subs}/search",
            params={"q": term, "restrict_sr": 1, "sort": "new", "t": "week", "limit": min(limit, MAX_LIMIT),
                    "raw_json": 1},
            headers={**self.headers(), "Authorization": f"Bearer {token}"}))
        data = body.get("data") if isinstance(body.get("data"), dict) else {}
        out = []
        for c in data.get("children") or []:
            d = c.get("data") if isinstance(c, dict) and isinstance(c.get("data"), dict) else None
            if d is None or d.get("over_18") or d.get("stickied") or d.get("removed_by_category"):
                continue
            text = " ".join(x for x in (d.get("title"), d.get("selftext")) if isinstance(x, str) and x.strip())
            at, pid = _ts(d.get("created_utc")), d.get("name") or d.get("id")
            if text and at and isinstance(pid, str):
                out.append(Post(pid, text, at))
        return out


SOURCES: dict[str, type[_Social]] = {Bluesky.name: Bluesky, Reddit.name: Reddit}
