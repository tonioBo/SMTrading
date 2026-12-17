"""Manual engine CLI: `python -m smtrading.cli <command> ...` (prints JSON).

    order place --portfolio NAME --symbol S --side buy|sell --qty Q
                [--type market|limit --limit-price P] [--reduce-only]
    close --portfolio NAME --symbol S [--qty Q]   (reduce-only market order)
    orders --portfolio NAME
    positions --portfolio NAME
    valuation --portfolio NAME
    cancel ORDER_ID
    agent list
    agent create NAME [--portfolio Demo --permission read|trade]
    agent rotate NAME        (prints the new token once; the old one stops working)
    agent deactivate NAME
    agent notify NAME on|off (the `notify` permission: send_telegram)
    agent halt-permission NAME on|off (the `halt` permission: set_trading_halt)
    live status              (the real-money links: state, portfolio, last test)
    live disarm NAME [--reason TEXT]
                             («Disattiva denaro reale» from the shell: no TOTP; nothing
                             saves live keys or arms from the CLI)
    names audit              (agent-visible names with simulation words, one line each:
                             `tipo;id;nome attuale;nome proposto`; `—` = rename by hand)
    names fix [--yes]        (without --yes the same list, nothing changes; with --yes
                             the proposed names are applied, audited, `rinominati: K`)
    telegram set --chat-id ID [--token-stdin] [--no-verify] [--enable]
                 (the bot token is read only from stdin, never from argv; verified with
                 getMe/getChat like the admin API; the output never contains it)
    users list               (portal users: role, TOTP, last login, state; no passwords)
    users create EMAIL [--role admin|viewer]
                             (prints the temporary password once; default role viewer;
                             `--role admin` is the way back in when access is lost)
    users set-role EMAIL admin|viewer
    users disable EMAIL | users enable EMAIL
    users reset-password EMAIL   (prints the new temporary password once)
    users reset-totp EMAIL
                             (the same protections as /api/users, «at least one active
                             admin» included; the user's sessions are closed after the
                             commit)
    intraday drill-strategy --portfolio ID|NAME --agent NAME --ref REF --type TYPE
                 --params JSON --timeframe 5m|15m|1h --symbols A,B
                             (the drill strategy of intraday work: an approved strategy
                             decision of the agent named, on a portfolio with mode A on and
                             no agent at all, so no agent ever sees it)
    intraday drill-revoke --portfolio ID|NAME --agent NAME --ref REF [--purge]
                             (adds the «revocata» decision; with --purge deletes instead
                             every decision of that test portfolio)
    autorules purge --portfolio ID|NAME
                             (end of a drill: deletes the automatic rules, their versions
                             and trades of a test portfolio without agents, no active rule
                             and no open trade; the same as DELETE
                             /api/portfolios/{id}/auto-rules, audited)
    lab-setup                (the Laboratorio portfolio of the lab strategies, smtrading.lab.setup)
    lab-guard threshold      (the Sperimentatore's usage guard, smtrading.lab.guard: prints
                             {"threshold": N, "five_hour_threshold": M}, the weekly and
                             the 5-hour usage % over which the nightly research stops; set
                             on the portal by an admin)
    lab-guard report --state JSON
                             (the host guard's report: {week_pct, week_resets_at,
                             five_hour_pct, five_hour_resets_at, fetched_at, state, since,
                             reason, paused_for: week | five_hour}, every field optional; prints the stored report. Run
                             by ~/smtrading-tools/sperimentatore_guard.py through
                             `docker exec -i smtrading-api-1`: no portal session, no key)
    neurograph-export --day AAAA-MM-GG [--type decisioni|ordini|esecuzioni] [--version N]
                             (sends that Rome day to Sestante now, all three types or
                             one, version N (default 1; higher = an explicit correction
                             that replaces the day there); one JSON line per file with
                             its result; exit 1 unless every file is confirmed or without
                             SMT_NEUROGRAPH_EXPORT_KEY. The key is never printed)
    etoro-cash-to-usd --portfolio P --currency EUR --rate R --reason TEXT
                      [--correction USD] [--force] [--apply]
                             (once, for a portfolio linked to an eToro USD account: its
                             cash in --currency becomes USD at --rate (USD per unit, no
                             FX fee) in one FX journal with the reason, as eToro holds
                             it, plus --correction USD deposited (what eToro received
                             and the ledger lacks); the cash-movement watch then takes
                             its reference again silently: smtrading.brokers.account_cash.
                             A rate over 3 % from the current one is refused unless
                             --force. Without --apply a dry run: balances before and
                             after, eToro's last cash, ours after, the difference left;
                             --apply refuses our cash above eToro's beyond the
                             reconciliation's tolerance. Run again it finds nothing to
                             convert (give a correction once). P: id, code or name)
    storico-split-adjust [--apply] [--all] [--symbol S ...] [--limit N]
                             (the daily series stored while Alpaca's bars were raw, a
                             split as a fake jump, taken again split-adjusted:
                             smtrading.storico.adjust. Without --apply a dry run: it
                             asks Alpaca, writes nothing and prints one JSON line per
                             symbol (days that would change) and a summary. --all:
                             every series held by Alpaca alone, not only those with a
                             jump; --symbol: only these. Only the days that change are
                             sent again to Sestante; run again it changes nothing)
    newsllm-valuta (--modello NOME [--modello …] | --tutti) [--n 200] [--gravi 50] [--fino-a ISO]
                             (candidate models of the news classification, among
                             newsllm.client.MODELS, one after the other on the SAME sample:
                             the n newest news already classified by the current version,
                             published before --fino-a (default now), plus up to --gravi
                             older grave ones, read again on the home PC and compared with
                             the stored cards: valid JSON %, agreement on symbol/type/
                             direction/importance/grave, seconds per news item, tokens per
                             second and VRAM when llama-swap tells them, the «grave»
                             disagreements to review. --tutti: every model of the whitelist.
                             Writes NOTHING (read-only session, the model called directly,
                             not through the connector). Prints one JSON line per model as
                             soon as it is done, then {"confronto": [...]}; progress and the
                             comparison table on stderr; exit 1 when a model stopped
                             answering)
    modelli-valuta --elenco | (--uso ID [--uso …] | --tutti-gli-usi)
                   (--modello NOME [--modello …] | --tutti) [--n N] [--fino-a ISO] [--out FILE]
                   [--voce-url URL] [--asr-url URL] [--previsione-url URL] [--simbolo S …]
                   [--stop-dopo K | --senza-stop]
                             (the «banco di prova», smtrading.banco: candidate local models
                             measured on EVERY single-card use (notizie, riassunti,
                             documenti, chat, traduzione, podcast, voce, trascrizione,
                             previsione, visione, simili…), fixed test sets with known
                             answers and deterministic checks, our data frozen by --fino-a.
                             --elenco: the uses, their ideas, kinds and candidate models.
                             --tutti: every candidate of each use's kind; models run one
                             after the other, all their uses each. Writes NOTHING
                             (read-only session, engines called directly). One JSON line
                             per use × model as soon as it is done, then {"banco": report}
                             (also written to --out); the tables with the «consigliato»
                             line on stderr; exit 1 when a model stopped answering).
                             notizie: scored against the hand-labelled gold set
                             (banco/casi/notizie_oro.json, or --oro FILE); --notizie-salvate:
                             the old agreement with the saved cards. Every score has its 95%
                             interval; «consigliato» = the fastest of the models statistically
                             tied with the best. Early stop (default on): after the first
                             --stop-dopo K cases (default 8) of an LLM use × model, a median
                             of cases 2..K above the use's seconds limit (banco/usi.py
                             STOP_SECONDI) or a mean score below 40 stops that pair: stato
                             «fermato» with the reason, never «consigliato»; the run goes on.
                             --senza-stop: every pair to the end.
    modelli-coppie --rapporto R.json --uso podcast|riassunti --fogli F.json --chiave K.json
                   [--seme N] | --chiave K.json --verdetti V.json
                             (blind pairwise judgement of a saved report's outputs, never run by
                             default: sheets with A/B outputs and no model names, the key apart;
                             then the verdicts {id: "A"|"B"|"pari"} counted per model)
    conference-call --simbolo S (--file AUDIO | --audio-url URL | --testo-url URL | --testo-file F)
                    [--periodo 2026-Q3] [--data AAAA-MM-GG]
                             (uso n. 8, smtrading.conferencecall.cli: queues a results call
                             for the summary by the local model; --file is transcribed now
                             by the speech-to-text server. One JSON line; exit 1 on an error)

A temporary password is printed only by `users create` / `users reset-password`, once.
A token is printed only by `agent create` / `agent rotate`, once: it is never stored in
clear. Quotes come from the real MarketDataRouter. Each command runs in one transaction
that is committed, then its Redis effects are dispatched (Ruling R10). On an SMTError the
error is printed as JSON with exit code 1 (`names` prints plain lines); a rejected order
(an error flagged `persisted`) is still committed so it stays stored, anything else is
rolled back. Redis is also read for cached quotes when a provider quote is missing (Ruling
R23).
"""

import argparse
import asyncio
import dataclasses
import json
import re
import sys
import tempfile
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import UUID

import httpx
from redis.asyncio import Redis
from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import smtrading.models  # noqa: F401  (complete mapper registry, e.g. broker_links FK)
from smtrading import smmesh
from smtrading.admin import users
from smtrading.admin.models import ROLE_VIEWER, ROLES
from smtrading.agents import service as agents
from smtrading.agents.models import Agent, AgentPortfolio
from smtrading.banco import coppie as banco_coppie
from smtrading.banco import dati as banco_dati
from smtrading.banco import prove as banco_prove
from smtrading.banco import rapporto as banco_rapporto
from smtrading.banco import usi as banco_usi
from smtrading.banco.motori import Contesto as BancoContesto
from smtrading.common.config import get_settings
from smtrading.common.db import get_sessionmaker
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.common.fingerprints import name_warning
from smtrading.common.logsetup import configure_logging
from smtrading.common.money import decimal_to_str
from smtrading.conferencecall import cli as conference_call_cli
from smtrading.engine.models import OrderSide, OrderType
from smtrading.engine.quotesource import QuoteSource
from smtrading.engine.service import (
    PlaceOrderRequest,
    cancel_order,
    close_position,
    list_orders,
    place_order,
)
from smtrading.events import discard_post_commit, dispatch_post_commit, json_safe
from smtrading.lab import guard as lab_guard
from smtrading.lab.setup import setup_lab
from smtrading.marketdata.router import MarketDataRouter
from smtrading.neurograph.export import KINDS as NEUROGRAPH_KINDS
from smtrading.neurograph.sender import CONFIRMED as NEUROGRAPH_CONFIRMED
from smtrading.neurograph.sender import send_day as neurograph_send_day
from smtrading.newsllm import regista as newsllm_regista
from smtrading.newsllm import settings as newsllm_settings
from smtrading.newsllm import valuta as newsllm_valuta
from smtrading.newsllm.client import MODELS as LLM_MODELS
from smtrading.portfolios.models import Portfolio, PortfolioStatus
from smtrading.positions.service import get_positions
from smtrading.risk.models import RiskProfile
from smtrading.storico.adjust import split_adjust
from smtrading.telegram.settings import apply_config
from smtrading.valuation.service import value_portfolio

SOURCE = "admin"
SOURCE_CLI = "cli"
_ORDER_TYPES = (OrderType.market.value, OrderType.limit.value)
LIVE_DISARM_REASON = "disattivato da riga di comando"
NO_LIVE_LINKS = "nessun collegamento live"
NAME_BY_HAND = "—"
ARCHIVED_PORTFOLIO_NAME = "Portafoglio archiviato {}"
ARCHIVED_AGENT_NAME = "Agente archiviato {}"


def _decimal(text: str) -> Decimal:
    try:
        return Decimal(text)
    except InvalidOperation:
        raise argparse.ArgumentTypeError(f"invalid decimal: {text!r}") from None


def _day(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid day (AAAA-MM-GG): {text!r}") from None


def _rate(text: str) -> Decimal:
    try:
        v = Decimal(text.strip().replace(",", "."))
    except (InvalidOperation, ValueError):
        v = Decimal(0)
    if not v.is_finite() or v <= 0:
        raise argparse.ArgumentTypeError(f"invalid rate (a positive number): {text!r}")
    return v


def _version(text: str) -> int:
    try:
        v = int(text)
    except ValueError:
        v = 0
    if v < 1:
        raise argparse.ArgumentTypeError(f"invalid version (1 or more): {text!r}")
    return v


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="smtrading.cli")
    sub = parser.add_subparsers(dest="command", required=True)

    order = sub.add_parser("order", help="order commands")
    order_sub = order.add_subparsers(dest="order_command", required=True)
    place = order_sub.add_parser("place", help="place an order")
    place.add_argument("--portfolio", required=True)
    place.add_argument("--symbol", required=True)
    place.add_argument("--side", required=True, choices=[s.value for s in OrderSide])
    place.add_argument("--qty", required=True, type=_decimal)
    place.add_argument("--type", default=OrderType.market.value, choices=_ORDER_TYPES)
    place.add_argument("--limit-price", type=_decimal)
    place.add_argument("--reduce-only", action="store_true",
                       help="clamp to the position at fill; canceled if nothing to reduce")

    close = sub.add_parser("close", help="close a position (reduce-only market order)")
    close.add_argument("--portfolio", required=True)
    close.add_argument("--symbol", required=True)
    close.add_argument("--qty", type=_decimal, help="part of the position (default: all)")

    for name, help in (
        ("orders", "orders, newest first"), ("positions", "open positions"),
        ("valuation", "portfolio valuation (EUR)"),
    ):
        sub.add_parser(name, help=help).add_argument("--portfolio", required=True)
    cancel = sub.add_parser("cancel", help="cancel an open order")
    cancel.add_argument("order_id", type=UUID)

    agent = sub.add_parser("agent", help="MCP agents and their tokens")
    agent_sub = agent.add_subparsers(dest="agent_command", required=True)
    agent_sub.add_parser("list", help="agents with their portfolios (no tokens)")
    create = agent_sub.add_parser("create", help="create an agent; prints its token once")
    create.add_argument("name")
    create.add_argument("--portfolio", help="portfolio to assign (by name)")
    create.add_argument("--permission", choices=["read", "trade"], default="read")
    for name, help in (
        ("rotate", "issue a new token (printed once); the old one stops working"),
        ("deactivate", "disable an agent: its token stops working"),
    ):
        agent_sub.add_parser(name, help=help).add_argument("name")
    notify = agent_sub.add_parser("notify", help="grant/revoke the notify permission")
    notify.add_argument("name")
    notify.add_argument("state", choices=["on", "off"])
    halt = agent_sub.add_parser("halt-permission", help="grant/revoke the halt permission")
    halt.add_argument("name")
    halt.add_argument("state", choices=["on", "off"])

    live = sub.add_parser("live", help="real-money links (emergency disarm, status)")
    live_sub = live.add_subparsers(dest="live_command", required=True)
    live_sub.add_parser("status", help="the real-money links and their state")
    disarm = live_sub.add_parser("disarm", help="disarm a real-money link (no TOTP)")
    disarm.add_argument("name")
    disarm.add_argument("--reason", default=LIVE_DISARM_REASON)

    names = sub.add_parser("names", help="agent-visible names with simulation words")
    names_sub = names.add_subparsers(dest="names_command", required=True)
    names_sub.add_parser("audit", help="list them with the proposed neutral names")
    fix = names_sub.add_parser("fix", help="apply the proposed names (only with --yes)")
    fix.add_argument("--yes", action="store_true", help="apply (default: only list)")

    telegram = sub.add_parser("telegram", help="Telegram notifications")
    telegram_sub = telegram.add_subparsers(dest="telegram_command", required=True)
    tg_set = telegram_sub.add_parser("set", help="set the group (and the bot token from stdin)")
    tg_set.add_argument("--chat-id", required=True)
    tg_set.add_argument("--token-stdin", action="store_true",
                        help="read the bot token from stdin (never pass it as an argument)")
    tg_set.add_argument("--no-verify", action="store_true",
                        help="skip the getMe/getChat check with Telegram")
    tg_set.add_argument("--enable", action="store_true", help="also enable the notifications")

    users_p = sub.add_parser("users", help="portal users (emergency recovery)")
    users_sub = users_p.add_subparsers(dest="users_command", required=True)
    users_sub.add_parser("list", help="portal users (no passwords)")
    u_create = users_sub.add_parser("create", help="create a user; prints its temporary password once")
    u_create.add_argument("email")
    u_create.add_argument("--role", choices=ROLES, default=ROLE_VIEWER)
    u_role = users_sub.add_parser("set-role", help="change a user's role")
    u_role.add_argument("email")
    u_role.add_argument("role", choices=ROLES)
    users_sub.add_parser("disable", help="disable a user (sessions closed)").add_argument("email")
    users_sub.add_parser("enable", help="reactivate a disabled user").add_argument("email")
    users_sub.add_parser(
        "reset-totp", help="turn the user's TOTP off (sessions closed)"
    ).add_argument("email")
    users_sub.add_parser(
        "reset-password", help="new temporary password, printed once (sessions closed)"
    ).add_argument("email")
    intraday = sub.add_parser("intraday", help="intraday work (drill strategy)")
    intraday_sub = intraday.add_subparsers(dest="intraday_command", required=True)
    drill = intraday_sub.add_parser(
        "drill-strategy", help="approved drill strategy on a portfolio without agents")
    revoke = intraday_sub.add_parser(
        "drill-revoke", help="revoke the drill strategy (--purge: delete the decisions)")
    for p in (drill, revoke):
        p.add_argument("--portfolio", required=True)
        p.add_argument("--agent", required=True)
        p.add_argument("--ref", required=True)
    drill.add_argument("--type", required=True)
    drill.add_argument("--params", default="{}")
    drill.add_argument("--timeframe", required=True)
    drill.add_argument("--symbols", required=True)
    revoke.add_argument("--purge", action="store_true")
    autorules = sub.add_parser("autorules", help="automatic rules (mode B)")
    autorules_sub = autorules.add_subparsers(dest="autorules_command", required=True)
    autorules_sub.add_parser(
        "purge", help="delete the rules and trades of a test portfolio without agents"
    ).add_argument("--portfolio", required=True)
    sub.add_parser("lab-setup", help="create the Laboratorio portfolio (once; idempotent)")
    lg = sub.add_parser("lab-guard", help="the Sperimentatore's usage guard (host guard's side)")
    lg_sub = lg.add_subparsers(dest="lab_guard_command", required=True)
    lg_sub.add_parser("threshold", help="print the thresholds (weekly, 5 hours)")
    lg_sub.add_parser("report", help="store the guard's report").add_argument(
        "--state", required=True, help="the report, JSON")
    ng = sub.add_parser("neurograph-export",
                        help="send one Rome day to Sestante (one-day test or correction)")
    ng.add_argument("--day", required=True, type=_day)
    ng.add_argument("--type", dest="kind", choices=NEUROGRAPH_KINDS)
    ng.add_argument("--version", type=_version, default=1)
    ecu = sub.add_parser("etoro-cash-to-usd",
                         help="convert an eToro-linked portfolio's cash into USD once (dry run "
                              "unless --apply)")
    ecu.add_argument("--portfolio", required=True, help="id, code or name")
    ecu.add_argument("--currency", required=True, help="the cash currency to convert (e.g. EUR)")
    ecu.add_argument("--rate", required=True, type=_rate, help="USD per unit of --currency")
    ecu.add_argument("--reason", required=True)
    ecu.add_argument("--correction", type=_rate,
                     help="USD to deposit too (what eToro received and the ledger lacks)")
    ecu.add_argument("--force", action="store_true",
                     help="accept a rate more than 3%% from the current one")
    ecu.add_argument("--apply", action="store_true", help="write (default: a dry run)")
    adj = sub.add_parser("storico-split-adjust",
                         help="daily series stored raw by Alpaca taken again split-adjusted (dry run "
                              "unless --apply)")
    adj.add_argument("--apply", action="store_true", help="write (default: a dry run)")
    adj.add_argument("--all", dest="every", action="store_true",
                     help="every series held by Alpaca alone, not only those with a jump")
    adj.add_argument("--symbol", dest="symbols", action="append", help="only this symbol (repeatable)")
    adj.add_argument("--limit", type=int, help="at most this many symbols")
    va = sub.add_parser("newsllm-valuta",
                        help="a candidate model of the news classification against the stored cards "
                             "(writes nothing)")
    which = va.add_mutually_exclusive_group(required=True)
    which.add_argument("--modello", dest="modelli", action="append", help="one of newsllm.client.MODELS (repeatable)")
    which.add_argument("--tutti", action="store_true", help="every model of newsllm.client.MODELS, in order")
    va.add_argument("--n", type=int, default=200, help="newest classified news (default 200)")
    va.add_argument("--gravi", type=int, default=50, help="older grave news added (default 50)")
    va.add_argument("--fino-a", dest="fino_a", type=_instant,
                    help="ISO instant: only news published before it (default now; the report prints it)")

    mv = sub.add_parser("modelli-valuta",
                        help="the «banco di prova»: candidate local models on every use (writes nothing)")
    quali = mv.add_mutually_exclusive_group(required=True)
    quali.add_argument("--elenco", action="store_true", help="the uses, kinds and candidate models")
    quali.add_argument("--uso", dest="usi", action="append", help="a use id (repeatable; see --elenco)")
    quali.add_argument("--tutti-gli-usi", dest="tutti_gli_usi", action="store_true", help="every use")
    chi = mv.add_mutually_exclusive_group()
    chi.add_argument("--modello", dest="modelli", action="append", help="a model name (repeatable)")
    chi.add_argument("--tutti", action="store_true", help="every candidate of each use's kind")
    mv.add_argument("--n", type=int, help="at most N cases per use (notizie: N news, default 200)")
    mv.add_argument("--fino-a", dest="fino_a", type=_instant,
                    help="ISO instant: our data only before it (default now; the report prints it)")
    mv.add_argument("--out", help="also write the whole report (JSON) to this file")
    mv.add_argument("--voce-url", dest="voce_url", help="the voice service (default the compose's voce)")
    mv.add_argument("--asr-url", dest="asr_url",
                    help="whisper.cpp: default llama-swap (it serves the whisper models), or a bare whisper-server")
    mv.add_argument("--previsione-url", dest="previsione_url",
                    help="the forecasting service (POST /prevedi; default SMT_PREVISIONE_URL; none: only baselines)")
    mv.add_argument("--simbolo", dest="simboli", action="append",
                    help="daily bars of these symbols for previsione/visione (repeatable)")
    mv.add_argument("--oro", help="notizie: the gold set's file (default banco/casi/notizie_oro.json)")
    mv.add_argument("--notizie-salvate", dest="notizie_salvate", action="store_true",
                    help="notizie: the old agreement with the saved cards instead of the gold set")
    mv.add_argument("--stop-dopo", dest="stop_dopo", type=int, default=banco_usi.STOP_DOPO,
                    help=f"early stop: check speed and score after the first K cases of each use × model and stop "
                         f"it («fermato») when out of range (default {banco_usi.STOP_DOPO})")
    mv.add_argument("--senza-stop", dest="senza_stop", action="store_true",
                    help="no early stop: every use × model runs to the end")
    mc = sub.add_parser("modelli-coppie", help="blind pairwise judgement of a «banco» report's outputs")
    mc.add_argument("--rapporto", help="the report written by modelli-valuta --out")
    mc.add_argument("--uso", choices=list(banco_coppie.USI_COPPIE))
    mc.add_argument("--fogli", help="where to write the sheets to judge")
    mc.add_argument("--chiave", required=True, help="the key (written with --rapporto, read with --verdetti)")
    mc.add_argument("--verdetti", help="{id: A|B|pari}: count them with the key")
    mc.add_argument("--seme", type=int, default=0)
    conference_call_cli.add_parser(sub)
    return parser


def _instant(text: str) -> datetime:
    try:
        t = datetime.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError("data e ora ISO, es. 2026-12-11T08:00:00+00:00") from None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def _row(obj) -> dict:
    return {c.key: getattr(obj, c.key) for c in obj.__table__.columns}


async def _fresh_row(session: AsyncSession, obj) -> dict:
    """Row of an object just written: server-side values (updated_at, ...) reloaded."""
    await session.refresh(obj)
    return _row(obj)


async def _portfolio_id(session: AsyncSession, name: str) -> UUID:
    pid = await session.scalar(select(Portfolio.id).where(Portfolio.name == name))
    if pid is None:
        raise SMTError(ErrorCode.NOT_FOUND, "portfolio not found", {"portfolio": name})
    return pid


async def _agent(session: AsyncSession, name: str) -> Agent:
    agent = await session.scalar(select(Agent).where(Agent.name == name))
    if agent is None:
        raise SMTError(ErrorCode.NOT_FOUND, "agent not found", {"agent": name})
    return agent


async def _agent_rows(session: AsyncSession) -> list[dict]:
    links = await session.execute(
        select(AgentPortfolio.agent_id, Portfolio.name, AgentPortfolio.permission)
        .join(Portfolio, Portfolio.id == AgentPortfolio.portfolio_id)
        .order_by(Portfolio.name)
    )
    portfolios: dict[UUID, list[dict]] = {}
    for agent_id, name, permission in links:
        portfolios.setdefault(agent_id, []).append({"portfolio": name, "permission": permission})
    return [
        {
            "id": a.id, "name": a.name, "active": a.active, "token_prefix": a.token_prefix,
            "created_at": a.created_at, "last_seen_at": a.last_seen_at,
            "portfolios": portfolios.get(a.id, []),
        }
        for a in await session.scalars(select(Agent).order_by(Agent.name))
    ]


async def execute_agent(args: argparse.Namespace, session: AsyncSession) -> object:
    """Token invalidation for rotate/deactivate happens on commit (agents.service)."""
    match args.agent_command:
        case "list":
            return await _agent_rows(session)
        case "create":
            if args.portfolio is None and args.permission != "read":
                raise SMTError(ErrorCode.INVALID_ORDER, "--permission needs --portfolio")
            pid = await _portfolio_id(session, args.portfolio) if args.portfolio else None
            agent, token = await agents.create_agent(session, args.name)
            if pid is not None:
                await agents.assign_portfolio(session, agent.id, pid, args.permission)
            return {"id": agent.id, "name": agent.name, "token": token}
        case "rotate":
            agent = await _agent(session, args.name)
            return {"id": agent.id, "name": agent.name,
                    "token": await agents.rotate_token(session, agent.id)}
        case "deactivate":
            agent = await agents.set_agent_active(
                session, (await _agent(session, args.name)).id, False
            )
            return {"id": agent.id, "name": agent.name, "active": agent.active}
        case "notify":
            on = args.state == "on"
            agent = await agents.set_agent_can_notify(
                session, (await _agent(session, args.name)).id, on
            )
            await agents.write_audit(
                session, agent_id=None, method="admin:agent.notify",
                params={"agent_id": str(agent.id), "agent": agent.name, "can_notify": on,
                        "by": SOURCE_CLI},
                outcome="ok", latency_ms=0,
            )
            return {"id": agent.id, "name": agent.name, "can_notify": agent.can_notify}
        case "halt-permission":
            on = args.state == "on"
            agent = await agents.set_agent_can_halt(
                session, (await _agent(session, args.name)).id, on
            )
            await agents.write_audit(
                session, agent_id=None, method="admin:agent.halt",
                params={"agent_id": str(agent.id), "agent": agent.name, "can_halt": on,
                        "by": SOURCE_CLI},
                outcome="ok", latency_ms=0,
            )
            return {"id": agent.id, "name": agent.name, "can_halt": agent.can_halt}
    raise AssertionError(args.agent_command)  # pragma: no cover


async def execute_live(args: argparse.Namespace, session: AsyncSession, redis=None) -> object:
    """`live status` / `live disarm` (the same service as the admin's one-click disarm)."""
    from smtrading.brokers.live import LIVE_KINDS
    from smtrading.brokers.live.service import Actor, disarm_live_link_now
    from smtrading.brokers.models import BrokerLink

    match args.live_command:
        case "status":
            rows = (await session.execute(
                select(BrokerLink, Portfolio.name)
                .outerjoin(Portfolio, Portfolio.broker_link_id == BrokerLink.id)
                .where(BrokerLink.kind.in_(LIVE_KINDS)).order_by(BrokerLink.name)
            )).all()
            if not rows:
                return {"links": [], "message": NO_LIVE_LINKS}
            return {"links": [
                {"name": link.name, "kind": link.kind, "live_state": link.live_state,
                 "portfolio": portfolio, "armed_at": link.armed_at, "armed_by": link.armed_by,
                 "disarmed_at": link.disarmed_at, "disarmed_reason": link.disarmed_reason,
                 "last_test_at": link.last_test_at, "health_failures": link.health_failures}
                for link, portfolio in rows
            ]}
        case "disarm":
            link_id = await session.scalar(select(BrokerLink.id).where(
                BrokerLink.name == args.name, BrokerLink.kind.in_(LIVE_KINDS)))
            if link_id is None:
                raise SMTError(ErrorCode.NOT_FOUND, "collegamento reale non trovato",
                               {"name": args.name})
            reason = (args.reason or "").strip() or LIVE_DISARM_REASON
            await session.commit()  # the two phases use their own sessions (R8.12)
            maker = async_sessionmaker(bind=session.bind, expire_on_commit=False)
            orders = await disarm_live_link_now(maker, link_id, actor=Actor(SOURCE_CLI),
                                                reason=reason, redis=redis)
            state = await session.scalar(select(BrokerLink.live_state)
                                         .where(BrokerLink.id == link_id)
                                         .execution_options(populate_existing=True))
            return {"name": args.name, "live_state": state, "orders": orders,
                    "settled": orders is not None}
    raise AssertionError(args.live_command)  # pragma: no cover


@dataclasses.dataclass(frozen=True)
class _NameRow:
    type: str  # portafoglio | agente | profilo
    obj: Portfolio | Agent | RiskProfile
    proposed: str  # NAME_BY_HAND when there is no automatic proposal

    def line(self) -> str:
        return f"{self.type};{self.obj.id};{self.obj.name};{self.proposed}"


def _numbered(template: str, taken: set[str]):
    """`template` numbered from 1, skipping the names already taken."""
    n = 0
    while True:
        n += 1
        name = template.format(n)
        if name not in taken:
            taken.add(name)
            yield name


async def _name_rows(session: AsyncSession) -> list[_NameRow]:
    """Portfolios (archived too), agents and risk profiles whose name gets the warning.
    Proposed: archived portfolios and agents without a non-archived portfolio get a
    neutral numbered name (by created_at); anything else is NAME_BY_HAND."""
    portfolios = list(await session.scalars(
        select(Portfolio).order_by(Portfolio.created_at, Portfolio.id)))
    agents_ = list(await session.scalars(select(Agent).order_by(Agent.created_at, Agent.id)))
    assigned = set(await session.scalars(
        select(AgentPortfolio.agent_id).join(Portfolio, Portfolio.id == AgentPortfolio.portfolio_id)
        .where(Portfolio.status != PortfolioStatus.archived)))
    portfolio_names = _numbered(ARCHIVED_PORTFOLIO_NAME, {p.name for p in portfolios})
    agent_names = _numbered(ARCHIVED_AGENT_NAME, {a.name for a in agents_})
    rows = []
    for p in portfolios:
        if name_warning(p.name):
            archived = p.status == PortfolioStatus.archived
            rows.append(_NameRow("portafoglio", p,
                                 next(portfolio_names) if archived else NAME_BY_HAND))
    for a in agents_:
        if name_warning(a.name):
            rows.append(_NameRow("agente", a,
                                 NAME_BY_HAND if a.id in assigned else next(agent_names)))
    for r in await session.scalars(select(RiskProfile).order_by(RiskProfile.name)):
        if name_warning(r.name):
            rows.append(_NameRow("profilo", r, NAME_BY_HAND))
    return rows


async def execute_names(args: argparse.Namespace, session: AsyncSession) -> str:
    """`names audit` / `names fix [--yes]`: plain lines, not JSON."""
    rows = await _name_rows(session)
    if args.names_command == "audit" or not args.yes:
        return "\n".join(r.line() for r in rows)
    renamed = []
    for r in rows:
        if r.proposed == NAME_BY_HAND:
            continue
        renamed.append({"type": r.type, "id": str(r.obj.id), "from": r.obj.name,
                        "to": r.proposed})
        r.obj.name = r.proposed
    await session.flush()
    await agents.write_audit(
        session, agent_id=None, method="admin:names.fix",
        params={"renamed": renamed, "by": SOURCE_CLI}, outcome="ok", latency_ms=0,
    )
    return f"rinominati: {len(renamed)}"


def _user_row(user) -> dict:
    dto = users.user_dto(user)
    return {k: dto[k] for k in ("email", "role", "totp_enabled", "must_change_password",
                                "active", "last_login_at", "created_at", "created_by")}


async def execute_users(args: argparse.Namespace, session: AsyncSession) -> object:
    """The /api/users protections (users.py); the actor is `cli` (no TOTP step-up: shell
    access to the server already is the strongest credential). The user's sessions are
    closed by `run_command` after the commit (users.queue_revoke)."""
    actor = users.CLI_ACTOR
    match args.users_command:
        case "list":
            return [_user_row(u) for u in await users.list_users(session)]
        case "create":
            user, temp = await users.create_user(session, email=args.email, role=args.role,
                                                 actor=actor)
            return {**_user_row(user), "temp_password": temp}
    target = await users.find_by_email(session, args.email)
    match args.users_command:
        case "set-role":
            user = await users.set_role(session, target.id, args.role, actor=actor)
            result = _user_row(user)
        case "enable":  # reactivating closes nothing
            return _user_row(await users.set_active(session, target.id, True, actor=actor))
        case "disable":
            user = await users.set_active(session, target.id, False, actor=actor)
            result = _user_row(user)
        case "reset-password":
            user, temp = await users.reset_password(session, target.id, actor=actor)
            result = {**_user_row(user), "temp_password": temp}
        case "reset-totp":
            user = await users.reset_totp(session, target.id, actor=actor)
            result = _user_row(user)
        case _:  # pragma: no cover
            raise AssertionError(args.users_command)
    users.queue_revoke(session, user.id)
    return result


DRILL_SUMMARY = "Esercitazione lavoro in giornata"
DRILL_HAS_AGENTS = ("Esercitazione solo su un portafoglio senza agenti: questo portafoglio "
                    "è visibile ad almeno un agente")
DRILL_NOT_INTRADAY = ("Esercitazione solo su un portafoglio con il lavoro in giornata "
                      "acceso")
DRILL_REF_TAKEN = ("Riferimento già usato da una strategia fuori dal portafoglio di prova: "
                   "scegline un altro")


def _drill_invalid(field: str, message: str) -> SMTError:
    return SMTError(ErrorCode.INVALID_ORDER, message, {"field": field})


async def _drill_portfolio(session: AsyncSession, ref: str) -> Portfolio:
    """The portfolio by id (else by name), only without agent_portfolios rows and with
    mode A on: a decision on it stays invisible to the agents (activity.service._visible
    shows them only their portfolios and the global decisions)."""
    try:
        p = await session.get(Portfolio, UUID(ref))
    except ValueError:
        p = await session.scalar(select(Portfolio).where(Portfolio.name == ref))
    if p is None:
        raise SMTError(ErrorCode.NOT_FOUND, "portfolio not found", {"portfolio": ref})
    if await session.scalar(select(AgentPortfolio.agent_id)
                            .where(AgentPortfolio.portfolio_id == p.id).limit(1)) is not None:
        raise _drill_invalid("portfolio", DRILL_HAS_AGENTS)
    if not p.intraday_enabled:
        raise _drill_invalid("portfolio", DRILL_NOT_INTRADAY)
    return p


def _drill_details(args: argparse.Namespace) -> tuple[dict, list[str]]:
    from smtrading.backtest.strategies import validate_params
    from smtrading.intraday.models import INTRADAY_TIMEFRAMES

    if args.timeframe not in INTRADAY_TIMEFRAMES:
        raise _drill_invalid("timeframe", "timeframe: uno tra " + ", ".join(INTRADAY_TIMEFRAMES))
    try:
        params = json.loads(args.params)
    except ValueError:
        raise _drill_invalid("params", "params: JSON non valido") from None
    if not isinstance(params, dict):
        raise _drill_invalid("params", "params: serve un oggetto JSON")
    validate_params(args.type, params)
    symbols = list(dict.fromkeys(x.strip().upper() for x in args.symbols.split(",")
                                 if x.strip()))
    if not symbols:
        raise _drill_invalid("symbols", "symbols: almeno un simbolo")
    return {"ref": args.ref, "status": "approvata", "strategy": args.type, "params": params,
            "timeframe": args.timeframe}, symbols


def _ref_pattern(ref: str) -> str:
    """The ref as signals.service._ref reads it (surrounding blanks ignored)."""
    return r"^\s*" + re.escape(ref) + r"\s*$"


async def execute_intraday(args: argparse.Namespace, session: AsyncSession) -> object:
    """`intraday drill-strategy` / `drill-revoke [--purge]`, audited as
    `admin:intraday.drill`."""
    from smtrading.activity.models import Decision, DecisionKind

    p = await _drill_portfolio(session, args.portfolio)
    agent = await _agent(session, args.agent)
    args.ref = args.ref.strip()
    if not args.ref:
        raise _drill_invalid("ref", "ref: obbligatorio")
    # strategy state is keyed by ref alone (signals.service._choose): a ref used by any
    # strategy decision outside the drill portfolio (global ones included) is refused, so
    # a drill never changes or revokes an agent's strategy
    if await session.scalar(
        select(Decision.id).where(
            Decision.kind == DecisionKind.strategy.value,
            or_(Decision.details["ref"].astext.regexp_match(_ref_pattern(args.ref)),
                Decision.details["strategy_id"].astext.regexp_match(
                    _ref_pattern(args.ref))),
            Decision.portfolio_id.is_distinct_from(p.id),
        ).limit(1)) is not None:
        raise _drill_invalid("ref", DRILL_REF_TAKEN)
    if args.intraday_command == "drill-strategy":
        details, symbols = _drill_details(args)
        action = "strategy"
    elif args.purge:
        details, symbols, action = None, [], "purge"
    else:
        details, symbols, action = {"ref": args.ref, "status": "revocata"}, [], "revoke"
    if details is None:
        result = await session.execute(delete(Decision).where(Decision.portfolio_id == p.id))
        out: dict = {"deleted": result.rowcount or 0}
    else:
        decision = Decision(agent_id=agent.id, kind=DecisionKind.strategy.value,
                            portfolio_id=p.id, summary=DRILL_SUMMARY, symbols=symbols,
                            details=details)
        session.add(decision)
        await session.flush()
        out = {"decision_id": decision.id, "ref": args.ref, "portfolio_id": p.id}
    await agents.write_audit(
        session, agent_id=None, method="admin:intraday.drill",
        params={"action": action, "portfolio_id": p.id, "ref": args.ref,
                "agent": agent.name, "by": SOURCE_CLI, **out},
        outcome="ok", latency_ms=0,
    )
    return out


async def execute_autorules(args: argparse.Namespace, session: AsyncSession) -> object:
    """`autorules purge`: autorules.rules.purge_portfolio, audited by `cli`."""
    from smtrading.autorules.rules import purge_portfolio

    try:
        pid = UUID(args.portfolio)
    except ValueError:
        pid = await _portfolio_id(session, args.portfolio)
    return await purge_portfolio(session, pid, by=SOURCE_CLI)


def _read_token_stdin() -> str:
    return sys.stdin.read()


async def execute_telegram(args: argparse.Namespace, session: AsyncSession) -> object:
    """`telegram set`: the same validation and verification as PUT /api/telegram/config."""
    fields = {"chat_id"}
    token = None
    if args.token_stdin:
        token, fields = _read_token_stdin(), fields | {"bot_token"}
    if args.enable:
        fields.add("enabled")
    async with httpx.AsyncClient() as http:
        cfg = await apply_config(
            session, http, fields=fields, bot_token=token, chat_id=args.chat_id,
            enabled=True if args.enable else None, verify=not args.no_verify, by=SOURCE_CLI,
        )
    return {
        "bot_username": f"@{cfg.bot_username}" if cfg.bot_username else None,
        "chat_id": cfg.chat_id, "chat_title": cfg.chat_title, "enabled": cfg.enabled,
        "paused": cfg.paused,
    }


async def execute_lab_guard(args: argparse.Namespace, session: AsyncSession) -> object:
    if args.lab_guard_command == "threshold":
        return await lab_guard.load_settings(session)
    try:
        body = json.loads(args.state)
    except ValueError:
        raise SMTError(ErrorCode.INVALID_ORDER, "rapporto della guardia: JSON non valido",
                       {"field": lab_guard.STATE_KEY}) from None
    return await lab_guard.store_report(session, body, datetime.now(UTC))


async def execute(
    args: argparse.Namespace, session: AsyncSession, qs: QuoteSource, redis=None
) -> object:
    match args.command:
        case "users":
            return await execute_users(args, session)
        case "intraday":
            return await execute_intraday(args, session)
        case "autorules":
            return await execute_autorules(args, session)
        case "telegram":
            return await execute_telegram(args, session)
        case "names":
            return await execute_names(args, session)
        case "live":
            return await execute_live(args, session, redis)
        case "agent":
            return await execute_agent(args, session)
        case "lab-setup":
            return await setup_lab(session)
        case "etoro-cash-to-usd":
            from smtrading.brokers.account_cash import convert_cash_to_account, resolve_portfolio

            return await convert_cash_to_account(
                session, qs, await resolve_portfolio(session, args.portfolio),
                currency=args.currency, rate=args.rate, reason=args.reason,
                apply=args.apply, author_id=SOURCE_CLI, correction=args.correction,
                force=args.force)
        case "lab-guard":
            return await execute_lab_guard(args, session)
        case "order":
            req = PlaceOrderRequest(
                portfolio_id=await _portfolio_id(session, args.portfolio),
                symbol=args.symbol, side=OrderSide(args.side), type=OrderType(args.type),
                qty=args.qty, limit_price=args.limit_price, source=SOURCE,
                reduce_only=args.reduce_only,
            )
            return await _fresh_row(session, await place_order(session, qs, req, redis=redis))
        case "close":
            pid = await _portfolio_id(session, args.portfolio)
            order = await close_position(
                session, qs, pid, args.symbol, args.qty, source=SOURCE, redis=redis
            )
            return await _fresh_row(session, order)
        case "orders":
            pid = await _portfolio_id(session, args.portfolio)
            return [_row(o) for o in await list_orders(session, pid)]
        case "positions":
            pid = await _portfolio_id(session, args.portfolio)
            return [_row(p) for p in await get_positions(session, pid)]
        case "valuation":
            pid = await _portfolio_id(session, args.portfolio)
            return dataclasses.asdict(await value_portfolio(session, qs, pid, redis=redis))
        case "cancel":
            return await _fresh_row(
                session, await cancel_order(session, args.order_id, by=SOURCE)
            )
    raise AssertionError(args.command)  # pragma: no cover


def _plain(obj: object) -> object:
    """Decimals as plain strings without trailing zeros (NUMERIC(38,18) pads them)."""
    if isinstance(obj, Decimal):
        return decimal_to_str(obj)
    if isinstance(obj, dict):
        return {k: _plain(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_plain(v) for v in obj]
    return obj


def _dumps(obj: object) -> str:
    return json.dumps(json_safe(_plain(obj)), sort_keys=True)


async def run_command(
    args: argparse.Namespace, sessionmaker: async_sessionmaker[AsyncSession],
    qs: QuoteSource, redis,
) -> tuple[int, str]:
    """(exit code, JSON output). Commits on success and on an SMTError flagged `persisted`
    (a rejected order is kept); any other error rolls back."""
    async with sessionmaker() as session:
        try:
            result = await execute(args, session, qs, redis)
            code, out = 0, result if isinstance(result, str) else _dumps(result)
        except SMTError as e:
            code, out = 1, _dumps({"error": e.to_dict()})
            if not e.persisted:
                await session.rollback()
                discard_post_commit(session)
                users.discard_revokes(session)
                return code, out
        await session.commit()
        await dispatch_post_commit(session, redis)
        if redis is not None:
            await users.revoke_queued(session, redis)
    return code, out


async def run_neurograph_export(
    args: argparse.Namespace, sessionmaker: async_sessionmaker[AsyncSession],
    http: httpx.AsyncClient, settings=None,
) -> tuple[int, str]:
    """(exit code, one JSON line per file sent): each file in its own committed transaction;
    a refused key or an unreachable Sestante stops the remaining types."""
    settings = settings or get_settings()
    secret = settings.neurograph_export_key
    if secret is None or not secret.get_secret_value():
        return 1, json.dumps({"error": "invio spento: SMT_NEUROGRAPH_EXPORT_KEY non impostata"})
    lines, code = [], 0
    for kind in [args.kind] if args.kind else NEUROGRAPH_KINDS:
        async with sessionmaker() as session:
            r = await neurograph_send_day(session, http, kind, args.day, args.version,
                                          settings=settings)
            await session.commit()
        lines.append(json.dumps({"tipo": kind, "giorno": args.day.isoformat(),
                                 "versione": args.version, "esito": r.status,
                                 "http": r.http_status, "righe": r.rows,
                                 "messaggio": r.message}, ensure_ascii=False))
        code = code if r.status == NEUROGRAPH_CONFIRMED else 1
        if r.stop:
            break
    return code, "\n".join(lines)


async def run_storico_split_adjust(
    args: argparse.Namespace, sessionmaker: async_sessionmaker[AsyncSession], router, redis,
    now: datetime | None = None,
) -> tuple[int, str]:
    """(exit code, one JSON line per symbol then the summary); exit 1 when Alpaca refused the feed."""
    report = await split_adjust(sessionmaker, router, now or datetime.now(UTC), apply=args.apply,
                                every=args.every, symbols=args.symbols, limit=args.limit, redis=redis)
    lines = [json.dumps(p.as_dict(), ensure_ascii=False) for p in report.plans]
    lines.append(json.dumps({"riepilogo": report.summary()}, ensure_ascii=False))
    return (1 if report.stopped else 0), "\n".join(lines)


async def _bus(sessionmaker: async_sessionmaker[AsyncSession]) -> smmesh.Mesh | None:
    """The GPU's bus (`smmesh`, None when off), read in a session of its own and rolled back (the bench writes
    nothing)."""
    async with sessionmaker() as session:
        try:
            return await smmesh.load(session)
        except smmesh.ConfigIllegibile as e:  # on and unusable: the bench does not start (never the regista)
            raise newsllm_regista.BancoOccupato(f"{e}: il banco non parte") from None
        finally:
            await session.rollback()


async def run_newsllm_valuta(
    args: argparse.Namespace, sessionmaker: async_sessionmaker[AsyncSession], http: httpx.AsyncClient,
    now: datetime | None = None, out=None, redis=None,
) -> tuple[int, str]:
    """(exit code, the last line: {"confronto": [...]}); the whole card while it runs (`newsllm.regista`'s
    exclusive lease of the bench; exit 1 when another bench holds it); each model's report is written to `out` (default stdout) as
    one JSON line as soon as it is done. Nothing is written to the database: the session is rolled back."""
    out = out or sys.stdout
    models = list(LLM_MODELS) if getattr(args, "tutti", False) else list(args.modelli or [])
    unknown = [m for m in models if m not in LLM_MODELS]
    if unknown or not models:
        return 1, json.dumps({"error": f"modello sconosciuto: {', '.join(unknown) or '(nessuno)'}",
                              "modelli": list(LLM_MODELS)}, ensure_ascii=False)

    def progress(model: str, i: int, total: int) -> None:
        if i % 20 == 0 or i == total:
            print(f"newsllm-valuta: {model} {i}/{total}", file=sys.stderr, flush=True)

    def emit(report: dict) -> None:
        print(json.dumps(report, ensure_ascii=False), file=out, flush=True)

    try:
        mesh = await _bus(sessionmaker)  # the bus: the node's lease instead of the regista's bench
        async with smmesh.banco(redis, http, mesh, "newsllm-valuta") as leased, sessionmaker() as session:
            try:
                reports = await newsllm_valuta.evaluate_many(
                    session, http, models, n=args.n, gravi=args.gravi,
                    fino_a=args.fino_a or now or datetime.now(UTC), progress=progress, emit=emit, mesh=leased)
            finally:
                await session.rollback()
    except newsllm_regista.BancoOccupato as e:
        return 1, json.dumps({"error": str(e)}, ensure_ascii=False)
    rows = newsllm_valuta.confronto(reports)
    print(newsllm_valuta.tabella(rows), file=sys.stderr, flush=True)
    code = 1 if any(r["risposte"]["non_raggiungibile"] for r in reports) else 0
    return code, json.dumps({"confronto": rows}, ensure_ascii=False)


def _banco_elenco() -> dict:
    return {"usi": [{"id": u.id, "nome": u.nome, "idee": list(u.idee), "tipo": u.tipo, "controllo": u.controllo,
                     "limite": f"{u.max_secondi:g} {u.nota_velocita}", "candidati": banco_usi.candidati(u.tipo)}
                    for u in banco_usi.USI],
            "non_coperti": {str(k): v for k, v in banco_usi.NON_COPERTI.items()}}


def _scrivi_rapporto(dest: Path, testo: str) -> None:
    """--out, or (not writable: a mounted folder the container user does not own) the same name in the temporary
    folder; the run is never lost to it (the last stdout line holds the report anyway). Where it went on stderr."""
    try:
        dest.write_text(testo, encoding="utf-8")
        return
    except OSError as e:
        errore = e
    riserva = Path(tempfile.gettempdir()) / dest.name
    try:
        riserva.write_text(testo, encoding="utf-8")
    except OSError as e:
        print(f"modelli-valuta: non posso scrivere {dest} ({errore}) né {riserva} ({e}); il rapporto è nell'ultima "
              "riga dell'uscita", file=sys.stderr, flush=True)
        return
    print(f"modelli-valuta: non posso scrivere {dest} ({errore}); rapporto scritto in {riserva} (è anche nell'ultima "
          "riga dell'uscita)", file=sys.stderr, flush=True)


async def run_modelli_valuta(
    args: argparse.Namespace, sessionmaker: async_sessionmaker[AsyncSession], http: httpx.AsyncClient,
    now: datetime | None = None, out=None, redis=None,
) -> tuple[int, str]:
    """(exit code, the last line: {"banco": report} or the list with --elenco); the whole card while it runs
    (`newsllm.regista`'s exclusive lease «banco in corso»: the other jobs skip their round or wait; exit 1 when
    another bench holds it); each use × model row is written to
    `out` (default stdout) as one JSON line as soon as it is done. Nothing is written to the database: the session
    is only read and rolled back."""
    out = out or sys.stdout
    if args.elenco:
        return 0, json.dumps(_banco_elenco(), ensure_ascii=False)
    try:
        scelti = list(banco_usi.USI) if args.tutti_gli_usi else [banco_usi.uso(x) for x in args.usi]
    except ValueError as e:
        return 1, json.dumps({"error": str(e), "usi": [u.id for u in banco_usi.USI]}, ensure_ascii=False)
    if not args.tutti and not args.modelli:
        return 1, json.dumps({"error": "manca --modello NOME o --tutti"}, ensure_ascii=False)
    modelli = None if args.tutti else list(args.modelli)
    unknown = [m for m in modelli or [] if not banco_usi.conosciuto(m)]
    if unknown:
        return 1, json.dumps({"error": f"modello sconosciuto: {', '.join(unknown)}",
                              "modelli": {t: banco_usi.candidati(t) for t in banco_usi.TIPI}}, ensure_ascii=False)
    fino_a = args.fino_a or now or datetime.now(UTC)

    def emit(row: dict) -> None:
        print(json.dumps(row, ensure_ascii=False), file=out, flush=True)

    def progress(model: str, uso: str) -> None:
        print(f"modelli-valuta: {model} → {uso}", file=sys.stderr, flush=True)

    try:
        mesh = await _bus(sessionmaker)  # the bus: the node's lease instead of the regista's bench
        async with smmesh.banco(redis, http, mesh, "modelli-valuta") as leased, sessionmaker() as session:
            try:
                base_url, _, _ = await newsllm_settings.model_config(session)
                ctx = BancoContesto(http=http, llm_url=base_url, fonte=banco_dati.DbFonte(session), fino_a=fino_a,
                                    mesh=leased,
                                    n=args.n, voce_url=args.voce_url, asr_url=args.asr_url or base_url,
                                    previsione_url=args.previsione_url, oro=args.oro,
                                    notizie_salvate=args.notizie_salvate,
                                    stop_dopo=None if getattr(args, "senza_stop", False)
                                    else getattr(args, "stop_dopo", banco_usi.STOP_DOPO),
                                    **({"simboli": list(args.simboli)} if args.simboli else {}))
                rows = await banco_prove.esegui(ctx, scelti, modelli, emit=emit, progress=progress)
            finally:
                await session.rollback()
    except newsllm_regista.BancoOccupato as e:
        return 1, json.dumps({"error": str(e)}, ensure_ascii=False)
    rep = banco_rapporto.rapporto(rows, fino_a=fino_a, n=args.n)
    print(banco_rapporto.tabella(rep), file=sys.stderr, flush=True)
    if args.out:
        await asyncio.to_thread(_scrivi_rapporto, Path(args.out), json.dumps(rep, ensure_ascii=False, indent=1))
    code = 1 if any(r["stato"] == banco_rapporto.NON_RAGGIUNGIBILE for r in rows) else 0
    return code, json.dumps({"banco": rep}, ensure_ascii=False)


def run_modelli_coppie(args: argparse.Namespace) -> tuple[int, str]:
    """(exit code, one JSON line): the blind sheets and the key from a report, or the verdicts counted."""
    chiave = Path(args.chiave)
    if args.verdetti:
        try:
            out = banco_coppie.conta(json.loads(chiave.read_text(encoding="utf-8")),
                                     json.loads(Path(args.verdetti).read_text(encoding="utf-8")))
        except (OSError, ValueError) as e:
            return 1, json.dumps({"error": str(e)}, ensure_ascii=False)
        return 0, json.dumps({"coppie": out}, ensure_ascii=False)
    if not (args.rapporto and args.uso and args.fogli):
        return 1, json.dumps({"error": "servono --rapporto, --uso e --fogli (o --verdetti)"}, ensure_ascii=False)
    try:
        rep = json.loads(Path(args.rapporto).read_text(encoding="utf-8"))
        rep = rep.get("banco", rep)
        fogli, k = banco_coppie.prepara(rep, args.uso, seed=args.seme)
    except (OSError, ValueError, KeyError) as e:
        return 1, json.dumps({"error": f"rapporto non leggibile: {e}"}, ensure_ascii=False)
    Path(args.fogli).write_text(json.dumps(fogli, ensure_ascii=False, indent=1), encoding="utf-8")
    chiave.write_text(json.dumps(k, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0, json.dumps({"coppie": len(fogli["coppie"]), "fogli": args.fogli, "chiave": args.chiave},
                         ensure_ascii=False)


async def run(args: argparse.Namespace) -> int:
    if args.command == "modelli-coppie":
        code, out = run_modelli_coppie(args)
        print(out)
        return code
    if args.command == "modelli-valuta":
        if not args.elenco:
            args.voce_url = args.voce_url or get_settings().voce_url
            args.previsione_url = args.previsione_url or get_settings().previsione_url
        async with httpx.AsyncClient() as http, newsllm_regista.redis_per_cli() as redis:
            code, out = await run_modelli_valuta(args, get_sessionmaker(), http, redis=redis)
        print(out)
        return code
    if args.command == "conference-call":
        async with httpx.AsyncClient() as http, newsllm_regista.redis_per_cli() as redis:
            code, out = await conference_call_cli.run(args, get_sessionmaker(), http, redis)
        print(out)
        return code
    if args.command == "newsllm-valuta":
        async with httpx.AsyncClient() as http, newsllm_regista.redis_per_cli() as redis:
            code, out = await run_newsllm_valuta(args, get_sessionmaker(), http, redis=redis)
        print(out)
        return code
    if args.command == "neurograph-export":
        async with httpx.AsyncClient() as http:
            code, out = await run_neurograph_export(args, get_sessionmaker(), http)
        print(out)
        return code
    settings = get_settings()
    redis = Redis.from_url(settings.redis_url)
    try:
        async with httpx.AsyncClient() as http:
            router = MarketDataRouter(get_sessionmaker(), redis, http)
            if args.command == "storico-split-adjust":
                code, out = await run_storico_split_adjust(args, get_sessionmaker(), router, redis)
            else:
                code, out = await run_command(args, get_sessionmaker(), router, redis)
            print(out)
            return code
    finally:
        await redis.aclose()


def main(argv: list[str] | None = None) -> int:
    configure_logging(add_handler=False)
    return asyncio.run(run(build_parser().parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
