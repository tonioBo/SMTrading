"""Alpaca options data (spec opzioni §2): quotes of option contracts for the router
(`us_option`, `quote`), and — outside the router's capabilities — the contracts list and the
chain snapshots read by `options.chain`.

Its own connector `alpaca_options`, disabled by default, 30 requests a minute, feed
`indicative` (the free plan: delayed trades, derived quotes) unless the config says `opra`
(403 «OPRA agreement is not signed» without the subscription). The keys are the `alpaca`
connector's when the connector has none of its own (`shares_credentials_with`).
Never a ghost-book provider: a wide option book is normal and is traded on its sides.
"""

import json
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from smtrading.instruments.models import AssetClass
from smtrading.marketdata.provider import DataProvider
from smtrading.marketdata.providers.alpaca import _dec, _price, _ts
from smtrading.marketdata.registry import register
from smtrading.marketdata.types import Capability, Quote

DATA_URL = "https://data.alpaca.markets"
TRADING_URL = "https://paper-api.alpaca.markets"
DEFAULT_FEED = "indicative"
PAGE_LIMIT = 1000
MAX_PAGES = 10
QUOTE_BATCH = 100
TIMEOUT_S = 20


class OptionsFeedRefused(RuntimeError):
    """The feed asked for is not served by the data plan (OPRA without the agreement)."""


@dataclass(frozen=True)
class ContractRow:
    symbol: str
    underlying: str
    expiry: date
    right: str
    strike: Decimal
    open_interest: int | None
    close_price: Decimal | None
    tradable: bool
    penny: bool
    standard: bool


@dataclass(frozen=True)
class OptionSnapshot:
    symbol: str
    bid: Decimal | None
    ask: Decimal | None
    last: Decimal | None
    ts: datetime | None
    iv: Decimal | None
    delta: Decimal | None
    gamma: Decimal | None
    theta: Decimal | None
    vega: Decimal | None
    rho: Decimal | None
    feed: str


@register
class AlpacaOptionsProvider(DataProvider):
    name = "alpaca_options"
    capabilities = frozenset({Capability.quote})
    asset_classes = frozenset({AssetClass.us_option})
    requires_key = False  # the keys of the `alpaca` connector unless set here
    config_fields = ()
    optional_config_fields = ("feed", "key_id", "secret_key")
    default_rate_limit_per_min = 30
    shares_credentials_with = "alpaca"
    quote_batch_max = QUOTE_BATCH
    # awaited before each request outside the router (options.chain: rate limit and quota)
    before_request = None

    def _default_symbol(self, symbol: str, asset_class: AssetClass) -> str:
        if asset_class == AssetClass.us_option:
            return symbol
        raise self._unsupported(f"symbol {symbol}")

    @property
    def feed(self) -> str:
        return str(self.config.get("feed") or DEFAULT_FEED)

    def _headers(self) -> dict:
        key_id, secret = self.config.get("key_id"), self.config.get("secret_key")
        if not key_id or not secret:
            raise self._unsupported("request without API keys")
        return {"APCA-API-KEY-ID": str(key_id), "APCA-API-SECRET-KEY": str(secret)}

    async def _get(self, url: str, params: dict) -> dict:
        if self.before_request is not None:
            await self.before_request()
        resp = await self.http.get(url, params=params, headers=self._headers(),
                                   timeout=TIMEOUT_S)
        if resp.status_code in (403, 422) and "feed" in params:
            raise OptionsFeedRefused(f"alpaca_options: feed {params['feed']} rifiutato "
                                     f"({resp.status_code}): {resp.text[:200]}")
        if resp.status_code in (401, 403):
            raise RuntimeError("alpaca_options: chiave non valida")
        resp.raise_for_status()
        return json.loads(resp.text, parse_float=Decimal)

    # ------------------------------------------------------------------ quotes

    def quote_cost(self, items: list[tuple[str, str]]) -> int:
        return max(1, 2 * -(-len(items) // QUOTE_BATCH))  # latest quotes + latest trades

    async def get_quotes(self, items: list[tuple[str, str]]) -> dict[str, Quote]:
        out: dict[str, Quote] = {}
        for i in range(0, len(items), QUOTE_BATCH):
            chunk = items[i:i + QUOTE_BATCH]
            params = {"symbols": ",".join(ps for _, ps in chunk), "feed": self.feed}
            quotes = (await self._get(f"{DATA_URL}/v1beta1/options/quotes/latest", params)
                      ).get("quotes") or {}
            trades = (await self._get(f"{DATA_URL}/v1beta1/options/trades/latest", params)
                      ).get("trades") or {}
            for canonical, ps in chunk:
                q, t = quotes.get(ps) or {}, trades.get(ps) or {}
                ts = _ts(q.get("t")) or _ts(t.get("t"))
                if ts is None:
                    continue
                out[canonical] = Quote(symbol=canonical, bid=_price(q.get("bp")),
                                       ask=_price(q.get("ap")), last=_price(t.get("p")),
                                       ts=ts, provider=self.name)
        return out

    async def health_check(self) -> None:
        await self._get(f"{DATA_URL}/v1beta1/options/quotes/latest",
                        {"symbols": "SPY261218C00600000", "feed": self.feed})

    # ------------------------------------------------------------------ chains

    async def _pages(self, url: str, params: dict, key: str) -> list:
        rows: list = []
        token = None
        for _ in range(MAX_PAGES):
            page = dict(params, limit=PAGE_LIMIT, **({"page_token": token} if token else {}))
            body = await self._get(url, page)
            got = body.get(key) or ([] if key == "option_contracts" else {})
            rows.extend(got.items() if isinstance(got, dict) else got)
            token = body.get("next_page_token")
            if not token:
                break
        return rows

    async def list_contracts(self, underlying: str, *, expiry_gte: date, expiry_lte: date,
                             right: str | None = None, strike_gte: Decimal | None = None,
                             strike_lte: Decimal | None = None) -> list[ContractRow]:
        from smtrading.options.contracts import is_standard

        params: dict = {"underlying_symbols": underlying, "expiration_date_gte": str(expiry_gte),
                        "expiration_date_lte": str(expiry_lte), "status": "active"}
        if right:
            params["type"] = right
        if strike_gte is not None:
            params["strike_price_gte"] = str(strike_gte)
        if strike_lte is not None:
            params["strike_price_lte"] = str(strike_lte)
        base = str(self.config.get("trading_base_url") or TRADING_URL).rstrip("/")
        out: list[ContractRow] = []
        for r in await self._pages(f"{base}/v2/options/contracts", params, "option_contracts"):
            try:
                expiry = date.fromisoformat(str(r.get("expiration_date")))
                strike = _dec(r.get("strike_price"))
            except ValueError:
                continue
            if strike is None or r.get("type") not in ("call", "put") or not r.get("symbol"):
                continue
            oi = _dec(r.get("open_interest")) if r.get("open_interest") not in (None, "") else None
            out.append(ContractRow(
                symbol=str(r["symbol"]), underlying=str(r.get("underlying_symbol") or underlying),
                expiry=expiry, right=r["type"], strike=strike,
                open_interest=int(oi) if oi is not None else None,
                close_price=_price(r.get("close_price")), tradable=r.get("tradable") is True,
                penny=r.get("ppind") is True,
                standard=is_standard(r, str(r.get("underlying_symbol") or underlying))))
        return out

    async def chain_snapshots(self, underlying: str, *, expiry: date, right: str | None = None,
                              strike_gte: Decimal | None = None,
                              strike_lte: Decimal | None = None) -> list[OptionSnapshot]:
        params: dict = {"feed": self.feed, "expiration_date": str(expiry)}
        if right:
            params["type"] = right
        if strike_gte is not None:
            params["strike_price_gte"] = str(strike_gte)
        if strike_lte is not None:
            params["strike_price_lte"] = str(strike_lte)
        out: list[OptionSnapshot] = []
        url = f"{DATA_URL}/v1beta1/options/snapshots/{underlying}"
        for symbol, snap in await self._pages(url, params, "snapshots"):
            if not isinstance(snap, dict):
                continue
            q, t = snap.get("latestQuote") or {}, snap.get("latestTrade") or {}
            g = snap.get("greeks") or {}
            out.append(OptionSnapshot(
                symbol=symbol, bid=_price(q.get("bp")), ask=_price(q.get("ap")),
                last=_price(t.get("p")), ts=_ts(q.get("t")) or _ts(t.get("t")),
                iv=_dec(snap.get("impliedVolatility")), delta=_dec(g.get("delta")),
                gamma=_dec(g.get("gamma")), theta=_dec(g.get("theta")),
                vega=_dec(g.get("vega")), rho=_dec(g.get("rho")), feed=self.feed))
        return out
