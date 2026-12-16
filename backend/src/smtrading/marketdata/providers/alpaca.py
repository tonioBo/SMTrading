import json
import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

import websockets

from smtrading.instruments.models import AssetClass
from smtrading.marketdata.minute_bars import StreamBar
from smtrading.marketdata.provider import DataProvider, StreamRefused, StreamSymbolLimit
from smtrading.marketdata.registry import register
from smtrading.marketdata.types import Bar, Capability, DayChange, NewsItem, Quote, Timeframe
from smtrading.marketdata.wscoalesce import PING_TIMEOUT_S, coalesced
from smtrading.storico import context as history_ctx

log = logging.getLogger("smtrading.marketdata.alpaca")

BASE_URL = "https://data.alpaca.markets"
WS_BASE = "wss://stream.data.alpaca.markets"
DEFAULT_FEED = "iex"
# the free data plan serves the full SIP feed for history, if the request ends at least 15 minutes ago
HISTORICAL_DELAY = timedelta(minutes=16)
BARS_PAGE_LIMIT = 10000
NEWS_MAX_LIMIT = 50
INVALID_KEY = "alpaca: chiave non valida"
# the free data plan allows one socket per key: a 406 means another session (another
# client with the same key, or our own dropped one Alpaca has not timed out yet) holds it
CONNECTION_LIMIT = 406
# the free data plan also caps the subscriptions of a socket: 405 «symbol limit exceeded»
SYMBOL_LIMIT = 405
CONNECTION_LIMIT_RETRY_S = 180
# a feed the data plan does not serve for a request: 403 «subscription does not permit querying recent SIP data», 422
FEED_REFUSED = (403, 422)


class FeedRefused(RuntimeError):
    """The feed asked for is not served (the price history then falls back to IEX)."""


TIMEFRAMES = {
    Timeframe.m1: "1Min",
    Timeframe.m5: "5Min",
    Timeframe.m15: "15Min",
    Timeframe.h1: "1Hour",
    Timeframe.d1: "1Day",
    Timeframe.w1: "1Week",
}
# 08/12/2026: the stock bars endpoint answers `adjustment=raw` by default: a split was a fake jump in the daily
# history (bars_1d, signals, Sestante). Daily and longer bars are asked split-adjusted, as Yahoo's `Close`
# (yfinance `auto_adjust=False`: split-adjusted, not for dividends, so `split` and not `all`). Intraday bars stay raw,
# as traded: the live stream's minute bars and the quotes are raw, the minute history and Sestante's «barre1m» days
# already sent are raw and are never fetched again, so an adjusted fetch would put a jump between old and new
# minutes; within a day and since the last split raw and adjusted are the same. Crypto: no splits, no parameter.
SPLIT_ADJUSTED = frozenset({Timeframe.d1, Timeframe.w1})


def _dec(value: object) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        d = Decimal(str(value))
    except InvalidOperation:
        return None
    return d if d.is_finite() else None


def _price(value: object) -> Decimal | None:
    """Alpaca reports a missing side of the book as 0."""
    d = _dec(value)
    return d if d else None


def _ts(raw: object) -> datetime | None:
    """None for a missing or garbage time: never now(), which would defeat STALE_QUOTE."""
    if isinstance(raw, str):
        try:  # RFC-3339 with nanoseconds: fromisoformat truncates past microseconds
            return datetime.fromisoformat(raw).astimezone(UTC)
        except ValueError:
            pass
    return None


def _is_crypto(provider_symbol: str) -> bool:
    return "/" in provider_symbol


def parse_alpaca_ws(
    msg_list: list, reverse_map: dict[str, str] | None = None, state: dict[str, Quote] | None = None
) -> list[Quote]:
    """Pure parser for a WS frame (a JSON array) of quote (T == "q") and trade (T == "t")
    messages, merged per symbol: a quote sets bid/ask keeping the last known trade price, a
    trade sets last keeping the last known bid/ask; ts is the newest message time seen.
    state: canonical -> last emitted Quote, kept across frames by the caller (one per socket).
    reverse_map: Alpaca symbol -> canonical; unmapped symbols fall back to "BTC/USD" -> "BTC-USD"."""
    if state is None:
        state = {}
    quotes: list[Quote] = []
    for msg in msg_list:
        if not isinstance(msg, dict) or msg.get("T") not in ("q", "t"):
            continue
        symbol = msg.get("S")
        if not isinstance(symbol, str):
            continue
        if reverse_map is not None:
            canonical = reverse_map.get(symbol)
            if canonical is None:
                continue
        else:
            canonical = symbol.replace("/", "-")
        ts = _ts(msg.get("t"))
        if ts is None:
            continue
        prev = state.get(canonical)
        if prev is not None and prev.ts > ts:
            ts = prev.ts  # a late message never moves the quote time backwards
        if msg["T"] == "q":
            bid, ask = _price(msg.get("bp")), _price(msg.get("ap"))
            last, last_ts = (prev.last, prev.last_ts) if prev else (None, None)
        else:
            last = _price(msg.get("p"))
            if last is None:
                continue
            bid, ask = (prev.bid, prev.ask) if prev else (None, None)
            last_ts = _ts(msg.get("t"))  # the trade's own time (15/12: carried forward by
            # the quotes, it may be of yesterday while the quote looks fresh)
        quote = Quote(symbol=canonical, bid=bid, ask=ask, last=last, ts=ts, provider="alpaca",
                      last_ts=last_ts)
        state[canonical] = quote
        quotes.append(quote)
    return quotes


def parse_alpaca_bars(msg_list: list, reverse_map: dict[str, str] | None = None) -> list[StreamBar]:
    """Pure parser for the minute bar messages (T == "b") of a WS frame. reverse_map: Alpaca
    symbol -> canonical (unknown symbols dropped); None: "BTC/USD" -> "BTC-USD"."""
    out: list[StreamBar] = []
    for msg in msg_list:
        if not isinstance(msg, dict) or msg.get("T") != "b":
            continue
        symbol = msg.get("S")
        if not isinstance(symbol, str):
            continue
        canonical = (reverse_map.get(symbol) if reverse_map is not None
                     else symbol.replace("/", "-"))
        ts = _ts(msg.get("t"))
        o, h, low, c = (_dec(msg.get(k)) for k in ("o", "h", "l", "c"))
        if canonical is None or ts is None or None in (o, h, low, c):
            continue
        volume = _dec(msg.get("v")) or Decimal(0)
        out.append(StreamBar(canonical, Bar(ts=ts, open=o, high=h, low=low, close=c,
                                            volume=volume)))
    return out


def news_content(config: dict) -> bool:
    """The connector's "news_content" (portal, Connettori; default off): ask Alpaca for the article's body
    (`include_content`, Benzinga's content). Off until the owner checks the data plan's terms allow keeping it."""
    return str((config or {}).get("news_content") or "").strip().lower() in ("1", "true", "si", "sì", "yes", "on")


def historical_feed(config: dict) -> str | None:
    value = str(config.get("historical_feed") or "").strip().lower()
    return value if value == "sip" else None


@register
class AlpacaProvider(DataProvider):
    # free plan: 30 subscriptions per socket; every symbol takes quotes and trades (2), its
    # 1-minute bars one more
    stream_subscription_limit = 30
    stream_subscriptions_per_symbol = 2
    stream_subscriptions_per_bar = 1
    supports_stream_bars = True  # 1-minute bars on the same socket ("bars" channel)
    name = "alpaca"
    capabilities = frozenset({Capability.quote, Capability.bars, Capability.stream, Capability.news})
    asset_classes = frozenset({AssetClass.us_equity, AssetClass.crypto})
    requires_key = True
    config_fields = ("key_id", "secret_key")  # the Alpaca account's API keys
    optional_config_fields = ("historical_feed", "news_content")
    default_rate_limit_per_min = 200
    # its feed (fiscal.ai) tags "QQQ" on Questcorp Mining (CSE), "T" on TELUS (TSX), ...
    news_tags_unverified = True

    def _default_symbol(self, symbol: str, asset_class: AssetClass) -> str:
        if asset_class == AssetClass.us_equity:
            # share classes: the catalog writes BF-B (Yahoo's style), Alpaca wants BF.B; one
            # BF-B in a 200-symbol request made Alpaca refuse the whole request (400, 05/12)
            return symbol.replace("-", ".")
        if asset_class == AssetClass.crypto:
            base, sep, quote = symbol.partition("-")
            if sep and base and quote:
                return f"{base}/{quote}"
        raise self._unsupported(f"symbol {symbol}")

    @property
    def feed(self) -> str:
        return self.config.get("feed") or DEFAULT_FEED

    @property
    def historical_feed(self) -> str | None:
        """config "historical_feed" ("sip"): the feed of stock bars that end more than HISTORICAL_DELAY ago;
        unset (or anything else, typed by hand in the portal), every request uses `feed`"""
        return historical_feed(self.config)

    def _bars_feed(self, end: datetime) -> str:
        """The feed of a stock bars request: the price history's own (`storico.context`, e.g. "sip") for its passes,
        else the connector's `historical_feed`; either only for bars that end more than HISTORICAL_DELAY ago."""
        old = end <= datetime.now(UTC) - HISTORICAL_DELAY
        ctx = history_ctx.current()
        if ctx is not None and ctx.feed and not ctx.feed_refused:
            return ctx.feed if old or ctx.feed == DEFAULT_FEED else self.feed
        if self.historical_feed and old:
            return self.historical_feed
        return self.feed

    def _credentials(self) -> tuple[str, str]:
        key_id, secret = self.config.get("key_id"), self.config.get("secret_key")
        if not key_id or not secret:
            raise self._unsupported("request without API keys")
        return key_id, secret

    async def _get(self, path: str, params: dict, *, refused: tuple[int, ...] = ()) -> dict:
        key_id, secret = self._credentials()
        resp = await self.http.get(
            f"{BASE_URL}{path}",
            params=params,
            headers={"APCA-API-KEY-ID": key_id, "APCA-API-SECRET-KEY": secret},
        )
        if resp.status_code in refused:
            raise FeedRefused(f"{params.get('feed')} {resp.status_code}: {resp.text[:200]}")
        if resp.status_code in (401, 403):
            raise RuntimeError(INVALID_KEY)
        resp.raise_for_status()
        return json.loads(resp.text, parse_float=Decimal)

    # latest quotes/trades take many symbols in one request: the free plan's limit is 200
    # requests a minute whatever their size, so a batch costs its requests, not its symbols
    quote_batch_max = 200

    def quote_cost(self, items: list[tuple[str, str]]) -> int:
        stocks = sum(1 for _, ps in items if not _is_crypto(ps))
        crypto = len(items) - stocks
        chunks = -(-stocks // self.quote_batch_max) + (1 if crypto else 0)
        return max(1, 2 * chunks)  # latest quotes + latest trades

    async def get_quotes(self, items: list[tuple[str, str]]) -> dict[str, Quote]:
        stocks = [(c, ps) for c, ps in items if not _is_crypto(ps)]
        crypto = [(c, ps) for c, ps in items if _is_crypto(ps)]
        out: dict[str, Quote] = {}
        for i in range(0, len(stocks), self.quote_batch_max):
            chunk = stocks[i:i + self.quote_batch_max]
            params = {"symbols": ",".join(ps for _, ps in chunk), "feed": self.feed}
            quotes = (await self._get("/v2/stocks/quotes/latest", params))["quotes"]
            trades = (await self._get("/v2/stocks/trades/latest", params))["trades"]
            out.update(self._build(chunk, quotes, trades))
        if crypto:
            params = {"symbols": ",".join(ps for _, ps in crypto)}
            quotes = (await self._get("/v1beta3/crypto/us/latest/quotes", params))["quotes"]
            trades = (await self._get("/v1beta3/crypto/us/latest/trades", params))["trades"]
            out.update(self._build(crypto, quotes, trades))
        return out

    day_change_chunk = 200  # symbols per snapshots request (the URL stays short)
    day_change_cost = 1

    async def get_day_changes(self, items: list[tuple[str, str]]) -> dict[str, DayChange]:
        """One snapshots request per asset type: the latest session's daily bar close
        against the previous daily bar's close (both from the same feed)."""
        stocks = [(c, ps) for c, ps in items if not _is_crypto(ps)]
        crypto = [(c, ps) for c, ps in items if _is_crypto(ps)]
        out: dict[str, DayChange] = {}
        if stocks:
            params = {"symbols": ",".join(ps for _, ps in stocks), "feed": self.feed}
            out.update(self._changes(stocks, await self._get("/v2/stocks/snapshots", params)))
        if crypto:
            params = {"symbols": ",".join(ps for _, ps in crypto)}
            data = await self._get("/v1beta3/crypto/us/snapshots", params)
            out.update(self._changes(crypto, data.get("snapshots") or {}))
        return out

    def _changes(self, items: list[tuple[str, str]], snaps: dict) -> dict[str, DayChange]:
        out: dict[str, DayChange] = {}
        for canonical, ps in items:
            snap = snaps.get(ps)
            if not isinstance(snap, dict):
                continue
            day, prev = snap.get("dailyBar") or {}, snap.get("prevDailyBar") or {}
            last, prev_close = _price(day.get("c")), _price(prev.get("c"))
            ts = _ts((snap.get("latestTrade") or {}).get("t")) or _ts(day.get("t"))
            if last is None or prev_close is None or ts is None:
                continue
            out[canonical] = DayChange(canonical, last, prev_close, ts, self.name)
        return out

    def _build(self, items: list[tuple[str, str]], quotes: dict, trades: dict) -> dict[str, Quote]:
        out: dict[str, Quote] = {}
        for canonical, ps in items:
            q, t = quotes.get(ps), trades.get(ps)
            if not q and not t:
                continue
            q, t = q or {}, t or {}
            ts = _ts(q.get("t") or t.get("t"))
            if ts is None:
                continue
            out[canonical] = Quote(
                symbol=canonical,
                bid=_price(q.get("bp")),
                ask=_price(q.get("ap")),
                last=_price(t.get("p")),
                ts=ts,
                provider=self.name,
                last_ts=_ts(t.get("t")) if t.get("p") is not None else None,
            )
        return out

    async def get_bars(
        self, symbol: str, provider_symbol: str, timeframe: Timeframe, start: datetime, end: datetime
    ) -> list[Bar]:
        got = await self._bars({provider_symbol: symbol}, timeframe, start, end)
        return got.get(symbol, [])

    # symbols per bars request: the stock and crypto bars endpoints take a comma separated list
    # (one page holds BARS_PAGE_LIMIT bars of all of them together)
    bars_batch = 200

    async def get_bars_many(
        self, items: list[tuple[str, str]], timeframe: Timeframe, start: datetime, end: datetime
    ) -> dict[str, list[Bar]]:
        out: dict[str, list[Bar]] = {}
        for crypto in (False, True):
            group = {ps: sym for sym, ps in items if _is_crypto(ps) == crypto}
            if group:
                out.update(await self._bars(group, timeframe, start, end))
        return out

    async def daily_bars_sip(
        self, by_ps: dict[str, str], start: datetime, end: datetime
    ) -> dict[str, list[Bar]]:
        """Daily stock bars of the consolidated feed (SIP: every exchange's volume, free once 15
        minutes old), for the catalog's liquidity check; {provider symbol: canonical} in."""
        return await self._bars(by_ps, Timeframe.d1, start, end, feed="sip")

    async def _bars(
        self, by_ps: dict[str, str], timeframe: Timeframe, start: datetime, end: datetime,
        feed: str | None = None,
    ) -> dict[str, list[Bar]]:
        """{canonical: bars} of provider symbols (all stocks or all crypto pairs), every page (`next_page_token`).
        In a price-history pass (`storico.context`) every page is counted, and a feed of its own refused by the
        data plan (403/422) is logged and replaced by IEX for the rest of the pass (the request starts again)."""
        crypto = _is_crypto(next(iter(by_ps)))
        ctx = history_ctx.current()
        path = "/v1beta3/crypto/us/bars" if crypto else "/v2/stocks/bars"
        params: dict = {
            "symbols": ",".join(by_ps),
            "timeframe": TIMEFRAMES[timeframe],
            "start": start.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            "end": end.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            "limit": BARS_PAGE_LIMIT,
        }
        if not crypto:
            params["feed"] = feed or self._bars_feed(end)
            if timeframe in SPLIT_ADJUSTED:
                params["adjustment"] = "split"
        own = feed is None and ctx is not None and not crypto and params.get("feed") == ctx.feed \
            and ctx.feed != DEFAULT_FEED
        out: dict[str, list[Bar]] = {}
        while True:
            if ctx is not None:
                ctx.hit(self.name)
            try:
                data = await self._get(path, params, refused=FEED_REFUSED if own else ())
            except FeedRefused as e:
                assert ctx is not None  # `own`
                ctx.feed_refused = str(e)
                log.warning("storico: alpaca refused the %s feed (%s): IEX for the rest of the pass",
                            ctx.feed, e)
                return await self._bars(by_ps, timeframe, start, end, feed=DEFAULT_FEED)
            for ps, rows in (data.get("bars") or {}).items():
                if ps not in by_ps:
                    continue
                bars = out.setdefault(by_ps[ps], [])
                for r in rows or []:
                    if _ts(r["t"]) is None:
                        continue
                    bars.append(
                        Bar(
                            ts=_ts(r["t"]),
                            open=_dec(r["o"]),
                            high=_dec(r["h"]),
                            low=_dec(r["l"]),
                            close=_dec(r["c"]),
                            volume=_dec(r["v"]) or Decimal(0),
                        )
                    )
            token = data.get("next_page_token")
            if not token:
                return out
            params = {**params, "page_token": token}

    async def get_news(self, symbols: list[tuple[str, str]], limit: int) -> list[NewsItem]:
        # news symbols have no slash: "BTC/USD" is "BTCUSD"
        reverse = {ps.replace("/", ""): canonical for canonical, ps in symbols}
        params: dict[str, Any] = {"symbols": ",".join(reverse), "limit": max(1, min(limit, NEWS_MAX_LIMIT))}
        content = news_content(self.config)
        if content:  # Benzinga's article body: only with the connector's switch (off by default)
            params["include_content"] = "true"
        data = await self._get("/v1beta1/news", params)
        items: list[NewsItem] = []
        for n in data.get("news") or []:
            if not n.get("headline") or _ts(n.get("created_at")) is None or n.get("id") is None:
                continue
            items.append(
                NewsItem(
                    id=str(n["id"]),
                    ts=_ts(n["created_at"]),
                    headline=n["headline"],
                    summary=n.get("summary") or None,
                    content=(n.get("content") or None) if content else None,
                    url=n.get("url"),
                    source=n.get("source") or "alpaca",
                    symbols=tuple(reverse[s] for s in n.get("symbols") or [] if s in reverse),
                )
            )
        return sorted(items, key=lambda n: n.ts, reverse=True)[:limit]

    async def stream(
        self, items: list[tuple[str, str]], *, bars: frozenset[str] = frozenset()
    ) -> AsyncIterator[Quote | StreamBar]:
        key_id, secret = self._credentials()
        crypto = bool(items) and _is_crypto(items[0][1])
        reverse = {ps: c for c, ps in items if _is_crypto(ps) == crypto}
        url = self.config.get("ws_url") or (
            f"{WS_BASE}/v1beta3/crypto/us" if crypto else f"{WS_BASE}/v2/{self.feed}"
        )
        auth = {"action": "auth", "key": key_id, "secret": secret}
        # trades too (free IEX and crypto feeds): quotes alone carry no last price
        subscribe = {"action": "subscribe", "quotes": list(reverse), "trades": list(reverse)}
        # minute bars only for symbols already subscribed to quotes and trades
        bar_symbols = [ps for ps in reverse if ps in bars]
        if bar_symbols:
            subscribe["bars"] = bar_symbols
        merged: dict[str, Quote] = {}

        async def handle(raw) -> list[Quote | StreamBar]:
            frame = json.loads(raw, parse_float=Decimal)
            msgs = frame if isinstance(frame, list) else [frame]
            for msg in msgs:
                kind = msg.get("T")
                if kind == "error":
                    text = f"alpaca stream error {msg.get('code')}: {msg.get('msg')}"
                    if msg.get("code") == SYMBOL_LIMIT:
                        raise StreamSymbolLimit(text)
                    if msg.get("code") == CONNECTION_LIMIT:
                        raise StreamRefused(
                            text + " (one socket per key: another session holds it)",
                            retry_after_s=CONNECTION_LIMIT_RETRY_S)
                    raise ConnectionError(text)
                if kind == "success" and msg.get("msg") == "connected":
                    await ws.send(json.dumps(auth))
                elif kind == "success" and msg.get("msg") == "authenticated":
                    await ws.send(json.dumps(subscribe))
            quotes: list[Quote | StreamBar] = list(parse_alpaca_ws(msgs, reverse, merged))
            if bar_symbols:
                quotes.extend(parse_alpaca_bars(msgs, reverse))
            return quotes

        try:
            async with websockets.connect(url, ping_timeout=PING_TIMEOUT_S) as ws:
                async for item in coalesced(ws, handle):
                    yield item
        except (StreamRefused, StreamSymbolLimit):
            raise
        except (TimeoutError, websockets.WebSocketException, OSError) as exc:
            raise ConnectionError(f"alpaca websocket: {exc}") from exc
        raise ConnectionError("alpaca websocket closed")

    async def health_check(self) -> None:
        await self._get("/v2/stocks/quotes/latest", {"symbols": "SPY", "feed": self.feed})
