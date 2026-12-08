"""Option contract instruments, created on demand (spec opzioni §3): never the whole list
(hundreds of thousands of contracts), only a contract an order, a position or a request
needs. Only with the options system switch on: off, no Alpaca call, no `us_option`
instrument created.

The contract data comes from Alpaca's trading API (`GET /v2/options/contracts/{symbol}`,
`show_deliverables`), with the keys of the `alpaca_options` connector (the same as the
`alpaca` connector's) on the paper trading host: a read-only GET.
"""

import logging
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

import httpx
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.instruments.models import AssetClass, Instrument, InstrumentSource
from smtrading.options.models import OptionContract
from smtrading.options.occ import OPTION_MULTIPLIER, option_name, parse_occ
from smtrading.options.switch import OFF_REASON, options_switch

log = logging.getLogger(__name__)

PAPER_TRADING_URL = "https://paper-api.alpaca.markets"
TIMEOUT_S = 15


class ContractsClient(Protocol):
    async def get_contract(self, symbol: str) -> dict | None: ...


class AlpacaContractsClient:
    """Alpaca's options contracts endpoint (trading API, read only)."""

    def __init__(self, http: httpx.AsyncClient, *, key_id: str, secret_key: str,
                 base_url: str = PAPER_TRADING_URL) -> None:
        self.http, self.base_url = http, base_url.rstrip("/")
        self._headers = {"APCA-API-KEY-ID": key_id, "APCA-API-SECRET-KEY": secret_key}

    async def get(self, path: str, params: dict | None = None) -> httpx.Response:
        try:
            return await self.http.get(f"{self.base_url}{path}", params=params or {},
                                       headers=self._headers, timeout=TIMEOUT_S)
        except httpx.HTTPError as e:
            raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE,
                           f"alpaca: contratti delle opzioni non raggiungibili ({type(e).__name__})",
                           {"provider": "alpaca_options"}) from None

    async def get_contract(self, symbol: str) -> dict | None:
        """The contract, or None when Alpaca does not know it (404)."""
        resp = await self.get(f"/v2/options/contracts/{symbol}", {"show_deliverables": "true"})
        if resp.status_code == 404:
            return None
        if resp.status_code != 200:
            raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE,
                           f"alpaca: contratto {symbol} non letto (HTTP {resp.status_code})",
                           {"provider": "alpaca_options", "status": resp.status_code})
        body = resp.json()
        return body if isinstance(body, dict) else None


def _dec(value: Any) -> Decimal | None:
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


def _int(value: Any) -> int | None:
    d = _dec(value) if value not in (None, "") else None
    return int(d) if d is not None else None


def _date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)) if value else None
    except ValueError:
        return None


def is_standard(data: dict, underlying: str) -> bool:
    """One contract delivers exactly 100 shares of the underlying, multiplier and size 100;
    anything else is an adjusted contract (after a split or a merger)."""
    if _int(data.get("multiplier")) != OPTION_MULTIPLIER:
        return False
    if data.get("size") is not None and _int(data.get("size")) != OPTION_MULTIPLIER:
        return False
    deliverables = data.get("deliverables")
    if deliverables is None:  # not asked for: the multiplier decides
        return True
    if not isinstance(deliverables, list) or len(deliverables) != 1:
        return False
    d = deliverables[0] if isinstance(deliverables[0], dict) else {}
    return (str(d.get("type", "")).lower() == "equity" and d.get("symbol") == underlying
            and _dec(d.get("amount")) == OPTION_MULTIPLIER)


def _contract_values(data: dict, underlying: str) -> dict:
    return {
        "standard": is_standard(data, underlying),
        "penny": data.get("ppind") is True,
        "tradable": data.get("tradable") is True and data.get("status", "active") == "active",
        "open_interest": _int(data.get("open_interest")),
        "oi_date": _date(data.get("open_interest_date")),
        "broker_id": str(data["id"])[:64] if data.get("id") else None,
        "style": str(data.get("style") or "american")[:8],
        "multiplier": _int(data.get("multiplier")) or OPTION_MULTIPLIER,
        "updated_at": datetime.now(UTC),
    }


async def _require_on(session: AsyncSession, symbol: str) -> None:
    if not (await options_switch(session)).on:
        raise SMTError(ErrorCode.OPTIONS_DISABLED, OFF_REASON, {"symbol": symbol})


async def ensure_contract(session: AsyncSession, client: ContractsClient,
                          symbol: str) -> Instrument:
    """The option instrument for `symbol` (OCC), created with its `option_contracts` row
    from Alpaca's contract when missing. Refuses (no call) with the switch off, a malformed
    symbol, a contract Alpaca does not know, an underlying not in the catalog or not a US
    stock/ETF. Does not commit."""
    o = parse_occ(symbol)
    canonical = symbol.strip().upper()
    await _require_on(session, canonical)
    existing = await session.get(Instrument, canonical)
    if existing is not None and await session.get(OptionContract, canonical) is not None:
        return existing
    data = await client.get_contract(canonical)
    if data is None:
        raise SMTError(ErrorCode.SYMBOL_NOT_FOUND, f"contratto di opzione {canonical} sconosciuto",
                       {"symbol": canonical})
    underlying_symbol = str(data.get("underlying_symbol") or "").upper()
    underlying = await session.get(Instrument, underlying_symbol) if underlying_symbol else None
    if underlying is None:
        raise SMTError(ErrorCode.SYMBOL_NOT_FOUND,
                       f"sottostante {underlying_symbol or '?'} non in catalogo",
                       {"symbol": canonical, "underlying": underlying_symbol})
    if underlying.asset_class != AssetClass.us_equity:
        raise SMTError(ErrorCode.SYMBOL_NOT_ALLOWED,
                       "opzioni solo su azioni ed ETF USA",
                       {"symbol": canonical, "underlying": underlying_symbol})
    if existing is None:
        await session.execute(insert(Instrument).values(
            symbol=canonical, name=option_name(o, underlying_symbol)[:256],
            asset_class=AssetClass.us_option, market=underlying.market, currency="USD",
            lot_size=Decimal(OPTION_MULTIPLIER), tick_size=Decimal("0.01"), shortable=False,
            active=True, provider_symbols={}, source=InstrumentSource.auto,
            added_by="options",
        ).on_conflict_do_nothing(index_elements=["symbol"]))
    await session.execute(insert(OptionContract).values(
        symbol=canonical, underlying=underlying_symbol, root=o.root, expiry=o.expiry,
        strike=o.strike, right=o.right, **_contract_values(data, underlying_symbol),
    ).on_conflict_do_nothing(index_elements=["symbol"]))
    await session.flush()
    return await session.get(Instrument, canonical, populate_existing=True)


async def refresh_contracts(session: AsyncSession, client: ContractsClient,
                            symbols: list[str], *, today: date) -> int:
    """Daily: `standard`, `tradable` and open interest from Alpaca; a contract past its
    expiry is deactivated without a call. Returns the rows updated. Does not commit."""
    n = 0
    for symbol in symbols:
        contract = await session.get(OptionContract, symbol)
        if contract is None:
            continue
        if contract.expiry < today:
            inst = await session.get(Instrument, symbol)
            if inst is not None and inst.active:
                inst.active = False
                n += 1
            continue
        try:
            data = await client.get_contract(symbol)
        except SMTError as e:
            log.warning("option contract %s not refreshed: %s", symbol, e.message)
            continue
        if data is None:
            continue
        for key, value in _contract_values(data, contract.underlying).items():
            setattr(contract, key, value)
        n += 1
    await session.flush()
    return n


async def connector_keys(session: AsyncSession) -> dict:
    """The `alpaca_options` connector's config, its keys taken from the `alpaca` connector
    when it has none of its own (spec opzioni §2: the same keys)."""
    from smtrading.connectors.service import get_connector_config

    config = dict(await get_connector_config(session, "alpaca_options"))
    if not (config.get("key_id") and config.get("secret_key")):
        shared = await get_connector_config(session, "alpaca")
        config["key_id"], config["secret_key"] = shared.get("key_id"), shared.get("secret_key")
    return config


async def contracts_client(session: AsyncSession, http: httpx.AsyncClient) -> AlpacaContractsClient:
    """A contracts client with the connector's keys; refused with the switch off."""
    await _require_on(session, "")
    config = await connector_keys(session)
    if not config.get("key_id") or not config.get("secret_key"):
        raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE,
                       "alpaca_options: chiavi di Alpaca non configurate",
                       {"provider": "alpaca_options"})
    return AlpacaContractsClient(http, key_id=str(config["key_id"]),
                                 secret_key=str(config["secret_key"]),
                                 base_url=str(config.get("trading_base_url") or PAPER_TRADING_URL))


REFRESH_JOB = "option contracts refresh"


async def run_contracts_refresh(session: AsyncSession, http: httpx.AsyncClient, day: date) -> int:
    """The scheduler's daily job: `refresh_contracts` of every active contract instrument,
    the day marked done in job_runs, committed. With the system switch off: no call, the
    day marked done (nothing to refresh until options are on)."""
    from sqlalchemy import select
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    from smtrading.risk.models import JobRun

    n = 0
    if (await options_switch(session)).on:
        symbols = list(await session.scalars(
            select(OptionContract.symbol).join(Instrument, Instrument.symbol == OptionContract.symbol)
            .where(Instrument.active.is_(True)).order_by(OptionContract.symbol)))
        if symbols:
            n = await refresh_contracts(session, await contracts_client(session, http), symbols,
                                        today=day)
    await session.execute(pg_insert(JobRun).values(job=REFRESH_JOB, key=day.isoformat())
                          .on_conflict_do_nothing())
    await session.commit()
    return n
