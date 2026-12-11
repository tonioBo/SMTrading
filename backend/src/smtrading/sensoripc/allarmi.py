"""The Telegram alerts of «Sensori del PC» (pure): what to tell the owner after each reading.

Conditions (one alert when it starts, a reminder at most every REMINDER_EVERY while it lasts, one «✅» when it ends):

- `temp:<sensor>` a temperature with a threshold (soglie.SOGLIE; the CPU's «Core Max» is not told apart from the
  package): «caldo» at once; «attenzione» after ATTENTION_READINGS readings in a row (15 minutes); an «attenzione»
  condition that becomes «caldo» is told again. It ends ISTERESI °C under the attention threshold.
- `fan:<sensor>` a case fan seen spinning that reads 0 RPM ZERO_READINGS readings in a row; the GPU's fan only while
  the card works (GPU_BUSY_LOAD % or GPU_BUSY_TEMP °C), at once — at idle a modern card stops its fan on purpose.
- `lhm` LibreHardwareMonitor unreachable UNREACHABLE_READINGS readings in a row (15 minutes).

While the reader is unreachable the other conditions are kept as they are (never resolved by a failed read). The
state is plain JSON (kept in `app_settings`, it survives a restart)."""

import copy
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from smtrading.sensoripc import soglie
from smtrading.sensoripc.lettura import Sensore

REMINDER_EVERY = timedelta(hours=2)
ATTENTION_READINGS = 3
ZERO_READINGS = 2
UNREACHABLE_READINGS = 3
ISTERESI = 2.0
GPU_BUSY_LOAD = 50.0
GPU_BUSY_TEMP = 70.0
LEVELS = {"info": 0, "warning": 1, "critical": 2}
TITLE = "🖥️ Sensori del PC"

# the temperature roles alerted: (name, feminine)
NOMI: dict[str, tuple[str, bool]] = {
    "cpu_package": ("Processore", False),
    "gpu_core": ("Scheda video", True),
    "gpu_memoria": ("Memoria della scheda video", True),
    "gpu_hotspot": ("Punto più caldo della scheda video", False),
    "disco": ("", False),  # its label, «Disco 2»
    "scheda_madre": ("", True),  # «Scheda madre (Sensore 1)»
}


@dataclass(frozen=True)
class Avviso:
    chiave: str
    livello: str  # info | warning | critical
    testo: str


def fresh_state() -> dict[str, Any]:
    return {"irraggiungibile": 0, "attenzione": {}, "zero": {}, "ventole_attive": [], "aperti": {}}


def load(raw: Any) -> dict[str, Any]:
    state = fresh_state()
    if not isinstance(raw, dict):
        return state
    for key, default in fresh_state().items():
        value = raw.get(key, default)
        if type(value) is not type(default):
            value = default
        state[key] = copy.deepcopy(value)
    return state


def _ts(value: Any) -> datetime:
    try:
        ts = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return datetime.now(UTC)
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


def durata(delta: timedelta) -> str:
    minutes = max(0, int(delta.total_seconds() // 60))
    h, m = divmod(minutes, 60)
    if not h:
        return f"{m} min"
    return f"{h} h {m} min" if m else f"{h} h"


def _n(v: float | None) -> str:
    return "?" if v is None else f"{v:.0f}"


def _nome(sensore: Sensore) -> tuple[str, bool]:
    nome, fem = NOMI[sensore.ruolo or ""]
    if sensore.ruolo == "disco":
        return sensore.etichetta, False
    if sensore.ruolo == "scheda_madre":
        return f"Scheda madre ({sensore.etichetta})", True
    return nome, fem


def step(state: dict[str, Any], now: datetime, sensori: list[Sensore] | None,
         errore: str | None) -> list[Avviso]:
    """Updates `state` with this reading (`sensori`, or `errore` when the reader did not answer); returns what to
    tell."""
    out: list[Avviso] = []
    aperti: dict[str, dict] = state["aperti"]

    def open_(key: str, livello: str, testo: str, **extra: Any) -> None:
        prev = aperti.get(key)
        aperti[key] = {"livello": livello, "dal": prev["dal"] if prev else now.isoformat(),
                       "inviato": now.isoformat(), **extra}
        out.append(Avviso(key, "critical" if livello in ("caldo", "ferma") else "warning", testo))

    def due(key: str) -> bool:
        return now - _ts(aperti[key]["inviato"]) >= REMINDER_EVERY

    def remind(key: str, testo: str) -> None:
        aperti[key]["inviato"] = now.isoformat()
        livello = aperti[key]["livello"]
        out.append(Avviso(key, "critical" if livello in ("caldo", "ferma") else "warning", testo))

    def close(key: str, testo: str) -> None:
        aperti.pop(key, None)
        out.append(Avviso(key, "info", testo))

    # -- the reader ------------------------------------------------------------------------------------------------
    if sensori is None:
        state["irraggiungibile"] += 1
        if state["irraggiungibile"] == 1:
            state["irraggiungibile_dal"] = now.isoformat()
        if "lhm" not in aperti and state["irraggiungibile"] >= UNREACHABLE_READINGS:
            open_("lhm", "irraggiungibile",
                  f"⚠️ Non leggo più i sensori del PC da {UNREACHABLE_READINGS * 5} minuti: LibreHardwareMonitor "
                  f"non risponde ({errore or 'errore'}). Controlla che sia aperto sul PC.")
            aperti["lhm"]["dal"] = state.get("irraggiungibile_dal") or now.isoformat()
        elif "lhm" in aperti and due("lhm"):
            remind("lhm", f"⏰ Ancora non leggo i sensori del PC, da {durata(now - _ts(aperti['lhm']['dal']))}.")
        return out
    state["irraggiungibile"] = 0
    state.pop("irraggiungibile_dal", None)
    if "lhm" in aperti:
        close("lhm", "✅ Sensori del PC di nuovo leggibili.")

    by_role: dict[str, list[Sensore]] = {}
    for x in sensori:
        by_role.setdefault(x.ruolo or "", []).append(x)

    # -- temperatures ----------------------------------------------------------------------------------------------
    streaks: dict[str, int] = state["attenzione"]
    for x in sensori:
        if x.ruolo not in NOMI:
            continue
        stato = soglie.classifica(x.ruolo, x.valore)
        if stato is None:
            continue
        key, soglia = f"temp:{x.id}", soglie.SOGLIE[x.ruolo]
        nome, fem = _nome(x)
        streaks[key] = streaks.get(key, 0) + 1 if stato != soglie.OK else 0
        cur = aperti.get(key)
        if stato == soglie.CALDO and (cur is None or cur["livello"] != "caldo"):
            open_(key, "caldo", f"🔥 {nome} a {_n(x.valore)} °C (soglia {_n(soglia.caldo)}). "
                                "Controlla il raffreddamento.")
        elif stato == soglie.ATTENZIONE and cur is None and streaks[key] >= ATTENTION_READINGS:
            open_(key, "attenzione", f"🌡️ {nome} a {_n(x.valore)} °C da {ATTENTION_READINGS * 5} minuti "
                                     f"(attenzione da {_n(soglia.attenzione)} °C).")
        elif cur is not None and x.valore is not None and x.valore < soglia.attenzione - ISTERESI:
            close(key, f"✅ {nome} {'tornata' if fem else 'tornato'} a {_n(x.valore)} °C.")
        elif cur is not None and due(key):
            limite = (f"soglia {_n(soglia.caldo)}" if cur["livello"] == "caldo"
                      else f"attenzione da {_n(soglia.attenzione)} °C")
            remind(key, f"⏰ Ancora: {nome} a {_n(x.valore)} °C ({limite}), "
                        f"da {durata(now - _ts(cur['dal']))}.")
    for key in [k for k in streaks if not streaks[k]]:
        del streaks[key]

    # -- fans ------------------------------------------------------------------------------------------------------
    attive: list[str] = state["ventole_attive"]
    zeros: dict[str, int] = state["zero"]
    gpu_load = next((x.valore for x in by_role.get("gpu_carico", []) if x.valore is not None), None)
    gpu_temp = next((x.valore for x in by_role.get("gpu_core", []) if x.valore is not None), None)
    gpu_busy = (gpu_load or 0) >= GPU_BUSY_LOAD or (gpu_temp or 0) >= GPU_BUSY_TEMP
    for x in by_role.get("ventola_case", []) + by_role.get("gpu_ventola", []):
        if x.valore is None:
            continue
        key, gpu = f"fan:{x.id}", x.ruolo == "gpu_ventola"
        nome = "Ventola della scheda video" if gpu else x.etichetta
        if x.valore > 0:
            if x.id not in attive:
                attive.append(x.id)
            zeros.pop(x.id, None)
            if key in aperti:
                close(key, f"✅ {nome} di nuovo in funzione ({_n(x.valore)} giri/min).")
            continue
        if x.id not in attive:
            continue
        zeros[x.id] = zeros.get(x.id, 0) + 1
        if gpu:
            if key not in aperti and gpu_busy:
                carico = f"carico {_n(gpu_load)} %" + (f", {_n(gpu_temp)} °C" if gpu_temp is not None else "")
                open_(key, "ferma", f"🌀 {nome} ferma (0 giri/min) mentre la scheda lavora ({carico}). "
                                    "Controlla subito.")
            elif key in aperti and not gpu_busy:
                close(key, f"✅ Scheda video a riposo (carico {_n(gpu_load)} %): la ventola ferma ora è normale.")
            elif key in aperti and due(key):
                remind(key, f"⏰ Ancora: {nome} ferma mentre la scheda lavora, "
                            f"da {durata(now - _ts(aperti[key]['dal']))}.")
        elif key not in aperti and zeros[x.id] >= ZERO_READINGS:
            open_(key, "ferma", f"🌀 {nome} ferma (0 giri/min): prima girava. "
                                "Controlla che non sia bloccata o scollegata.")
        elif key in aperti and due(key):
            remind(key, f"⏰ Ancora: {nome} ferma, da {durata(now - _ts(aperti[key]['dal']))}.")
    return out


def componi(avvisi: list[Avviso]) -> tuple[str, str] | None:
    """One Telegram message for a reading's alerts: (level, text), the worst first; None when there is nothing."""
    if not avvisi:
        return None
    ordered = sorted(avvisi, key=lambda a: -LEVELS[a.livello])
    return ordered[0].livello, "\n".join([TITLE, *(a.testo for a in ordered)])
