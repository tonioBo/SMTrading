"""What the page «Sensori del PC» shows (`GET /api/sensori-pc?periodo=24h|7g|30g`): the last reading grouped in
cards, the overall verdict, the reader's state, the key sensors' history over the period and their extremes of the
last 24 hours.

    {aggiornato_at (the last attempt, null before the first), letto_at (the reading shown, the last good one),
     raggiungibile, errore, ogni_minuti, verdetto: ok | attenzione | caldo | sconosciuto,
     gruppi: [{chiave: cpu | gpu | scheda_madre | dischi | ventole, titolo, hardware, spiegazione, stato,
               principali: [sensore], altri: [sensore]}],
     periodo, storia: {sensor id: [[iso time, value], …]} (the key sensors, oldest first, averaged per bucket of
     PERIODI: at most ~360 points a sensor whatever the period),
     estremi: {sensor id: [min, max]} (the key sensors over the last 24 hours, every reading)}
    sensore: {id, etichetta, nome, hardware, tipo, unita, valore, minimo, massimo, ruolo, stato (ok | attenzione |
              caldo | null: not judged), soglia: {attenzione, caldo} | null, storia (true: in `storia`)}

The verdict is the worst judged temperature; a case fan seen spinning that reads 0 RPM makes it at least
«attenzione»."""

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.sensoripc import soglie
from smtrading.sensoripc.lettura import Sensore, naturale
from smtrading.sensoripc.models import PcSensorSnapshot

CHECK_MINUTES = 1
ESTREMI = timedelta(hours=24)
# the chart periods: (how far back, the bucket the points are averaged in)
PERIODI: dict[str, tuple[timedelta, timedelta]] = {
    "24h": (timedelta(hours=24), timedelta(minutes=5)),
    "7g": (timedelta(days=7), timedelta(minutes=30)),
    "30g": (timedelta(days=30), timedelta(hours=2)),
}
PERIODO = "24h"

# the key sensors: their values kept apart for the charts, shown big on their card
CHIAVE = ("cpu_package", "cpu_core_max", "cpu_potenza", "cpu_carico", "gpu_core", "gpu_memoria", "gpu_hotspot",
          "gpu_potenza", "gpu_carico", "gpu_ventola", "gpu_ventola_pct", "disco", "ventola_case")
# the big values of a card, in this order (temperatures first)
PRINCIPALI = ("cpu_package", "cpu_core_max", "cpu_carico", "cpu_potenza", "ram_carico", "gpu_core", "gpu_memoria",
              "gpu_hotspot", "gpu_carico", "gpu_potenza", "gpu_ventola", "gpu_ventola_pct", "scheda_madre", "disco",
              "disco_spazio", "ventola_case")

GRUPPI: list[tuple[str, str, str]] = [
    ("cpu", "Processore", ("Il processore sotto 80 °C va bene, tra 80 e 90 °C è da tenere d'occhio, da 90 °C è "
                          "troppo caldo. Il carico dice quanto sta lavorando.")),
    ("gpu", "Scheda video", ("La scheda video sotto 80 °C va bene (da 87 °C è troppo calda); la sua memoria sotto "
                            "90 °C. A riposo la ventola può fermarsi: è normale.")),
    ("scheda_madre", "Scheda madre", ("La scheda madre sotto 60 °C va bene. Un sensore senza nulla collegato può "
                                     "dare un valore strano: non viene giudicato.")),
    ("dischi", "Dischi", ("Un disco SSD sotto 60 °C va bene, tra 60 e 70 °C è da tenere d'occhio, da 70 °C è troppo "
                         "caldo.")),
    ("ventole", "Ventole", ("Le ventole del case girano di solito tra 800 e 2000 giri al minuto. Una ventola a 0 che "
                           "prima girava è un problema; le prese senza ventola collegata non sono mostrate.")),
]


def gruppo(s: Sensore) -> str | None:
    if s.tipo_hw == "motherboard":
        return "ventole" if s.tipo in ("Fan", "Control") else "scheda_madre"
    return {"cpu": "cpu", "memory": "cpu", "gpu": "gpu", "storage": "dischi"}.get(s.tipo_hw)


def valori_chiave(sensori: list[Sensore]) -> dict[str, float]:
    return {s.id: s.valore for s in sensori if s.ruolo in CHIAVE and not s.nascosto and s.valore is not None}


def _dto(s: Sensore, storia: set[str]) -> dict[str, Any]:
    soglia = soglie.SOGLIE.get(s.ruolo or "") if s.tipo == "Temperature" else None
    return {"id": s.id, "etichetta": s.etichetta, "nome": s.nome, "hardware": s.hardware, "tipo": s.tipo,
            "unita": s.unita, "valore": s.valore, "minimo": s.minimo, "massimo": s.massimo, "ruolo": s.ruolo,
            "stato": soglie.classifica(s.ruolo, s.valore) if soglia else None,
            "soglia": {"attenzione": soglia.attenzione, "caldo": soglia.caldo} if soglia else None,
            "storia": s.id in storia}


def ventola_ferma(s: Sensore) -> bool:
    return s.ruolo == "ventola_case" and s.valore == 0 and (s.massimo or 0) > 0


def _ordine(chiave: str, d: dict[str, Any]) -> tuple:
    """The principal values in PRINCIPALI's order (a disk's temperature next to its space), the others as read."""
    if d["ruolo"] not in PRINCIPALI:
        return (1, 0, ())
    if chiave == "dischi":
        return (0, 0, naturale(d["etichetta"]))
    return (0, PRINCIPALI.index(d["ruolo"]), naturale(d["etichetta"]))


def gruppi(sensori: list[Sensore], storia: set[str]) -> list[dict[str, Any]]:
    out = []
    for chiave, titolo, spiegazione in GRUPPI:
        mine = [s for s in sensori if not s.nascosto and gruppo(s) == chiave]
        if not mine:
            continue
        dtos = [_dto(s, storia) for s in mine]
        dtos.sort(key=lambda d: _ordine(chiave, d))
        stati = [d["stato"] for d in dtos] + [soglie.ATTENZIONE for s in mine if ventola_ferma(s)]
        hardware = list(dict.fromkeys(s.hardware for s in mine if s.tipo_hw != "memory"))
        out.append({"chiave": chiave, "titolo": titolo, "hardware": hardware, "spiegazione": spiegazione,
                    "stato": soglie.peggiore(stati),
                    "principali": [d for d in dtos if d["ruolo"] in PRINCIPALI],
                    "altri": [d for d in dtos if d["ruolo"] not in PRINCIPALI]})
    return out


def storia_ridotta(rows: list[tuple[datetime, dict[str, float] | None]], bucket: timedelta
                   ) -> dict[str, list[list[Any]]]:
    """{sensor id: [[iso time, value]]}: the mean of each bucket, at the bucket's last reading (oldest first; `rows`
    oldest first)."""
    size = bucket.total_seconds()
    acc: dict[str, dict[int, list[Any]]] = {}
    for at, valori in rows:
        b = int(at.timestamp() // size)
        for sid, v in (valori or {}).items():
            if not isinstance(v, int | float):
                continue
            cell = acc.setdefault(sid, {}).setdefault(b, [at, 0.0, 0])
            cell[0], cell[1], cell[2] = at, cell[1] + v, cell[2] + 1
    return {sid: [[at.isoformat(), round(total / n, 1)] for at, total, n in cells.values()]
            for sid, cells in acc.items()}


def estremi(rows: list[tuple[datetime, dict[str, float] | None]], since: datetime) -> dict[str, list[float]]:
    """{sensor id: [min, max]} of the readings from `since`."""
    out: dict[str, list[float]] = {}
    for at, valori in rows:
        if at < since:
            continue
        for sid, v in (valori or {}).items():
            if not isinstance(v, int | float):
                continue
            cur = out.get(sid)
            out[sid] = [v, v] if cur is None else [min(cur[0], v), max(cur[1], v)]
    return out


async def vista(session: AsyncSession, now: datetime, periodo: str = PERIODO) -> dict[str, Any]:
    if periodo not in PERIODI:
        periodo = PERIODO
    back, bucket = PERIODI[periodo]
    last = await session.scalar(select(PcSensorSnapshot).order_by(PcSensorSnapshot.letto_at.desc()).limit(1))
    good = last if last is not None and last.ok else await session.scalar(
        select(PcSensorSnapshot).where(PcSensorSnapshot.ok.is_(True))
        .order_by(PcSensorSnapshot.letto_at.desc()).limit(1))
    rows = (await session.execute(
        select(PcSensorSnapshot.letto_at, PcSensorSnapshot.valori)
        .where(PcSensorSnapshot.ok.is_(True), PcSensorSnapshot.letto_at >= now - max(back, ESTREMI))
        .order_by(PcSensorSnapshot.letto_at))).all()
    rows = [(at, valori) for at, valori in rows]
    storia = storia_ridotta([r for r in rows if r[0] >= now - back], bucket)
    sensori = [Sensore.from_dict(d) for d in (good.sensori or [])] if good is not None else []
    cards = gruppi(sensori, set(storia))
    return {
        "aggiornato_at": last.letto_at.isoformat() if last is not None else None,
        "letto_at": good.letto_at.isoformat() if good is not None else None,
        "raggiungibile": bool(last is not None and last.ok),
        "errore": None if last is None or last.ok else last.errore,
        "ogni_minuti": CHECK_MINUTES,
        "verdetto": soglie.peggiore([c["stato"] for c in cards]) if cards else "sconosciuto",
        "gruppi": cards,
        "periodo": periodo,
        "storia": storia,
        "estremi": estremi(rows, now - ESTREMI),
    }
