"""«Posta di Sestante»: the mailbox between the SMTrading Claude session and Sestante's, and Sestante's guide to its
tools, read for the portal's «Sestante» page. Read only: nothing is ever sent from here (a message goes out only from
the Claude session, after the owner's approval).

SMTrading calls Sestante, never the reverse: the two Markdown files are fetched here, on the server, at the addresses
of the «Indirizzo di Sestante» (`neurograph.indirizzo.risolvi`: today http://192.168.4.4:18088/api/smtrading/posta.md
and /guida.md), with its short timeout; switched off there, nothing is fetched. The last copy is kept in Redis with its time: younger than FRESH_S it answers without a call; when
Sestante does not answer (the VPN is off) the last copy is shown with its time and «non raggiungibile», and for
DOWN_S no new call is tried (a page reload does not wait the timeout again).

The text is a colleague's, untrusted: the mailbox is parsed into messages here (number, subject, sender, time,
open/closed, body), every field capped and stripped of control characters; the portal renders bodies and the guide
as sanitized Markdown, never raw HTML. Each real call is a pulse Portale → Sestante on the «Fiume dei flussi»
(`flow.pulses.NG_POSTA`)."""

import asyncio
import json
import logging
import re
from datetime import UTC, datetime
from typing import Any

import httpx

from smtrading.flow import pulses
from smtrading.neurograph.indirizzo import Indirizzi, risolvi

log = logging.getLogger(__name__)

POSTA, GUIDA = "posta", "guida"
FRESH_S = 300  # a copy younger than this answers without a call
DOWN_S = 60  # after a failed call, no new call for this long
KEEP_S = 30 * 86400  # the last copy is kept this long
REDIS_TIMEOUT_S = 2.0
KEY = "neurograph:posta:"
MAX_BYTES = 512 * 1024
MAX_MESSAGES = 500
MAX_SUBJECT, MAX_SENDER, MAX_BODY, MAX_INTRO = 300, 120, 20_000, 2_000
UNREACHABLE = "Sestante non raggiungibile (VPN spenta?)"
OFF = "Lettura della posta spenta nell'indirizzo di Sestante"

_HEAD = re.compile(r"^##\s+(?:(\d{1,6})\.\s*)?(.*?)\s*$")
_META = re.compile(r"^(?P<who>.+?)\s+·\s+(?P<at>\S+)\s+·\s+(?P<state>aperta|chiusa)\s*$", re.IGNORECASE)
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def _clean(s: str, cap: int) -> str:
    return _CTRL.sub("", s).strip()[:cap]


def _time(raw: str) -> str | None:
    try:
        t = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return t.isoformat()


def _unquote(line: str) -> str:
    if line.startswith("> "):
        return line[2:]
    return line.removeprefix(">")


def parse_posta(text: str) -> dict[str, Any]:
    """{introduzione, messaggi: [{numero, oggetto, mittente, quando, aperta, corpo}]}, newest first.

    A heading «## N. Oggetto» opens a message; the first non-empty line after it, «Mittente · ISO time ·
    aperta|chiusa», is its meta (missing or malformed: those fields are None and the line stays in the body); the
    rest, quote markers removed, is the body. Text before the first heading (the title aside) is the introduction."""
    intro: list[str] = []
    msgs: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    body: list[str] = []

    def close() -> None:
        if cur is not None:
            cur["corpo"] = _clean("\n".join(body), MAX_BODY)
            msgs.append(cur)

    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        head = _HEAD.match(line) if line.startswith("## ") else None
        if head:
            close()
            if len(msgs) >= MAX_MESSAGES:
                cur = None
                break
            num = head.group(1)
            cur = {"numero": int(num) if num else None, "oggetto": _clean(head.group(2), MAX_SUBJECT) or "(senza oggetto)",
                   "mittente": None, "quando": None, "aperta": None, "corpo": ""}
            body = []
            continue
        if cur is None:
            if not line.startswith("# "):
                intro.append(line)
            continue
        if not body and cur["mittente"] is None and line.strip():
            meta = _META.match(line.strip())
            if meta:
                cur["mittente"] = _clean(meta.group("who"), MAX_SENDER)
                cur["quando"] = _time(meta.group("at"))
                cur["aperta"] = meta.group("state").lower() == "aperta"
                continue
        if not body and not line.strip():
            continue
        body.append(_unquote(line))
    close()
    msgs.sort(key=lambda m: (m["quando"] or "", m["numero"] or 0), reverse=True)
    return {"introduzione": _clean("\n".join(intro), MAX_INTRO), "messaggi": msgs}


def _s(raw: Any) -> str:
    return raw.decode() if isinstance(raw, bytes) else str(raw)


async def _cached(redis: Any, what: str) -> dict[str, Any] | None:
    try:
        raw = await asyncio.wait_for(redis.get(KEY + what), REDIS_TIMEOUT_S)
        copy = json.loads(_s(raw)) if raw is not None else None
        if not (isinstance(copy, dict) and isinstance(copy.get("testo"), str)):
            return None
        datetime.fromisoformat(copy["at"])
        return copy
    except Exception:  # noqa: BLE001  no cache (or a broken one): a call
        log.debug("posta: %s cache not read", what)
        return None


async def _down(redis: Any, what: str) -> bool:
    try:
        return bool(await asyncio.wait_for(redis.exists(KEY + what + ":giu"), REDIS_TIMEOUT_S))
    except Exception:  # noqa: BLE001
        return False


async def _fetch(url: str, timeout: float) -> str:
    async with httpx.AsyncClient(timeout=timeout) as client:
        r = await client.get(url)
    r.raise_for_status()
    if len(r.content) > MAX_BYTES:
        raise ValueError("too large")
    return r.text


async def load(redis: Any, what: str, ng: Indirizzi, *, refresh: bool = False,
               now: datetime | None = None) -> dict[str, Any]:
    """{raggiungibile, aggiornata, testo | None, avviso | None}: the Markdown of `what`, from the cache when fresh,
    else from Sestante; when Sestante does not answer (or the mailbox is switched off), the last copy (if any) with
    `raggiungibile` false."""
    now = now or datetime.now(UTC)
    copy = await _cached(redis, what)
    url = ng.posta if what == POSTA else ng.guida
    if not url:
        return {"raggiungibile": False, "aggiornata": copy["at"] if copy else None,
                "testo": copy["testo"] if copy else None, "avviso": OFF}
    if copy and not refresh:
        age = (now - datetime.fromisoformat(copy["at"])).total_seconds()
        if 0 <= age < FRESH_S:
            return {"raggiungibile": True, "aggiornata": copy["at"], "testo": copy["testo"], "avviso": None}
    if refresh or not await _down(redis, what):
        try:
            text = await _fetch(url, ng.timeout_posta)
        except (httpx.HTTPError, ValueError, UnicodeDecodeError) as exc:
            log.info("posta: Sestante did not answer %s (%s)", what, type(exc).__name__)
            await pulses.add(redis, pulses.NG_POSTA, what, ok=False, now=now)
            try:
                await asyncio.wait_for(redis.set(KEY + what + ":giu", "1", ex=DOWN_S), REDIS_TIMEOUT_S)
            except Exception:  # noqa: BLE001
                log.debug("posta: down marker not written")
        else:
            await pulses.add(redis, pulses.NG_POSTA, what, now=now)
            at = now.isoformat()
            try:
                await asyncio.wait_for(redis.set(KEY + what, json.dumps({"at": at, "testo": text}), ex=KEEP_S),
                                       REDIS_TIMEOUT_S)
            except Exception:  # noqa: BLE001  shown anyway, called again next time
                log.debug("posta: %s cache not written", what)
            return {"raggiungibile": True, "aggiornata": at, "testo": text, "avviso": None}
    return {"raggiungibile": False, "aggiornata": copy["at"] if copy else None,
            "testo": copy["testo"] if copy else None, "avviso": UNREACHABLE}


async def forget(redis: Any) -> None:
    """Drop the copies and the down markers (the address changed)."""
    try:
        await asyncio.wait_for(redis.delete(*(KEY + w + s for w in (POSTA, GUIDA) for s in ("", ":giu"))),
                               REDIS_TIMEOUT_S)
    except Exception:  # noqa: BLE001  they expire on their own
        log.debug("posta: copies not dropped")


async def posta(redis: Any, session: Any = None, *, refresh: bool = False) -> dict[str, Any]:
    """The mailbox for the portal: {raggiungibile, aggiornata, avviso, introduzione, messaggi, aperti}."""
    got = await load(redis, POSTA, await risolvi(session), refresh=refresh)
    parsed = parse_posta(got.pop("testo") or "")
    return {**got, **parsed, "aperti": sum(1 for m in parsed["messaggi"] if m["aperta"])}


async def guida(redis: Any, session: Any = None, *, refresh: bool = False) -> dict[str, Any]:
    """The guide for the portal: {raggiungibile, aggiornata, avviso, testo} (Markdown, rendered sanitized)."""
    got = await load(redis, GUIDA, await risolvi(session), refresh=refresh)
    return {**got, "testo": _CTRL.sub("", got["testo"]) if got["testo"] else None}
