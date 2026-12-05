"""The POST to one of Sestante's «serie» endpoints, shared by get_short_check and get_trend_status.

Same contract as get_forecast, get_bracket_odds and get_market_link: Sestante's address unset or its tools switched off (`neurograph.indirizzo`), Sestante unreachable,
a refusal (4xx/5xx) or an answer that is not JSON all answer PROVIDER_UNAVAILABLE.
"""

from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.marketdata.types import Bar
from smtrading.mcp.tools_forecast import neurograph_base, sestante_headers


def bars_payload(bars: list[Bar]) -> list[dict]:
    return [{"t": b.ts.isoformat(), "o": float(b.open), "h": float(b.high), "l": float(b.low), "c": float(b.close)}
            for b in bars]


async def post_neurograph(session: AsyncSession, path: str, payload: dict) -> Any:
    ng = await neurograph_base(session)
    try:
        async with httpx.AsyncClient(timeout=ng.timeout_strumenti) as client:
            r = await client.post(f"{ng.serie.rstrip('/')}/{path}", json=payload, headers=sestante_headers())
        r.raise_for_status()
        return r.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE, f"Sestante did not answer: {type(exc).__name__}") from exc


def unexpected_shape(exc: Exception) -> SMTError:
    return SMTError(ErrorCode.PROVIDER_UNAVAILABLE, f"Sestante answered in an unexpected shape: {type(exc).__name__}")
