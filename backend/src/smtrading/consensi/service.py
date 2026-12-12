"""The owner's yes for real money (owner decision 12/12/2026 23:20, revoking for real money «the CEO decides alone»).

A strategy of the Ricerca notturna (RIC-n) or of the Laboratorio (LAB-n) opens positions on a portfolio linked to a
real account only with the owner's explicit yes, given in the portal (admin login + TOTP, `admin.routes_consensi`).
With the yes he writes the maximum amount the strategy may have open on all the real portfolios together, enforced at
every entry (`consensi.importo`). The CEO's decisions only ask for it. The answers are in `consensi_reali`, which no agent and no MCP tool writes.

A request belongs to one approval (`ciclo_dal`) and the yes ends with it:
- RIC-n: the candidate is `proposta`, the CEO's approval of it (or of its parent adopting it) still holds, with the
  rules that were tested (`ricerca.regole.non_approvata`). `ricerca.giudizio` asks when the second period is passed;
- LAB-n: the strategy is `new_reale` (the CEO's request, `lab.lifecycle`). The worker asks (`chiedi_lab`).

`ammessa` is recomputed at every order, nothing is cached: no row, no yes, a revoked one, an ended approval → False.
Who reads it: `ricerca.regole` and `lab.rules` (entries only, never exits). The caller commits."""

import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.activity.models import ActivityLevel
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.consensi.models import ConsensoReale
from smtrading.telegram.outbox import enqueue

RIC, LAB = re.compile(r"RIC-\d+"), re.compile(r"LAB-\d+")
FONTI = {"RIC": ("system:ricerca", "ricerca"), "LAB": ("system:lab", "system")}  # Telegram: source, category
IMPORTO_LIMITE = Decimal(10) ** 12  # the column's
DOVE = {"RIC": "Ricerca notturna", "LAB": "Sperimentatore"}  # the portal page with the button


@dataclass(frozen=True)
class Stato:
    ref: str
    esiste: bool = False
    ciclo_dal: datetime | None = None
    riga: ConsensoReale | None = None  # the current approval's
    blocco: str | None = None  # why there is no approval to say yes to
    non_pronta: str | None = None  # why the yes cannot be given now

    @property
    def ammessa(self) -> bool:
        r = self.riga
        return (self.blocco is None and r is not None and r.si_at is not None and r.no_at is None
                and r.importo_eur is not None)

    @property
    def si_possibile(self) -> bool:
        return self.esiste and self.blocco is None and self.non_pronta is None and not self.ammessa


async def _riga(session: AsyncSession, ref: str, dal: datetime | None, *, lock: bool = False) -> ConsensoReale | None:
    if dal is None:
        return None
    q = select(ConsensoReale).where(ConsensoReale.ref == ref, ConsensoReale.ciclo_dal == dal)
    return await session.scalar(q.with_for_update().execution_options(populate_existing=True) if lock else q)


async def _stato_ric(session: AsyncSession, ref: str, lock: bool) -> Stato:
    from smtrading.ricerca import regole
    from smtrading.ricerca.models import RicercaCandidata
    c = await session.scalar(select(RicercaCandidata).where(RicercaCandidata.ref == ref))
    if c is None:
        return Stato(ref, blocco="strategia sconosciuta")
    riga = await _riga(session, ref, c.approvata_at, lock=lock)
    non_pronta = None
    if riga is None:
        non_pronta = "il secondo periodo non è ancora superato"
    elif (c.criteri or {}).get("reale_ready") is not True:
        non_pronta = "i criteri del secondo periodo non sono più rispettati"
    return Stato(ref, True, c.approvata_at, riga, await regole.non_approvata(session, c), non_pronta)


async def _stato_lab(session: AsyncSession, ref: str, lock: bool) -> Stato:
    from smtrading.lab.lifecycle import lab_lifecycle
    from smtrading.lab.models import LabStrategy
    st = (await lab_lifecycle(session)).get(ref)
    esiste = st is not None or await session.scalar(select(LabStrategy.ref).where(LabStrategy.ref == ref)) is not None
    if st is None or not st.real_asked:
        return Stato(ref, esiste, blocco="il CEO non l'ha chiesta per i conti reali (stato new_reale)")
    return Stato(ref, True, st.since, await _riga(session, ref, st.since, lock=lock))


async def stato(session: AsyncSession, ref: str, *, lock: bool = False) -> Stato:
    if RIC.fullmatch(ref):
        return await _stato_ric(session, ref, lock)
    if LAB.fullmatch(ref):
        return await _stato_lab(session, ref, lock)
    return Stato(ref, blocco="non è una strategia della Ricerca notturna né del Laboratorio")


async def ammessa(session: AsyncSession, ref: str) -> bool:
    return (await stato(session, ref)).ammessa


async def chiedi(session: AsyncSession, ref: str, ciclo_dal: datetime, now: datetime, testo: str) -> bool:
    """Record the request and tell the owner on Telegram, once per approval; False when it was there already."""
    new = await session.scalar(insert(ConsensoReale).values(ref=ref, ciclo_dal=ciclo_dal, chiesto_at=now)
                               .on_conflict_do_nothing(constraint="uq_consensi_reali_ref_ciclo")
                               .returning(ConsensoReale.id))
    if new is None:
        return False
    source, category = FONTI[ref[:3]]
    await enqueue(session, source=source, category=category, level=ActivityLevel.warning, text=testo)
    return True


def testo_richiesta(ref: str, nome: str, perche: str) -> str:
    return (f"{ref} «{nome}» è pronta per i conti reali e aspetta il tuo sì.\n{perche}\n"
            f"Finché non dici sì continua solo sui portafogli di prova. Per ammetterla: portale, pagina "
            f"«{DOVE[ref[:3]]}», pulsante «Ammetti sui conti reali» (ti chiede l'importo massimo e il codice a 6 cifre).")


async def chiedi_lab(session: AsyncSession, now: datetime) -> list[str]:
    """Ask for every LAB strategy the CEO passed to `new_reale` and not asked yet; their refs."""
    from smtrading.lab.lifecycle import lab_lifecycle
    from smtrading.lab.models import LabStrategy
    out = []
    for ref, st in (await lab_lifecycle(session)).items():
        if not st.real_asked:
            continue
        decl = await session.scalar(select(LabStrategy.declaration).where(LabStrategy.ref == ref)) or {}
        nome = str(decl.get("description") or "strategia del Laboratorio")[:200]
        perche = ("Il CEO la chiede per i conti reali: i giorni di prova e i risultati sono nella pagina, "
                  "guardali prima di decidere.")
        if await chiedi(session, ref, st.since, now, testo_richiesta(ref, nome, perche)):
            out.append(ref)
    return out


def _errore(ref: str, why: str) -> SMTError:
    return SMTError(ErrorCode.INVALID_ORDER, f"{ref}: {why}", {"ref": ref})


async def _esistente(session: AsyncSession, ref: str) -> Stato:
    st = await stato(session, ref, lock=True)
    if not st.esiste:
        raise SMTError(ErrorCode.NOT_FOUND, f"{ref}: strategia sconosciuta", {"ref": ref})
    return st


def verifica_importo(value: Any) -> Decimal:
    """The maximum amount in EUR: positive, at most 2 decimals; INVALID_ORDER in Italian otherwise (no default)."""
    try:
        d = Decimal(str(value).strip())
    except InvalidOperation:
        d = Decimal(0)
    if not d.is_finite() or d <= 0 or d >= IMPORTO_LIMITE or d != d.quantize(Decimal("0.01")):
        raise SMTError(ErrorCode.INVALID_ORDER, "Scrivi l'importo massimo in euro per questa strategia sui conti reali: "
                       "un numero maggiore di zero, al massimo due decimali", {"field": "importo_eur"})
    return d.quantize(Decimal("0.01"))


async def verifica_si(session: AsyncSession, ref: str) -> Stato:
    """The state the yes (or, already admitted, the new amount) applies to, its row locked; an Italian error when it
    cannot be given."""
    st = await _esistente(session, ref)
    if not st.ammessa and not st.si_possibile:
        raise _errore(ref, f"non si può ammettere sui conti reali, {st.blocco or st.non_pronta}")
    return st


async def _riga_o_nuova(session: AsyncSession, st: Stato, now: datetime) -> ConsensoReale:
    """The request's row; a LAB one answered before the worker asked is created here (no message)."""
    if st.riga is None:
        await session.execute(insert(ConsensoReale).values(ref=st.ref, ciclo_dal=st.ciclo_dal, chiesto_at=now)
                              .on_conflict_do_nothing(constraint="uq_consensi_reali_ref_ciclo"))
    r = await _riga(session, st.ref, st.ciclo_dal, lock=True)
    assert r is not None
    return r


async def si(session: AsyncSession, ref: str, da: str, importo_eur: Decimal, now: datetime) -> Stato:
    """The owner's yes with its maximum amount; already admitted, only the new amount. Only `admin.routes_consensi`
    calls it, after the admin login and the TOTP."""
    importo = verifica_importo(importo_eur)
    st = await verifica_si(session, ref)
    r = await _riga_o_nuova(session, st, now)
    if not st.ammessa:
        r.si_at, r.si_da, r.no_at, r.no_da = now, da, None, None
    r.importo_eur, r.importo_at, r.importo_da = importo, now, da
    await session.flush()
    return await stato(session, ref)


async def no(session: AsyncSession, ref: str, da: str, now: datetime) -> Stato:
    """The owner's no, or the yes taken back."""
    st = await _esistente(session, ref)
    if st.ciclo_dal is None or (st.riga is None and RIC.fullmatch(ref)):
        raise _errore(ref, "non ha chiesto i conti reali e non vi è ammessa: niente da revocare")
    r = await _riga_o_nuova(session, st, now)
    r.no_at, r.no_da = now, da
    await session.flush()
    return await stato(session, ref)


def dto(st: Stato, *, portale: bool) -> dict[str, Any] | None:
    """{stato: attesa | si | no, si_possibile, motivo, chiesto_at, deciso_at, importo_eur[, deciso_da]}; None without a request.
    `deciso_da` (who answered) only for the portal."""
    r = st.riga
    if st.blocco is not None or (r is None and st.non_pronta is not None):
        return None
    no_ = r is not None and r.no_at is not None
    out = {"stato": "si" if st.ammessa else "no" if no_ else "attesa", "si_possibile": st.si_possibile,
           "motivo": None if st.ammessa else st.non_pronta, "chiesto_at": r.chiesto_at if r else None,
           "deciso_at": (r.no_at or r.si_at) if r else None,
           "importo_eur": r.importo_eur if st.ammessa else None}
    if portale:
        out["deciso_da"] = (r.no_da if no_ else r.si_da) if r else None
    return out
