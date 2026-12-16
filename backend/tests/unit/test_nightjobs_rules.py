"""«Lavori notturni»: the pure parts — a routine's night against its executions, the schedule
text, the waiting/running/skipped rule and the limits of a portfolio as shown."""

import uuid
from datetime import datetime, timedelta
from decimal import Decimal

from smtrading.nightjobs.jobs import IN_ATTESA, IN_CORSO, OK, SALTATO, Outcome, pending, row
from smtrading.nightjobs.plan import ROME, night_of
from smtrading.nightjobs.routines import judge, schedule_text
from smtrading.nightjobs.strategies import account, num, portfolio_limits
from smtrading.portfolios.models import Portfolio
from smtrading.risk.models import RiskProfile


def rome(d, hh, mm=0) -> datetime:
    return datetime(2026, 12, d, hh, mm, tzinfo=ROME)


def ex(created: datetime, status: str, closed: datetime | None = None) -> dict:
    return {"routine_id": "r", "status": status, "created_at": created.isoformat(),
            "closed_at": closed.isoformat() if closed else None}


def test_a_routine_fire_matched_with_its_execution():
    f = rome(7, 23, 10)
    done = judge([f], [ex(f + timedelta(seconds=20), "done", f + timedelta(minutes=12))], rome(8, 15))
    assert done.esito == OK and done.inizio == f + timedelta(seconds=20)
    assert done.fine == f + timedelta(minutes=12)
    running = judge([f], [ex(f, "in_progress")], rome(7, 23, 30))
    assert running.esito == IN_CORSO
    cancelled = judge([f], [ex(f, "cancelled", f + timedelta(minutes=1))], rome(8, 15))
    assert cancelled.esito == SALTATO and "23:10" in cancelled.motivo


def test_a_routine_fire_without_execution():
    f = rome(7, 23, 10)
    assert judge([f], [], rome(7, 22, 0)).esito == IN_ATTESA
    assert judge([f], [], rome(7, 23, 20)).esito == IN_CORSO  # may still start (grace)
    missed = judge([f], [], rome(8, 1, 0))
    assert missed.esito == SALTATO and missed.motivo == "nessuna esecuzione completata per il ciclo delle 23:10"
    # an execution of another time does not count
    assert judge([f], [ex(f + timedelta(hours=3), "done")], rome(8, 9)).esito == SALTATO


def test_several_fires_count_the_cycles():
    a, b = rome(7, 22, 0), rome(7, 23, 0)
    out = judge([a, b], [ex(a, "done", a + timedelta(minutes=2))], rome(7, 22, 30))
    assert out.esito == IN_CORSO and out.quantita == "1/2 cicli completati"
    out = judge([a, b], [ex(a, "done", a + timedelta(minutes=2)),
                         ex(b, "done", b + timedelta(minutes=3))], rome(8, 9))
    assert out.esito == OK and out.quantita == "2/2 cicli completati"


def test_schedule_text_groups_days_and_times():
    week = [rome(d, 22, 15) for d in (8, 9, 10, 11, 14)]  # Tue..Fri, Mon
    assert schedule_text(week) == "lun-ven 22:15"
    every = [rome(d, 23, 10) for d in range(8, 15)]
    assert schedule_text(every) == "ogni giorno 23:10"
    weekend = [rome(12, 22), rome(13, 22)]
    assert schedule_text(weekend) == "sab-dom 22:00"
    # the evening first, then the small hours
    assert schedule_text([rome(9, 1, 0), rome(8, 22, 0)]) == "mar 22:00; mer 01:00"


def test_pending_waits_runs_then_skips():
    n = night_of(rome(8, 12))
    occ = [(rome(8, 3, 30), rome(8, 3, 40))]

    class C:
        night = n
    c = C()
    for now, esito in ((rome(8, 3, 0), IN_ATTESA), (rome(8, 4, 0), IN_CORSO), (rome(8, 5, 0), SALTATO)):
        c.now = now
        out = pending(c, occ, timedelta(hours=1), "nessun backup")
        assert out.esito == esito
    assert out.motivo == "nessun backup"


def test_row_duration():
    out = row("x", "X", "programma", "ogni giorno", "fa", "t", [], None,
              Outcome(OK, inizio=rome(8, 1), fine=rome(8, 1, 30)))
    assert out["durata_s"] == 1800 and out["esito"] == OK and out["previsto"] == []


def test_portfolio_limits_in_plain_italian():
    rp = RiskProfile(name="R · Reale", max_order_notional_eur=Decimal("90.000000"),
                     max_position_pct=Decimal(60), max_daily_loss_pct=Decimal("10.5"),
                     max_daily_loss_eur=None, allowed_symbols=[], allowed_asset_classes=["eu_equity"],
                     allowed_markets=["MTA"], short_allowed=False)
    p = Portfolio(id=uuid.uuid4(), name="Reale", leverage=Decimal("1.000"), intraday_enabled=True,
                  day_close_minutes=10)
    got = {x["nome"]: x["valore"] for x in portfolio_limits(p, rp)}
    assert got["Ordine massimo"] == "90 €"
    assert got["Posizione massima"] == "60% del portafoglio"
    assert got["Perdita giornaliera massima"] == "10,5%, poi solo chiusure fino a mezzanotte"
    assert got["Strumenti ammessi"] == "azioni europee" and got["Mercati ammessi"] == "MTA"
    assert got["Vendite allo scoperto"] == "no" and got["Leva"] == "1"
    assert got["Posizioni in giornata"] == "sì, chiuse 10 minuti prima della fine della seduta"
    assert num(Decimal("12.000000000000000000")) == "12" and num(None) == "—"


def test_account_kind():
    class L:
        def __init__(self, kind, name):
            self.kind, self.name = kind, name
    assert account(None) == "simulato"
    assert account(L("alpaca_live", "Alpaca reale")) == "denaro reale (Alpaca reale)"
    assert account(L("alpaca_paper", "Alpaca paper")) == "conto di prova (Alpaca paper)"


def test_a_fire_skipped_by_the_giri_control_is_ok():
    """E19: a fire the «giri semplici» control skipped (nothing to decide) is not «saltato»."""
    from smtrading.paperclip.cycles import SKIPPED

    a, b = rome(7, 22, 0), rome(7, 22, 15)
    out = judge([a, b], [ex(a, SKIPPED, a), ex(b + timedelta(seconds=30), "done", b + timedelta(minutes=9))],
                rome(8, 1))
    assert out.esito == OK
    assert out.quantita == "1/1 cicli completati, 1 saltati dal controllo (niente da decidere)"
    only = judge([a], [ex(a, SKIPPED, a)], rome(8, 1))
    assert only.esito == OK and only.inizio is None
