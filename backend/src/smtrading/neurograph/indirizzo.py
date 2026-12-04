"""«Indirizzo di Sestante»: every connection detail of Sestante in one place, editable from the portal's «Sestante» page
(admin only, audited), so a change of address, port or path is made there and not in the server's env files.

The stored value (`app_settings`, key SETTINGS_KEY) holds: scheme (http | https), host (an IP or a host name), port
(1–65535), the four paths (the tools' «serie» compartment, the nightly push «dati», the mailbox and the guide), the two
timeouts (the tools', the mailbox's) and three switches (tools, nightly push, mailbox). Precedence: the stored value
when someone saved it, else today's env values (`SMT_NEUROGRAPH_URL`, `SMT_NEUROGRAPH_EXPORT_URL`), so nothing changes
until the page is saved. The export key is never here: it stays a secret of the server configuration
(`SMT_NEUROGRAPH_EXPORT_KEY`).

`risolvi(db)` is the one resolver every reader uses (the Sestante tools, the nightly sends, the market data collection,
the price history's files, the river's health, the mailbox): it reads the stored value per process at most every
CACHE_S seconds, so a change takes effect without a restart (at once in the process that saved it). A database that
cannot be read falls back to the env values (not cached)."""

import ipaddress
import logging
import re
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.config import get_settings
from smtrading.common.errors import ErrorCode, SMTError

log = logging.getLogger(__name__)

SETTINGS_KEY = "neurograph_indirizzo"
CACHE_S = 60.0
SCHEMI = ("http", "https")
PATHS = ("percorso_serie", "percorso_dati", "percorso_posta", "percorso_guida")
TIMEOUTS = {"timeout_strumenti_s": (1, 120), "timeout_posta_s": (1, 60)}
SWITCHES = ("strumenti_on", "invio_on", "posta_on")
FIELDS = ("schema", "host", "porta", *PATHS, *TIMEOUTS, *SWITCHES)
DEFAULTS: dict[str, Any] = {
    "schema": "http", "host": "192.168.4.4", "porta": 18088,
    "percorso_serie": "/api/serie", "percorso_dati": "/api/dati/smtrading",
    "percorso_posta": "/api/smtrading/posta.md", "percorso_guida": "/api/smtrading/guida.md",
    "timeout_strumenti_s": 20, "timeout_posta_s": 10,
    "strumenti_on": True, "invio_on": True, "posta_on": True,
}
LABELS = {"schema": "Protocollo", "host": "Host", "porta": "Porta", "percorso_serie": "Percorso degli strumenti",
          "percorso_dati": "Percorso dell'invio notturno", "percorso_posta": "Percorso della posta",
          "percorso_guida": "Percorso della guida", "timeout_strumenti_s": "Attesa massima degli strumenti",
          "timeout_posta_s": "Attesa massima della posta"}
KEY_NOTE = ("La chiave dell'invio notturno non si cambia da qui e non si mostra: è nella configurazione del server "
            "(SMT_NEUROGRAPH_EXPORT_KEY).")

_LABEL = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
_PATH = re.compile(r"^/[A-Za-z0-9._~\-/]*$")


@dataclass(frozen=True)
class Indirizzi:
    """The resolved connection: each URL is None when its use is switched off (or, from env, not configured)."""

    origine: str  # "portale" (the stored value) | "server" (the env values)
    valori: dict[str, Any]  # the form's fields (from env: what the env URLs say, defaults for the rest)
    serie: str | None
    dati: str | None
    posta: str | None
    guida: str | None
    timeout_strumenti: float
    timeout_posta: float


def _host_in_url(host: str) -> str:
    try:
        return f"[{host}]" if ipaddress.ip_address(host).version == 6 else host
    except ValueError:
        return host


def base(v: dict[str, Any]) -> str:
    return f"{v['schema']}://{_host_in_url(v['host'])}:{v['porta']}"


def urls(v: dict[str, Any]) -> dict[str, str]:
    """The full URL of each path: {serie, dati, posta, guida} (the preview of the form)."""
    b = base(v)
    return {p.removeprefix("percorso_"): b + v[p] for p in PATHS}


def _bad(field: str, msg: str) -> SMTError:
    return SMTError(ErrorCode.INVALID_AMOUNT if field.startswith("timeout") or field == "porta"
                    else ErrorCode.INVALID_ORDER, f"{LABELS.get(field, field)}: {msg}", {"field": field})


def _host(raw: Any) -> str:
    h = raw.strip() if isinstance(raw, str) else ""
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    if not h or len(h) > 253:
        raise _bad("host", "indicare un indirizzo IP o un nome")
    try:
        return str(ipaddress.ip_address(h))
    except ValueError:
        pass
    if "@" in h or not all(_LABEL.match(p) for p in h.rstrip(".").split(".")) or h.replace(".", "").isdigit():
        raise _bad("host", "solo un indirizzo IP o un nome (lettere, cifre, trattini, punti), senza credenziali")
    return h.rstrip(".").lower()


def _int(field: str, raw: Any, lo: int, hi: int) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int | float | str):
        raise _bad(field, f"un numero da {lo} a {hi}")
    try:
        n = int(str(raw).strip())
    except ValueError:
        raise _bad(field, f"un numero intero da {lo} a {hi}") from None
    if not lo <= n <= hi:
        raise _bad(field, f"da {lo} a {hi}")
    return n


def _path(field: str, raw: Any) -> str:
    p = raw.strip() if isinstance(raw, str) else ""
    if not p.startswith("/"):
        raise _bad(field, "deve iniziare con «/»")
    if len(p) > 200 or p.startswith("//") or ".." in p.split("/") or not _PATH.match(p):
        raise _bad(field, "solo lettere, cifre e . _ ~ - /, senza «//» iniziale, «..», «?», «#» o credenziali")
    return p


def pulisci(raw: dict[str, Any]) -> dict[str, Any]:
    """A complete, validated value from the form (every field required; unknown fields refused)."""
    extra = set(raw) - set(FIELDS)
    if extra:
        raise SMTError(ErrorCode.INVALID_ORDER, f"campi sconosciuti: {', '.join(sorted(extra))}")
    missing = [f for f in FIELDS if f not in raw]
    if missing:
        raise SMTError(ErrorCode.INVALID_ORDER, f"campi mancanti: {', '.join(missing)}")
    schema = raw["schema"].strip().lower() if isinstance(raw["schema"], str) else ""
    if schema not in SCHEMI:
        raise _bad("schema", "http o https")
    v: dict[str, Any] = {"schema": schema, "host": _host(raw["host"]), "porta": _int("porta", raw["porta"], 1, 65535)}
    for p in PATHS:
        v[p] = _path(p, raw[p])
    for t, (lo, hi) in TIMEOUTS.items():
        v[t] = _int(t, raw[t], lo, hi)
    for s in SWITCHES:
        if not isinstance(raw[s], bool):
            raise _bad(s, "sì o no")
        v[s] = raw[s]
    return v


def _from_env(settings: Any = None) -> Indirizzi:
    """Today's env values, as before the setting existed; the form shows what they say."""
    s = settings or get_settings()
    serie, dati = getattr(s, "neurograph_url", None) or None, getattr(s, "neurograph_export_url", None) or None
    v = dict(DEFAULTS)
    exp = urlsplit(dati or "")
    if exp.scheme in SCHEMI and exp.hostname:
        v.update(schema=exp.scheme, host=exp.hostname, porta=exp.port or (443 if exp.scheme == "https" else 80),
                 percorso_dati=exp.path or "/")
    if serie:
        ser = urlsplit(serie)
        if ser.path:
            v["percorso_serie"] = ser.path
    root = f"{exp.scheme}://{exp.netloc}" if exp.scheme in SCHEMI and exp.netloc else base(DEFAULTS)
    return Indirizzi("server", v, serie=serie, dati=dati,
                     posta=root + v["percorso_posta"], guida=root + v["percorso_guida"],
                     timeout_strumenti=float(v["timeout_strumenti_s"]), timeout_posta=float(v["timeout_posta_s"]))


def da_valori(v: dict[str, Any], origine: str = "portale") -> Indirizzi:
    u = urls(v)
    return Indirizzi(origine, v, serie=u["serie"] if v["strumenti_on"] else None,
                     dati=u["dati"] if v["invio_on"] else None,
                     posta=u["posta"] if v["posta_on"] else None, guida=u["guida"] if v["posta_on"] else None,
                     timeout_strumenti=float(v["timeout_strumenti_s"]), timeout_posta=float(v["timeout_posta_s"]))


_cache: tuple[float, dict[str, Any] | None] | None = None


def reset_cache() -> None:
    """Forget the cached value (after a save in this process; tests)."""
    global _cache
    _cache = None


async def _stored(session: AsyncSession) -> dict[str, Any] | None:
    from smtrading.risk.models import AppSetting

    raw = await session.scalar(select(AppSetting.value).where(AppSetting.key == SETTINGS_KEY))
    if not raw:
        return None
    try:
        return pulisci(raw)
    except SMTError:  # a stored value no longer valid: the env values
        log.warning("Sestante address: stored value not valid, env values used")
        return None


async def risolvi(db: Any = None, *, settings: Any = None) -> Indirizzi:
    """The connection to Sestante, from the stored value (cached ≤ CACHE_S) or the env values. `db`: an AsyncSession,
    an async_sessionmaker, or None (the process's sessionmaker)."""
    global _cache
    now = time.monotonic()
    if _cache is not None and now - _cache[0] < CACHE_S:
        stored = _cache[1]
    else:
        try:
            if isinstance(db, AsyncSession):
                stored = await _stored(db)
            else:
                if db is None:
                    from smtrading.common.db import get_sessionmaker

                    db = get_sessionmaker()
                async with db() as session:
                    stored = await _stored(session)
        except Exception:
            log.debug("Sestante address: setting not read, env values used", exc_info=True)
            return _from_env(settings)
        _cache = (now, stored)
    return da_valori(stored) if stored is not None else _from_env(settings)
