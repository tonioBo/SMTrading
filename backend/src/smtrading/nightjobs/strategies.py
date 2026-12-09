"""«Strategie notturne»: what can trade at night and the limits SMTrading enforces on it, as configured.

Read only, from the database: the portfolios that are not archived with their risk profile
(order size, position size, daily loss → reduce-only until local midnight, instruments,
markets, short selling, leverage, day positions), the Laboratorio's strategies (lab
lifecycle, their universe: crypto ones also trade at weekends) and its hard rules
(`lab.rules`, `lab.lifecycle.MAX_EXPERIMENTAL`, the usage guard's threshold), the twins
without agents, the automatic rules (scalper) with their brakes, and the global brakes:
kill switch, trading halts, reduce-only portfolios, Telegram's quiet hours.

Groups (`tipo`): laboratorio, gemelli, regole_automatiche, agenti."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.autorules.models import (
    PORTFOLIO_BRAKE_DEFAULTS,
    RULE_BRAKE_DEFAULTS,
    validate_brakes,
)
from smtrading.autorules.tables import AutoRule, AutoRuleVersion
from smtrading.brokers.live import LIVE_KINDS
from smtrading.brokers.models import BrokerLink
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.lab import guard
from smtrading.lab.lifecycle import MAX_EXPERIMENTAL, lab_lifecycle
from smtrading.lab.models import LabStrategy
from smtrading.portfolios.models import Portfolio, night_portfolio_ids
from smtrading.risk.models import RiskProfile, TradingHalt
from smtrading.risk.settings import is_kill_switch_on
from smtrading.telegram.quiet import QUIET_END, QUIET_START

CLASSES = {AssetClass.us_equity.value: "azioni USA", AssetClass.eu_equity.value: "azioni europee",
           AssetClass.crypto.value: "crypto", AssetClass.forex.value: "cambi"}
MODELS = {"breakout": "rottura", "mean_reversion": "ritorno alla media", "vwap_pullback": "ritracciamento VWAP"}
STATUS = {"active": "attivo", "reduce_only": "solo chiusure", "locked": "bloccato"}


def num(d: Decimal | int | None) -> str:
    if d is None:
        return "—"
    text = f"{Decimal(d).normalize():f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text.replace(".", ",")


def limit(nome: str, valore: str) -> dict[str, str]:
    return {"nome": nome, "valore": valore}


def portfolio_limits(p: Portfolio, rp: RiskProfile | None) -> list[dict[str, str]]:
    out = [limit("Profilo di rischio", rp.name if rp else "nessuno")]
    if rp is not None:
        out.append(limit("Ordine massimo", f"{num(rp.max_order_notional_eur)} €"
                         if rp.max_order_notional_eur is not None else "nessun limite"))
        out.append(limit("Posizione massima", f"{num(rp.max_position_pct)}% del portafoglio"
                         if rp.max_position_pct is not None else "nessun limite"))
        loss = [f"{num(rp.max_daily_loss_pct)}%" if rp.max_daily_loss_pct is not None else None,
                f"{num(rp.max_daily_loss_eur)} €" if rp.max_daily_loss_eur is not None else None]
        loss_text = " o ".join(x for x in loss if x)
        out.append(limit("Perdita giornaliera massima",
                         f"{loss_text}, poi solo chiusure fino a mezzanotte" if loss_text else "nessun limite"))
        classes = [CLASSES.get(c, c) for c in rp.allowed_asset_classes or []]
        out.append(limit("Strumenti ammessi", ", ".join(classes) if classes else "tutti"))
        markets = list(rp.allowed_markets or [])
        out.append(limit("Mercati ammessi", ", ".join(markets) if markets else "tutti"))
        if rp.allowed_symbols:
            out.append(limit("Simboli ammessi", ", ".join(rp.allowed_symbols)))
        out.append(limit("Vendite allo scoperto", "sì" if rp.short_allowed else "no"))
    out.append(limit("Leva", num(p.leverage)))
    out.append(limit("Posizioni in giornata",
                     f"sì, chiuse {p.day_close_minutes} minuti prima della fine della seduta"
                     if p.intraday_enabled else "no"))
    return out


def _state(p: Portfolio, halts: dict[Any, TradingHalt]) -> str:
    status = p.status.value if hasattr(p.status, "value") else str(p.status)
    text = STATUS.get(status, status)
    if status == "reduce_only" and p.reduce_only_reason:
        text += f" ({p.reduce_only_reason})"
    if p.id in halts:
        text += f" · blocco aperture: {halts[p.id].reason}"
    return text


def account(link: BrokerLink | None) -> str:
    if link is None:
        return "simulato"
    return f"denaro reale ({link.name})" if link.kind in LIVE_KINDS else f"conto di prova ({link.name})"


def _pf(p: Portfolio, rp: RiskProfile | None, halts, links: dict[Any, BrokerLink]) -> dict[str, Any]:
    return {"id": p.id, "nome": p.name, "codice": p.code, "stato": _state(p, halts),
            "conto": account(links.get(p.broker_link_id)), "limiti": portfolio_limits(p, rp)}


def _brakes_text(raw: dict | None, level: str) -> list[dict[str, str]]:
    b = validate_brakes(raw or {}, level=level)  # type: ignore[arg-type]
    out = []
    if b.max_loss_day_pct is not None:
        out.append(limit("Perdita del giorno (%)", f"{num(b.max_loss_day_pct)}%"))
    if b.max_loss_day is not None:
        out.append(limit("Perdita del giorno", num(b.max_loss_day)))
    if b.max_consecutive_losses is not None:
        out.append(limit("Perdite di fila", str(b.max_consecutive_losses)))
    return out or [limit("Freni", "spenti")]


async def night_strategies(session: AsyncSession, now: datetime,
                           agent_cycles: list[str]) -> dict[str, Any]:
    """`agent_cycles`: the agents' night cycles («Chiusura USA (serale) lun-ven 22:15», …).
    Only the portfolios with night work (`night_portfolio_ids`: real-money, the Laboratorio,
    live twins); every other one (a hidden test portfolio) is left out, halts included."""
    rows = (await session.execute(
        select(Portfolio, RiskProfile).outerjoin(RiskProfile, RiskProfile.id == Portfolio.risk_profile_id)
        .where(Portfolio.id.in_(night_portfolio_ids())).order_by(Portfolio.name))).all()
    names = {p.id: p.name for p, _ in rows}
    halts_all = [h for h in await session.scalars(select(TradingHalt).where(TradingHalt.active.is_(True)))
                 if h.portfolio_id is None or h.portfolio_id in names]
    halts = {h.portfolio_id: h for h in halts_all if h.portfolio_id is not None}
    # a twin's original is named even when it is not listed itself
    originals = {p.twin_of_id for p, _ in rows if p.twin_of_id is not None} - set(names)
    original_names = names | {pid: n for pid, n in (await session.execute(
        select(Portfolio.id, Portfolio.name).where(Portfolio.id.in_(list(originals) or [None])))).all()}
    links = {b.id: b for b in await session.scalars(select(BrokerLink))}

    # the Laboratorio
    lab_pf = [(p, rp) for p, rp in rows if p.lab]
    states = await lab_lifecycle(session)
    active = {ref: st for ref, st in states.items() if st.active}
    decl = {s.ref: s.declaration or {} for s in await session.scalars(
        select(LabStrategy).where(LabStrategy.ref.in_(list(active) or [""])))}
    universe = {s.upper() for d in decl.values() for s in (d.get("universe") or [])}
    crypto = set(await session.scalars(select(Instrument.symbol).where(
        Instrument.symbol.in_(list(universe) or [""]), Instrument.asset_class == AssetClass.crypto)))
    lab_items = []
    for ref, st in sorted(active.items(), key=lambda x: int(x[0].split("-")[1])):
        u = [s.upper() for s in (decl.get(ref, {}).get("universe") or [])]
        lab_items.append({"nome": ref, "stato": st.status,
                          "dettaglio": (decl.get(ref, {}).get("description") or "")[:200],
                          "simboli": len(u), "crypto": bool(set(u) & crypto)})
    threshold = await guard.load_threshold(session)
    groups = [{
        "tipo": "laboratorio", "nome": "Strategie del Laboratorio",
        "quando": "Segnali alle 22:40, ordini dello Sperimentatore alle 23:10: lun-ven; "
                  "sabato e domenica solo le strategie con crypto",
        "regole": [
            f"Al massimo {MAX_EXPERIMENTAL} strategie sperimentali insieme (una in più è ignorata)",
            "Nel Laboratorio entrano solo strategie LAB-n attive approvate dal CEO",
            "Il Laboratorio non si collega mai a un conto: ordini simulati",
            "Una strategia sperimentale non entra in nessun altro portafoglio",
            "Codice in errore o gabbia ferma: nessun segnale quella notte",
            f"Ricerca notturna in pausa con la settimana dell'abbonamento al {threshold}% o più",
        ],
        "portafogli": [_pf(p, rp, halts, links) for p, rp in lab_pf],
        "voci": lab_items,
        "vuoto": "Nessuna strategia del Laboratorio attiva" if not lab_items else None,
    }]

    # the twins without agents
    twins = [(p, rp) for p, rp in rows if p.twin_of_id is not None]
    groups.append({
        "tipo": "gemelli", "nome": "Gemelli senza agenti",
        "quando": "Valutazione 30 minuti dopo la chiusura di ogni borsa: USA 22:30, Europa 18:00",
        "regole": ["Solo le regole delle strategie approvate del portafoglio originale, nessun agente",
                   "Ordini simulati, fuori dai totali della campagna",
                   "Lo stesso profilo di rischio dell'originale"],
        "portafogli": [{**_pf(p, rp, halts, links), "originale": original_names.get(p.twin_of_id)} for p, rp in twins],
        "voci": [],
        "vuoto": "Nessun gemello attivo" if not twins else None,
    })

    # the automatic rules (scalper)
    rules = (await session.execute(
        select(AutoRule, AutoRuleVersion)
        .join(AutoRuleVersion, (AutoRuleVersion.rule_id == AutoRule.id)
              & (AutoRuleVersion.version == AutoRule.version))
        .where(AutoRule.status.in_(("active", "braked", "paused")),
               AutoRule.portfolio_id.in_(list(names) or [None]))
        .order_by(AutoRule.symbol))).all()
    rule_items = [{
        "nome": f"{r.symbol} · {MODELS.get(r.model, r.model)}",
        "stato": {"active": "attiva", "braked": "fermata dai freni", "paused": "in pausa"}.get(r.status, r.status),
        "dettaglio": f"{names.get(r.portfolio_id)} · "
                     + (f"{num(v.notional)} per operazione" if v.notional is not None else f"{num(v.qty)} pezzi"),
        "limiti": _brakes_text(v.brakes, "rule"),
    } for r, v in rules]
    auto_pf = [(p, rp) for p, rp in rows if p.auto_rules_enabled]
    groups.append({
        "tipo": "regole_automatiche", "nome": "Regole automatiche (scalper)",
        "quando": "Sempre, a mercato aperto: di notte solo i simboli crypto",
        "regole": ["Una posizione alla volta per regola",
                   "Ingresso solo con prezzo fresco, spread contenuto e flusso dei prezzi attivo",
                   (f"Freni di regola (predefiniti): perdita del giorno {num(RULE_BRAKE_DEFAULTS.max_loss_day_pct)}%, "
                   f"{RULE_BRAKE_DEFAULTS.max_consecutive_losses} perdite di fila"),
                   (f"Freni di portafoglio (predefiniti): perdita del giorno "
                   f"{num(PORTFOLIO_BRAKE_DEFAULTS.max_loss_day_pct)}%, "
                   f"{PORTFOLIO_BRAKE_DEFAULTS.max_consecutive_losses} perdite di fila"),
                   ("Un freno ferma la regola finché qualcuno la riprende a mano; le posizioni aperte "
                   "tengono stop e obiettivo")],
        "portafogli": [{**_pf(p, rp, halts, links), "freni": _brakes_text(p.auto_brakes, "portfolio")}
                       for p, rp in auto_pf],
        "voci": rule_items,
        "vuoto": "Nessuna regola automatica attiva" if not rule_items else None,
    })

    # the agents' portfolios
    agents_pf = [(p, rp) for p, rp in rows if not p.lab and p.twin_of_id is None]
    groups.append({
        "tipo": "agenti", "nome": "Portafogli degli agenti",
        "quando": ("Cicli serali: " + "; ".join(agent_cycles)) if agent_cycles else
                  "Nessun ciclo degli agenti di notte",
        "regole": [("Di notte gli agenti non girano, tranne i cicli serali e le sentinelle crypto del "
                   "fine settimana: le posizioni aperte sono protette dai loro stop"),
                   "Ordini solo in seduta regolare per le azioni (niente orari estesi)"],
        "portafogli": [_pf(p, rp, halts, links) for p, rp in agents_pf],
        "voci": [],
        "vuoto": None,
    })

    global_halt = next((h for h in halts_all if h.portfolio_id is None), None)
    reduce_only = [{"portafoglio": p.name, "motivo": p.reduce_only_reason,
                    "fino": p.reduce_only_until}
                   for p, _ in rows if (p.status.value if hasattr(p.status, "value") else p.status)
                   == "reduce_only"]
    return {
        "globali": {
            "kill_switch": await is_kill_switch_on(session),
            "blocco_globale": ({"motivo": global_halt.reason, "da": global_halt.set_by,
                                "dal": global_halt.set_at} if global_halt else None),
            "blocchi_portafoglio": [{"portafoglio": names.get(h.portfolio_id), "motivo": h.reason,
                                     "dal": h.set_at} for h in halts_all if h.portfolio_id is not None],
            "solo_chiusure": reduce_only,
            "silenzio_telegram": f"{QUIET_START.strftime('%H:%M')}–{QUIET_END.strftime('%H:%M')}",
        },
        "gruppi": groups,
    }
