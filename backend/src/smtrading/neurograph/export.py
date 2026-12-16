"""The rows of the nightly export to Sestante (schema v1, Italian field names as agreed
with Sestante, plus `decisione` on the orders).

One file per type and Rome day: `decisioni` (decisions registered that day), `ordini`
(orders created that day, with their state at export time), `esecuzioni` (fills of that
day). Only the exported portfolios (`neurograph_portfolio_ids`: the campaign's, plus those
outside the totals flagged `neurograph_export`; hidden test and archived portfolios left
out); every row says its `ambito`: «reale» (a portfolio on a real-money link, `LIVE_KINDS`: REA, RIT; Matteo
15/12, Sestante posta 52), «campagna» (counted in the totals), «prova_intraday» (flagged, outside the totals) or
«gemello_senza_agenti» (a twin, `portfolios.twin_of_id`: the rules alone, no agent; `smtrading.twins`). A decision
without a portfolio (a general one) is kept only from an agent linked to an exported portfolio («campagna» if one of
them is in the totals, else «reale» if one of them is on a real-money link). No secret and no Telegram text; amounts
as decimal strings, times ISO 8601 UTC.
"""

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Literal
from zoneinfo import ZoneInfo

from sqlalchemy import String, and_, cast, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from smtrading.activity.models import Decision
from smtrading.agents.models import Agent, AgentPortfolio
from smtrading.brokers.live import LIVE_KINDS
from smtrading.brokers.models import BrokerLink
from smtrading.common.money import decimal_to_str
from smtrading.engine.models import Fill, Order
from smtrading.portfolios.models import (
    Portfolio,
    neurograph_portfolio_ids,
    real_money_portfolio_ids,
    total_portfolio_ids,
)

Kind = Literal["decisioni", "ordini", "esecuzioni", "giri"]
KINDS: tuple[Kind, ...] = ("decisioni", "ordini", "esecuzioni")
# E19 «giri semplici» (owner 16/12/2026): the Risk Manager's and the Portfolio Manager's controlled
# runs, started / skipped per agent and Rome day (`giri.vista.counts`); a new type, sent only with
# its switch on (`sender.GIRI_SETTING`: Sestante switches the type on at its end first)
GIRI: Kind = "giri"
SCHEMA = 1
ROME = "Europe/Rome"  # the day of a file is the Rome day (contract with Sestante)
AUTO_PREFIX = "smt-auto"  # client_order_id of an automatic rule's orders
SIMULATED = "simulato"
ORIGIN_AUTO = "regola automatica"
ORIGIN_SYSTEM = "sistema"
ORIGIN_ADMIN = "amministratore"
ORIGIN_AGENT = "agente"  # an agent's order whose agent is not found
ORIGIN_TWIN = "gemello"  # a twin's order (`smtrading.twins`: the approved rules, no agent)
CAMPAIGN, INTRADAY_TEST, TWIN, REAL = "campagna", "prova_intraday", "gemello_senza_agenti", "reale"


def _scope(in_totals: bool | None, twin_of: Any = None, link_kind: str | None = None) -> str:
    """The `ambito` of a row: a twin first, then a real-money portfolio (`link_kind`, the kind of the portfolio's
    broker link, in LIVE_KINDS), then the totals."""
    if twin_of is not None:
        return TWIN
    if link_kind in LIVE_KINDS:
        return REAL
    return CAMPAIGN if in_totals else INTRADAY_TEST


_Original = aliased(Portfolio)  # a twin's original (`gemello_di`)
_PLink = aliased(BrokerLink)  # the portfolio's own broker link (real money or not)


def _agent_linked(ids) -> Any:
    return exists().where(AgentPortfolio.agent_id == Decision.agent_id,
                          AgentPortfolio.portfolio_id.in_(ids))


def day_bounds(day: date, tz: str | None = None) -> tuple[datetime, datetime]:
    """[start, end) of the Rome day `day` (or of `tz`), in UTC."""
    zone = ZoneInfo(tz or ROME)
    start = datetime.combine(day, time(0), zone)
    end = datetime.combine(day + timedelta(days=1), time(0), zone)
    return start.astimezone(UTC), end.astimezone(UTC)


def _ts(v: datetime | None) -> str | None:
    return v.astimezone(UTC).isoformat() if v is not None else None


def _num(v: Decimal | None) -> str | None:
    return decimal_to_str(v) if v is not None else None


def _str(v: Any) -> str | None:
    return str(v) if v is not None else None


def _val(v: Any) -> Any:
    return getattr(v, "value", v)


def _expected(e: dict | None) -> dict | None:
    if not isinstance(e, dict):
        return None
    return {"rendimento_pct": e.get("return_pct"), "orizzonte_giorni": e.get("horizon_days")}


def _portfolio(code: str | None, name: str | None) -> str | None:
    return code or name


async def _decisions(session: AsyncSession, start: datetime, end: datetime) -> list[dict]:
    general_campaign = _agent_linked(total_portfolio_ids()).label("general_campaign")
    exported_real = real_money_portfolio_ids().where(Portfolio.id.in_(neurograph_portfolio_ids()))
    general_real = _agent_linked(exported_real).label("general_real")
    q = (select(Decision, Agent.name, Portfolio.code, Portfolio.name.label("pname"),
                Portfolio.in_totals, general_campaign, Portfolio.twin_of_id,
                _Original.code.label("ocode"), _Original.name.label("oname"), _PLink.kind, general_real)
         .join(Agent, Agent.id == Decision.agent_id)
         .outerjoin(Portfolio, Portfolio.id == Decision.portfolio_id)
         .outerjoin(_Original, _Original.id == Portfolio.twin_of_id)
         .outerjoin(_PLink, _PLink.id == Portfolio.broker_link_id)
         .where(Decision.created_at >= start, Decision.created_at < end,
                or_(and_(Decision.portfolio_id.is_(None),
                         _agent_linked(neurograph_portfolio_ids())),
                    Decision.portfolio_id.in_(neurograph_portfolio_ids())))
         .order_by(Decision.created_at, Decision.id))
    out = []
    for d, agent, code, pname, in_totals, general, twin_of, ocode, oname, link_kind, general_real in (
            await session.execute(q)).all():
        if d.portfolio_id is None:  # a general decision: «campagna» first, then «reale»
            scope = CAMPAIGN if general else REAL if general_real else INTRADAY_TEST
        else:
            scope = _scope(in_totals, twin_of, link_kind)
        out.append({
            "schema": SCHEMA,
            "ambito": scope,
            "gemello_di": _portfolio(ocode, oname) if twin_of else None,
            "id": d.id, "ts": _ts(d.created_at), "agente": agent,
            "portafoglio": _portfolio(code, pname) if d.portfolio_id else None,
            "tipo": d.kind, "sintesi": d.summary, "dettagli": d.details,
            "simboli": d.symbols, "esito": d.outcome, "motivo": d.reason,
            "fiducia": d.confidence, "risultato_atteso": _expected(d.expected),
        })
    return out


def _origin(o: Order, agent: str | None) -> str:
    if o.auto_rule_id is not None or (o.client_order_id or "").startswith(AUTO_PREFIX):
        return ORIGIN_AUTO
    if o.source == "agent":
        return agent or ORIGIN_AGENT
    if o.source == ORIGIN_TWIN:
        return ORIGIN_TWIN
    return ORIGIN_ADMIN if o.source == "admin" else ORIGIN_SYSTEM


def _day_orders(start: datetime, end: datetime):
    return (Order.created_at >= start, Order.created_at < end,
            Order.portfolio_id.in_(neurograph_portfolio_ids()))


async def _orders(session: AsyncSession, start: datetime, end: datetime) -> list[dict]:
    q = (select(Order, Portfolio.code, Portfolio.name, Portfolio.in_totals, BrokerLink.kind,
                Agent.name, Portfolio.twin_of_id, _Original.code, _Original.name, _PLink.kind)
         .join(Portfolio, Portfolio.id == Order.portfolio_id)
         .outerjoin(_Original, _Original.id == Portfolio.twin_of_id)
         .outerjoin(_PLink, _PLink.id == Portfolio.broker_link_id)
         .outerjoin(BrokerLink, BrokerLink.id == Order.broker_link_id)
         .outerjoin(Agent, cast(Agent.id, String) == Order.agent_id)
         .where(*_day_orders(start, end))
         .order_by(Order.created_at, Order.id))
    out = []
    for o, code, pname, in_totals, link_kind, agent, twin_of, ocode, oname, plink_kind in (
            await session.execute(q)).all():
        out.append({
            "schema": SCHEMA, "ambito": _scope(in_totals, twin_of, plink_kind),
            "gemello_di": _portfolio(ocode, oname) if twin_of else None, "id": str(o.id), "ts": _ts(o.created_at),
            "aggiornato": _ts(o.updated_at), "portafoglio": _portfolio(code, pname),
            "broker": link_kind or SIMULATED, "origine": _origin(o, agent),
            "simbolo": o.symbol, "lato": _val(o.side), "tipo": _val(o.type),
            "durata": _val(o.tif), "quantita": _num(o.qty), "controvalore": _num(o.notional),
            "prezzo_limite": _num(o.limit_price), "prezzo_stop": _num(o.stop_price),
            "ruolo": o.role, "padre": _str(o.parent_id), "gruppo_oco": _str(o.oco_group_id),
            "stato": _val(o.status), "codice_rifiuto": o.reject_code,
            "inviato_al_broker": _ts(o.broker_sent_at), "giornata": bool(o.day_trade),
            "decisione": o.decision_id,
        })
    return out


async def _fills(session: AsyncSession, start: datetime, end: datetime) -> list[dict]:
    q = (select(Fill, Portfolio.code, Portfolio.name, Portfolio.in_totals,
                Portfolio.twin_of_id, _Original.code, _Original.name, _PLink.kind)
         .join(Portfolio, Portfolio.id == Fill.portfolio_id)
         .outerjoin(_Original, _Original.id == Portfolio.twin_of_id)
         .outerjoin(_PLink, _PLink.id == Portfolio.broker_link_id)
         .where(Fill.created_at >= start, Fill.created_at < end,
                Fill.portfolio_id.in_(neurograph_portfolio_ids()))
         .order_by(Fill.created_at, Fill.id))
    out = []
    for f, code, pname, in_totals, twin_of, ocode, oname, link_kind in (
            await session.execute(q)).all():
        out.append({
            "schema": SCHEMA, "ambito": _scope(in_totals, twin_of, link_kind),
            "gemello_di": _portfolio(ocode, oname) if twin_of else None, "id": str(f.id), "ordine": str(f.order_id), "ts": _ts(f.created_at),
            "portafoglio": _portfolio(code, pname), "simbolo": f.symbol, "lato": _val(f.side),
            "quantita": _num(f.qty), "prezzo": _num(f.price), "bid": _num(f.quote_bid),
            "ask": _num(f.quote_ask), "ultimo": _num(f.quote_last),
            "ts_quotazione": _ts(f.quote_ts), "commissione": _num(f.fee_amount),
            "valuta_commissione": f.fee_currency,
            "fonte": "broker" if f.source == "broker" else "simulazione",
        })
    return out


async def _giri(session: AsyncSession, start: datetime, end: datetime) -> list[dict]:
    from smtrading.giri import vista

    day = start.astimezone(ZoneInfo(ROME)).date()
    return vista.counts(await vista.load_rows(session, start, end), day)


_BUILDERS = {"decisioni": _decisions, "ordini": _orders, "esecuzioni": _fills, GIRI: _giri}


async def build_rows(session: AsyncSession, kind: Kind, day: date, *,
                     tz: str | None = None) -> list[dict]:
    """The rows of file `kind` for the Rome day `day`, oldest first."""
    if kind not in _BUILDERS:
        raise ValueError(f"unknown export type {kind!r}")
    start, end = day_bounds(day, tz)
    return await _BUILDERS[kind](session, start, end)


async def changed_since(session: AsyncSession, kind: Kind, day: date, since: datetime, *,
                        tz: str | None = None) -> bool:
    """Whether file `kind` of `day`, sent at `since`, would now be different: an exported
    order of that day updated after it (orders change state after their day; decisions and
    fills of a day are not updated afterwards)."""
    if kind != "ordini":
        return False
    start, end = day_bounds(day, tz)
    return bool(await session.scalar(
        select(exists().where(*_day_orders(start, end), Order.updated_at > since))))
