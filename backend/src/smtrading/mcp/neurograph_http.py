"""The POST to one of Neurograph's «serie» endpoints, shared by get_short_check and get_trend_status.

Same contract as get_forecast, get_bracket_odds and get_market_link: `SMT_NEUROGRAPH_URL` unset, Neurograph unreachable,
a refusal (4xx/5xx) or an answer that is not JSON all answer PROVIDER_UNAVAILABLE.
"""

from typing import Any

import httpx

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.marketdata.types import Bar
from smtrading.mcp.tools_forecast import TIMEOUT_S, neurograph_base


def bars_payload(bars: list[Bar]) -> list[dict]:
    return [{"t": b.ts.isoformat(), "o": float(b.open), "h": float(b.high), "l": float(b.low), "c": float(b.close)}
            for b in bars]


async def post_neurograph(path: str, payload: dict) -> Any:
    base = neurograph_base()
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_S) as client:
            r = await client.post(f"{base.rstrip('/')}/{path}", json=payload)
        r.raise_for_status()
        return r.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE, f"Neurograph did not answer: {type(exc).__name__}") from exc


def unexpected_shape(exc: Exception) -> SMTError:
    return SMTError(ErrorCode.PROVIDER_UNAVAILABLE, f"Neurograph answered in an unexpected shape: {type(exc).__name__}")
