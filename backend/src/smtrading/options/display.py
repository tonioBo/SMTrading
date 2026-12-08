"""Options at the edges (spec opzioni §3, plan Task 15): positions, the TV, the journal and
Telegram speak in contracts (1 contract = 100 share-equivalents in the ledger)."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from smtrading.common.errors import SMTError
from smtrading.options.occ import OPTION_MULTIPLIER, _it_number, parse_occ
from smtrading.options.risk import days_to_expiry

# the option_events kinds, in Italian (the trade journal, the portal)
EVENT_LABELS = {
    "close_before": "chiusa prima della scadenza",
    "expire": "scaduta",
    "exercise": "esercitata",
    "cash_settle": "regolata al valore intrinseco",
}


def contracts_of(qty: Decimal) -> int:
    return int(Decimal(qty) / OPTION_MULTIPLIER)


def option_fields(contract: Any, qty: Decimal, now: datetime) -> dict[str, Any]:
    """The option's columns of a position row: contracts (signed), underlying, expiry,
    strike, right, days to expiry."""
    return {"contracts": contracts_of(qty), "underlying": contract.underlying,
            "expiry": contract.expiry, "strike": contract.strike, "right": contract.right,
            "dte": days_to_expiry(contract.expiry, now)}


def _label(n: int, underlying: str, right: str, strike: Decimal, expiry: date) -> str:
    return f"{n} contr. {underlying} {right} {_it_number(strike)} · {expiry:%d/%m}"


def option_label(contract: Any, qty: Decimal) -> str:
    """«2 contr. AAPL call 150 · 17/01» (the TV and Telegram)."""
    return _label(abs(contracts_of(qty)), contract.underlying, contract.right, contract.strike,
                  contract.expiry)


def _money(v: Any) -> str:
    return f"{_it_number(Decimal(str(v)))} $"


def option_event_text(kind: str, payload: dict, portfolio_name: str) -> str | None:
    """The Telegram text of an option notification (expiry job), None for another kind."""
    try:
        o = parse_occ(str(payload.get("symbol") or ""))
    except SMTError:
        return None
    what = _label(int(payload.get("contracts") or 0), o.root, o.right, o.strike, o.expiry)
    if kind == "option_close_before":
        price = payload.get("limit_price")
        tail = f" (limite {_money(price)})" if price is not None else ""
        return f"{portfolio_name}: {what} in chiusura prima della scadenza{tail}"
    if kind == "option_expire":
        return f"{portfolio_name}: {what} scaduta senza valore"
    if kind == "option_exercise":
        return f"{portfolio_name}: {what} esercitata alla scadenza (simulata)"
    if kind == "option_cash_settle":
        value = payload.get("intrinsic")
        tail = f" ({_money(value)} per azione)" if value is not None else ""
        return f"{portfolio_name}: {what} regolata al valore intrinseco{tail}"
    return None
