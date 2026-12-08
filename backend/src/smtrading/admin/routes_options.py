"""The portal's option chain (spec opzioni §11, plan Task 14): expirations and the chain of
one expiry of a US stock or ETF, read through `options.chain` (cache, Alpaca budget).
404 «opzioni non attive» while the options system switch is off (no data asked). Portal
only, never MCP (the agents have get_option_expirations / get_option_chain)."""

from typing import Any, Literal

import httpx
from fastapi import APIRouter, Depends, Query

from smtrading.admin.auth import DbSession, RedisClient, require_user
from smtrading.admin.common import Quotes
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.options import chain as chains
from smtrading.options.switch import OFF_REASON, options_switch

router = APIRouter(prefix="/api/options", tags=["options"], dependencies=[Depends(require_user)])
HTTP_TIMEOUT_S = 15.0


def http_client() -> httpx.AsyncClient:
    """The client of Alpaca's options requests (replaced in tests)."""
    return httpx.AsyncClient(timeout=HTTP_TIMEOUT_S)


async def _require_on(session) -> None:
    if not (await options_switch(session)).on:
        raise SMTError(ErrorCode.NOT_FOUND, OFF_REASON, {})


@router.get("/{underlying}/expirations")
async def get_expirations(underlying: str, session: DbSession, redis: RedisClient,
                          qs: Quotes) -> dict[str, Any]:
    await _require_on(session)
    async with http_client() as http:
        rows = await chains.expirations(chains.ChainCtx(session, redis, http, qs), underlying)
    return {"underlying": underlying.strip().upper(), "expirations": rows}


@router.get("/{underlying}/chain")
async def get_chain(underlying: str, session: DbSession, redis: RedisClient, qs: Quotes,
                    expiry: str = Query(...), right: Literal["call", "put"] | None = None,
                    strikes_around: int = Query(10, ge=1, le=chains.MAX_STRIKES_AROUND),
                    ) -> dict[str, Any]:
    await _require_on(session)
    async with http_client() as http:
        return await chains.chain(chains.ChainCtx(session, redis, http, qs), underlying,
                                  expiry, right, strikes_around)
