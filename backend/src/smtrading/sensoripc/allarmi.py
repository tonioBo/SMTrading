"""The Telegram alerts of «Sensori del PC» (pure): what to tell the owner after each reading.

Conditions (one alert when it starts, a reminder at most every REMINDER_EVERY while it lasts, one «✅» when it ends):

- `temp:<sensor>` a temperature with a threshold (soglie.SOGLIE; the CPU's «Core Max» is not told apart from the
  package): «caldo» at once; «attenzione» once it has lasted ATTENTION_FOR (15 minutes); an «attenzione» condition
  that becomes «caldo» is told again. It ends ISTERESI °C under the attention threshold.
- `fan:<sensor>` a case fan seen spinning that has read 0 RPM for ZERO_FOR (2 minutes); the GPU's fan only while the
  card's core is at GPU_FAN_HOT °C or more, for ZERO_FOR too. Owner 11/12 (a false alarm at 92 % load and 38 °C): the
  card stops its fan on purpose until about 50-60 °C (zero-RPM mode), even under load, so the load does not count. It
  ends when the fan spins again or the core is ISTERESI °C under GPU_FAN_HOT; without a core reading nothing is told.
- `lhm` LibreHardwareMonitor unreachable for UNREACHABLE_FOR (15 minutes).

The durations are times, not counts of readings: each condition keeps when it was first seen (`dal`) and last seen
(`visto`), so the meaning does not change with the job's interval (every minute since 11/12, every 5 before). A
streak not seen for more than MAX_GAP (the worker was down) starts again: a stale «dal» never fires an alert at once.

While the reader is unreachable the other conditions are kept as they are (never resolved by a failed read). The
state is plain JSON (kept in `app_settings`, it survives a restart; a state of the older reading-count kind is
read as empty streaks)."""

import copy
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from smtrading.sensoripc import soglie
from smtrading.sensoripc.lettura import Sensore

REMINDER_EVERY = timedelta(hours=2)
ATTENTION_FOR = timedelta(minutes=15)
ZERO_FOR = timedelta(minutes=2)
UNREACHABLE_FOR = timedelta(minutes=15)
MAX_GAP = timedelta(minutes=10)
ISTERESI = 2.0
GPU_FAN_HOT = 60.0  # °C of the GPU core from which its stopped fan is a problem (web: sensori.GPU_FAN_HOT)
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
    """`irraggiungibile`: the unreachable streak ({} or {dal, visto}); `attenzione` / `zero`: {key: {dal, visto}}
    of the temperatures not ok and of the stopped fans; `ventole_attive`: the fans seen spinning; `aperti`: the
    conditions alerted and not yet ended."""
    return {"irraggiungibile": {}, "attenzione": {}, "zero": {}, "ventole_attive": [], "aperti": {}}


def _streak_ok(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    for k in ("dal", "visto"):
        try:
            datetime.fromisoformat(value.get(k))
        except (TypeError, ValueError):
            return False
    return True


def load(raw: Any) -> dict[str, Any]:
    state = fresh_state()
    if not isinstance(raw, dict):
        return state
    for key, default in fresh_state().items():
        value = raw.get(key, default)
        if type(value) is not type(default):
            value = default
        state[key] = copy.deepcopy(value)
    if state["irraggiungibile"] and not _streak_ok(state["irraggiungibile"]):
        state["irraggiungibile"] = {}
    for key in ("attenzione", "zero"):
        state[key] = {k: v for k, v in state[key].items() if _streak_ok(v)}
    return state


def _ts(value: Any, default: datetime | None = None) -> datetime:
    try:
        ts = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return default or datetime.now(UTC)
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


def _continue(streak: dict[str, Any] | None, now: datetime) -> dict[str, Any]:
    """The streak seen again at `now` (a new one when there was none or it was last seen more than MAX_GAP ago)."""
    if not streak or now - _ts(streak.get("visto"), now) > MAX_GAP:
        return {"dal": now.isoformat(), "visto": now.isoformat()}
    return {**streak, "visto": now.isoformat()}


def lasted(streak: dict[str, Any], now: datetime) -> timedelta:
    return now - _ts(streak.get("dal"), now)


def minuti(delta: timedelta) -> int:
    return max(0, int(delta.total_seconds() // 60))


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
        blind = state["irraggiungibile"] = _continue(state["irraggiungibile"], now)
        if "lhm" not in aperti and lasted(blind, now) >= UNREACHABLE_FOR:
            open_("lhm", "irraggiungibile",
                  f"⚠️ Non leggo più i sensori del PC da {minuti(lasted(blind, now))} minuti: LibreHardwareMonitor "
                  f"non risponde ({errore or 'errore'}). Controlla che sia aperto sul PC.")
            aperti["lhm"]["dal"] = blind["dal"]
        elif "lhm" in aperti and due("lhm"):
            remind("lhm", f"⏰ Ancora non leggo i sensori del PC, da {durata(now - _ts(aperti['lhm']['dal']))}.")
        return out
    state["irraggiungibile"] = {}
    if "lhm" in aperti:
        close("lhm", "✅ Sensori del PC di nuovo leggibili.")

    by_role: dict[str, list[Sensore]] = {}
    for x in sensori:
        by_role.setdefault(x.ruolo or "", []).append(x)

    # -- temperatures ----------------------------------------------------------------------------------------------
    streaks: dict[str, dict[str, Any]] = state["attenzione"]
    seen: set[str] = set()
    for x in sensori:
        if x.ruolo not in NOMI:
            continue
        stato = soglie.classifica(x.ruolo, x.valore)
        if stato is None:
            continue
        key, soglia = f"temp:{x.id}", soglie.SOGLIE[x.ruolo]
        nome, fem = _nome(x)
        if stato != soglie.OK:
            streaks[key] = _continue(streaks.get(key), now)
            seen.add(key)
        cur = aperti.get(key)
        if stato == soglie.CALDO and (cur is None or cur["livello"] != "caldo"):
            open_(key, "caldo", f"🔥 {nome} a {_n(x.valore)} °C (soglia {_n(soglia.caldo)}). "
                                "Controlla il raffreddamento.")
        elif stato == soglie.ATTENZIONE and cur is None and lasted(streaks[key], now) >= ATTENTION_FOR:
            open_(key, "attenzione", f"🌡️ {nome} a {_n(x.valore)} °C da {minuti(lasted(streaks[key], now))} "
                                     f"minuti (attenzione da {_n(soglia.attenzione)} °C).")
        elif cur is not None and x.valore is not None and x.valore < soglia.attenzione - ISTERESI:
            close(key, f"✅ {nome} {'tornata' if fem else 'tornato'} a {_n(x.valore)} °C.")
        elif cur is not None and due(key):
            limite = (f"soglia {_n(soglia.caldo)}" if cur["livello"] == "caldo"
                      else f"attenzione da {_n(soglia.attenzione)} °C")
            remind(key, f"⏰ Ancora: {nome} a {_n(x.valore)} °C ({limite}), "
                        f"da {durata(now - _ts(cur['dal']))}.")
    for key in [k for k in streaks if k not in seen]:
        del streaks[key]

    # -- fans ------------------------------------------------------------------------------------------------------
    attive: list[str] = state["ventole_attive"]
    zeros: dict[str, dict[str, Any]] = state["zero"]
    gpu_load = next((x.valore for x in by_role.get("gpu_carico", []) if x.valore is not None), None)
    gpu_temp = next((x.valore for x in by_role.get("gpu_core", []) if x.valore is not None), None)
    gpu_hot = gpu_temp is not None and gpu_temp >= GPU_FAN_HOT
    gpu_cool = gpu_temp is not None and gpu_temp < GPU_FAN_HOT - ISTERESI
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
        if gpu:
            if gpu_hot:  # the streak counts only while hot: a cool stopped fan is zero-RPM mode
                zeros[x.id] = _continue(zeros.get(x.id), now)
            else:
                zeros.pop(x.id, None)
            if key not in aperti and gpu_hot and lasted(zeros[x.id], now) >= ZERO_FOR:
                carico = f"carico {_n(gpu_load)} %, " if gpu_load is not None else ""
                open_(key, "ferma", f"🌀 {nome} ferma (0 giri/min) con la scheda a {_n(gpu_temp)} °C ({carico}da "
                                    f"{minuti(lasted(zeros[x.id], now))} minuti). Controlla subito.")
            elif key in aperti and gpu_cool:
                close(key, f"✅ Scheda video scesa a {_n(gpu_temp)} °C: la ventola ferma ora è normale.")
            elif key in aperti and due(key):
                remind(key, f"⏰ Ancora: {nome} ferma con la scheda a {_n(gpu_temp)} °C, "
                            f"da {durata(now - _ts(aperti[key]['dal']))}.")
            continue
        zeros[x.id] = _continue(zeros.get(x.id), now)
        if key not in aperti and lasted(zeros[x.id], now) >= ZERO_FOR:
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
