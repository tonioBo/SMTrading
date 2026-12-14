"""Every threshold of the «Ricerca notturna» and its window, in one place (spec 2026-12-12-ricerca-notturna-design).

Window: INIZIO–FINE Europe/Rome (22:30–06:30): the `ricerca` container searches only inside it, stops at FINE
whatever the state (the families not stored yet are redone the next night) and the morning report goes out at
RAPPORTO. A night is named by the Rome date it started (`notte_di`).

CPU: PROCESSI worker processes (the container's `cpus: 4` is the ceiling); PROCESSI_CEDUTI while the regista della
scheda reports a model spilling onto the CPU (Redis hash REGISTA_SCHEDA: field `sulla_cpu` true, or the loaded
`modello` in SPILL_MODELLI); without the regista: no yield.

Data: up to ANNI_STORIA years of stored daily bars, indicators' warm-up included (12 since 12/12/2026: with 6 a
window's in-sample part was 436 bars, barely the 378 a year's high × 1.5 needs, and a symbol listed later could not
fill it); a symbol with a shorter history joins when it can (`valuta.inizio`); MIN_BARRE is the least a symbol needs to
enter a basket and the least a family's timeline needs after the warm-up. Each backtest starts from CAPITALE (a lab
share), split equally between the symbols, with the engine's fees, slippage and lots.

Checks (all of them, on the out-of-sample part of a walk-forward of FINESTRE windows, IS_PCT % in sample, rolling):
- positive net result in at least MIN_FINESTRE_POSITIVE of the windows;
- plateau, not a peak: the median of the grid neighbours' Sharpe at least (1 - PLATEAU_TOLLERANZA) of the candidate's;
- positive out of sample on at least MIN_SIMBOLI_POSITIVI of the symbols, no symbol above MAX_QUOTA_SIMBOLO of the
  total out-of-sample P/L;
- Deflated Sharpe Ratio at least MIN_DSR over every try of the family, all nights together;
- higher Sharpe and CAGR than the parent (messa a punto), higher Sharpe than equal-weight buy-and-hold;
- at least MIN_OPERAZIONI out-of-sample trades, out-of-sample max drawdown at most MAX_DRAWDOWN %;
- the chosen version itself (its fixed parameters on the same windows): at least MIN_OPERAZIONI trades, earning on
  average and in total, drawdown at most MAX_DRAWDOWN %;
- signal correlation below MAX_CORRELAZIONE (positions over the last CORR_BARRE bars) with every active strategy and
  every candidate already queued.
More than TROPPE_CANDIDATE candidates in one night: «controlli forse troppo larghi» in the report.

Test portfolios: at most MAX_SETTIMANA admissions per week (Monday–Sunday, Rome) and MAX_IN_PROVA in test at once;
the waiting list expires after SCADENZA_ATTESA_GIORNI days. Judged with `lab.criteria` after GIORNI_PROVA trading
days, stale after GIORNI_STALLO; a proposal unanswered by the CEO is retired after SCADENZA_PROPOSTA_GIORNI calendar
days (proposals do not hold a test slot).

Search: a family with a «non funziona» verdict is skipped for SALTA_NON_FUNZIONA_GIORNI days (unless its symbols
changed); tries are kept PRUNE_GIORNI days (candidates forever); at most MAX_SUGGERITE families suggested by the
Sperimentatore wait at once; a basket has at most MAX_SIMBOLI_PANIERE symbols
and at least `min_simboli_paniere` (3: with fewer, one always makes more than MAX_QUOTA_SIMBOLO of the result)."""

import math
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from fractions import Fraction
from zoneinfo import ZoneInfo

ROMA = ZoneInfo("Europe/Rome")
INIZIO = time(22, 30)
FINE = time(6, 30)
RAPPORTO = time(7, 30)

PROCESSI = 4
PROCESSI_CEDUTI = 2
REGISTA_SCHEDA = "regista:scheda"
SPILL_MODELLI: frozenset[str] = frozenset()

ANNI_STORIA = 12
MIN_BARRE = 500
CAPITALE = Decimal(4000)
SLIPPAGE_BPS = 5

FINESTRE = 6
IS_PCT = 70
MIN_FINESTRE_POSITIVE = Fraction(2, 3)
PLATEAU_TOLLERANZA = Decimal("0.25")
MIN_SIMBOLI_POSITIVI = Decimal("0.6")
MAX_QUOTA_SIMBOLO = Decimal("0.4")
MIN_DSR = 0.95
MIN_OPERAZIONI = 30
MAX_DRAWDOWN = Decimal(15)
MAX_CORRELAZIONE = 0.8
CORR_BARRE = 504
TROPPE_CANDIDATE = 10

MAX_SETTIMANA = 3
MAX_IN_PROVA = 6
SCADENZA_ATTESA_GIORNI = 30
GIORNI_PROVA = 20
GIORNI_STALLO = 60
SCADENZA_PROPOSTA_GIORNI = 60

SALTA_NON_FUNZIONA_GIORNI = 30
PRUNE_GIORNI = 90
MAX_SUGGERITE = 20
MAX_SIMBOLI_PANIERE = 20


def min_simboli_paniere() -> int:
    return math.ceil(1 / MAX_QUOTA_SIMBOLO)


def _rome(now: datetime) -> datetime:
    return now.astimezone(ROMA)


def in_finestra(now: datetime) -> bool:
    t = _rome(now).time()
    return t >= INIZIO or t < FINE


def notte_di(now: datetime) -> date:
    """The Rome date the window containing (or last before) `now` started."""
    local = _rome(now)
    return local.date() - timedelta(days=1) if local.time() < INIZIO else local.date()


def fine_finestra(now: datetime) -> datetime:
    """When the window of `notte_di(now)` ends, in UTC."""
    end_day = notte_di(now) + timedelta(days=1)
    return datetime.combine(end_day, FINE, ROMA).astimezone(UTC)


def inizio_finestra(day: date) -> datetime:
    return datetime.combine(day, INIZIO, ROMA).astimezone(UTC)
