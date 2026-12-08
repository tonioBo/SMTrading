from collections.abc import AsyncIterator
from datetime import date, datetime
from decimal import Decimal
from typing import ClassVar

import httpx

from smtrading.instruments.models import AssetClass
from smtrading.marketdata.types import (
    Bar,
    CalendarEvent,
    Capability,
    DayChange,
    ExtendedQuote,
    Fundamentals,
    InstrumentHit,
    NewsItem,
    Quote,
    ScreenFilter,
    Timeframe,
)


class ProviderUnsupported(Exception):
    """The provider does not support the capability or the symbol."""


class StreamRefused(ConnectionError):
    """The provider refused the stream for a while (e.g. Alpaca's 406 «connection limit
    exceeded»): the stream manager waits `retry_after_s` before reconnecting, polling
    meanwhile, instead of its short exponential backoff."""

    def __init__(self, message: str, *, retry_after_s: float) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s


class StreamSymbolLimit(ConnectionError):
    """The provider refused the stream's symbol set as too large (e.g. Alpaca's 405
    «symbol limit exceeded»): the stream manager restarts it with fewer symbols."""


class DataProvider:
    name: ClassVar[str] = ""
    # most symbols one stream may carry (None: no known limit); the stream manager streams
    # the most important tracked symbols up to it and polls the others
    stream_symbol_limit: ClassVar[int | None] = None
    # subscriptions one stream may hold (None: `stream_symbol_limit`, one per symbol), what a
    # symbol costs (e.g. Alpaca: quotes + trades = 2) and what its 1-minute bars add on top;
    # the stream manager picks symbols, then bars, so the total stays within the budget
    stream_subscription_limit: ClassVar[int | None] = None
    stream_subscriptions_per_symbol: ClassVar[int] = 1
    stream_subscriptions_per_bar: ClassVar[int] = 0

    @classmethod
    def stream_budget(cls) -> int | None:
        """Subscriptions one stream may hold: the declared budget, else the symbol cap
        priced at one subscription a symbol, else None (no known limit)."""
        if cls.stream_subscription_limit is not None:
            return cls.stream_subscription_limit
        if cls.stream_symbol_limit is not None:
            return cls.stream_symbol_limit * cls.stream_subscriptions_per_symbol
        return None
    # can carry 1-minute bars on the quote stream (`stream(items, bars=...)`, StreamBar)
    supports_stream_bars: ClassVar[bool] = False
    capabilities: ClassVar[frozenset[Capability]] = frozenset()
    asset_classes: ClassVar[frozenset[AssetClass]] = frozenset()
    requires_key: ClassVar[bool] = False
    # config fields the portal shows even when empty and the connector test requires
    # (none declared: `requires_key` stands for one `api_key`)
    config_fields: ClassVar[tuple[str, ...]] = ()
    # further config fields the portal shows even when empty, never required
    optional_config_fields: ClassVar[tuple[str, ...]] = ()
    default_rate_limit_per_min: ClassVar[int] = 60
    # another connector whose API keys this one uses when it has none of its own
    # (`alpaca_options` and `alpaca`: the same Alpaca account)
    shares_credentials_with: ClassVar[str | None] = None
    # the provider's own allowance beyond the minute (marketdata.quota): None = none known
    default_hourly_budget: ClassVar[int | None] = None
    default_daily_budget: ClassVar[int | None] = None
    # news tagged with bare tickers from any exchange (no listing check on the provider's
    # side): the router keeps an item for a symbol only when its text names the instrument
    news_tags_unverified: ClassVar[bool] = False

    def __init__(self, config: dict, http: httpx.AsyncClient):
        self.config = config
        self.http = http

    def _unsupported(self, what: str) -> ProviderUnsupported:
        return ProviderUnsupported(f"{self.name or type(self).__name__}: {what} not supported")

    def map_symbol(self, symbol: str, asset_class: AssetClass, override: str | None) -> str:
        if override:
            return override
        return self._default_symbol(symbol, asset_class)

    def _default_symbol(self, symbol: str, asset_class: AssetClass) -> str:
        raise self._unsupported(f"symbol {symbol}")

    async def get_quotes(self, items: list[tuple[str, str]]) -> dict[str, Quote]:
        raise self._unsupported("quote")

    # symbols one get_quotes call serves for a fixed price (quote_cost): the poller sends a
    # class's due symbols in chunks this big when this provider comes first (0: the
    # poller's own small chunks, the call costing a token per symbol)
    quote_batch_max: ClassVar[int] = 0

    def quote_cost(self, items: list[tuple[str, str]]) -> int:
        """Rate-limit tokens of one get_quotes call: by default one per symbol (one request
        each); a provider with a multi-symbol endpoint counts its HTTP requests."""
        return len(items)

    # batch day changes (router.get_day_changes): at most `day_change_chunk` items per
    # call, each call costing `day_change_cost` rate-limit tokens (one HTTP request)
    day_change_chunk: ClassVar[int] = 0
    day_change_cost: ClassVar[int] = 1

    async def get_day_changes(self, items: list[tuple[str, str]]) -> dict[str, DayChange]:
        """{canonical: DayChange} for the items it knows (absent ones are left out)."""
        raise self._unsupported("day changes")

    async def get_extended(self, symbol: str, provider_symbol: str) -> ExtendedQuote | None:
        """US equities only: the latest pre-market / after-hours price (information only:
        orders, stops and valuation use the regular session), None when there is none."""
        raise self._unsupported("extended hours")

    async def get_bars(
        self, symbol: str, provider_symbol: str, timeframe: Timeframe, start: datetime, end: datetime
    ) -> list[Bar]:
        raise self._unsupported("bars")

    # the bars of many symbols in one request (router.history_bars_many, the price history's
    # evening refresh and daily backfill): at most `bars_batch` items (0: not supported)
    bars_batch: ClassVar[int] = 0

    async def get_bars_many(
        self, items: list[tuple[str, str]], timeframe: Timeframe, start: datetime, end: datetime
    ) -> dict[str, list[Bar]]:
        """{canonical: bars} of (canonical, provider symbol) items, one request (its pages); a
        symbol without bars is absent."""
        raise self._unsupported("bars of many symbols")

    async def get_news(self, symbols: list[tuple[str, str]], limit: int) -> list[NewsItem]:
        raise self._unsupported("news")

    async def get_fundamentals(self, symbol: str, provider_symbol: str) -> Fundamentals:
        raise self._unsupported("fundamentals")

    async def get_calendar(
        self, symbols: list[tuple[str, str]], start: date, end: date
    ) -> list[CalendarEvent]:
        raise self._unsupported("calendar")

    async def get_fx_rate(self, base: str, quote: str) -> Decimal:
        raise self._unsupported("fx")

    async def get_fx_rate_on(self, base: str, quote: str, day: date) -> Decimal:
        """The reference rate of `day` (a closed day: the last one published up to it)."""
        raise self._unsupported("dated fx")

    async def search(self, query: str, limit: int) -> list[InstrumentHit]:
        raise self._unsupported("search")

    async def screen(self, f: ScreenFilter) -> list[dict]:
        raise self._unsupported("screener")

    async def stream(
        self, items: list[tuple[str, str]], *, bars: frozenset[str] = frozenset()
    ) -> AsyncIterator[Quote]:
        """Quotes of `items` ((canonical, provider symbol)); with `supports_stream_bars`,
        also StreamBar for the provider symbols in `bars` (others ignore it)."""
        raise self._unsupported("stream")
        yield  # pragma: no cover - makes this an async generator

    async def health_check(self) -> None:
        raise self._unsupported("health_check")
