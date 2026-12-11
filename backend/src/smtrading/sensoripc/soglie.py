"""The temperature thresholds of «Sensori del PC», in one place: the page colours (the API sends each sensor's
`stato` and `soglia`), the overall verdict and the Telegram alerts all read them from here.

A temperature is «ok» below `attenzione`, «attenzione» from `attenzione`, «caldo» from `caldo` (°C). Readings out
of VALID_RANGE are a sensor's nonsense (an unconnected header reads -55 or 127 °C) and are not judged."""

from dataclasses import dataclass

OK, ATTENZIONE, CALDO = "ok", "attenzione", "caldo"
RANK = {OK: 0, ATTENZIONE: 1, CALDO: 2}
VALID_RANGE = (1.0, 110.0)


@dataclass(frozen=True)
class Soglia:
    attenzione: float
    caldo: float
    spiegazione: str


# the roles a temperature can have (lettura.ruolo)
SOGLIE: dict[str, Soglia] = {
    "cpu_package": Soglia(80, 90, "Il processore sotto 80 °C va bene; da 90 °C è troppo caldo."),
    "cpu_core_max": Soglia(80, 90, "Il core più caldo del processore: sotto 80 °C va bene."),
    "gpu_core": Soglia(80, 87, "La scheda video sotto 80 °C va bene; da 87 °C è troppo calda."),
    "gpu_memoria": Soglia(90, 100, "La memoria della scheda video sotto 90 °C va bene; da 100 °C è troppo calda."),
    "gpu_hotspot": Soglia(90, 100, "Il punto più caldo della scheda video: sotto 90 °C va bene."),
    "disco": Soglia(60, 70, "Un disco SSD sotto 60 °C va bene; da 70 °C è troppo caldo."),
    "scheda_madre": Soglia(60, 75, "La scheda madre sotto 60 °C va bene."),
}


def classifica(ruolo: str | None, valore: float | None) -> str | None:
    """«ok» / «attenzione» / «caldo» for a temperature with a threshold; None when there is nothing to judge."""
    soglia = SOGLIE.get(ruolo or "")
    if soglia is None or valore is None or not (VALID_RANGE[0] <= valore <= VALID_RANGE[1]):
        return None
    if valore >= soglia.caldo:
        return CALDO
    if valore >= soglia.attenzione:
        return ATTENZIONE
    return OK


def peggiore(stati: list[str | None]) -> str:
    """The worst of the states (`ok` when none is judged)."""
    out = OK
    for s in stati:
        if s is not None and RANK[s] > RANK[out]:
            out = s
    return out
