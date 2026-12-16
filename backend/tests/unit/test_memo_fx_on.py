"""MemoQuoteSource.get_fx_rate_on (rilettura 15/12 point 1): the dated rate passes through
a per-request memo, once per (pair, day); a source without dated rates is
PROVIDER_UNAVAILABLE, never today's rate."""

from datetime import date
from decimal import Decimal

import pytest

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.engine.quotesource import FakeQuoteSource, MemoQuoteSource


class _Dated(FakeQuoteSource):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    async def get_fx_rate_on(self, base, quote, day):
        self.calls += 1
        return Decimal("0.9") if day == date(2026, 12, 9) else Decimal("0.85")


async def test_dated_rate_is_memoized_per_day():
    inner = _Dated()
    memo = MemoQuoteSource(inner)
    assert await memo.get_fx_rate_on("usd", "eur", date(2026, 12, 9)) == Decimal("0.9")
    assert await memo.get_fx_rate_on("USD", "EUR", date(2026, 12, 9)) == Decimal("0.9")
    assert await memo.get_fx_rate_on("USD", "EUR", date(2026, 12, 10)) == Decimal("0.85")
    assert await memo.get_fx_rate_on("EUR", "EUR", date(2026, 12, 10)) == Decimal(1)
    assert inner.calls == 2


async def test_a_source_without_dated_rates_is_unavailable():
    qs = FakeQuoteSource()
    qs.set_fx("USD", "EUR", Decimal("0.5"))
    with pytest.raises(SMTError) as exc:
        await MemoQuoteSource(qs).get_fx_rate_on("USD", "EUR", date(2026, 12, 9))
    assert exc.value.code == ErrorCode.PROVIDER_UNAVAILABLE
