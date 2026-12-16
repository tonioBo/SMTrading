"""The client of the `voce` service (its own container, see voce/README in the compose file): the script's segments
in, the finished MP3 out (sigla, voice, stingers, music bed, loudness at about -16 LUFS). CPU synthesis takes a few
minutes for an episode: one call at a time, a long timeout. Failures are `VoceError` with an Italian message."""

import json
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

import httpx

TIMEOUT_S = 900.0
CONNECT_S = 5.0


class VoceError(Exception):
    pass


@dataclass
class Audio:
    mp3: bytes
    durata_s: Decimal | None
    segmenti_s: dict | None


async def episodio(http: httpx.AsyncClient, base_url: str, edizione: str, segmenti: list[dict[str, str]],
                   *, seed: int = 0, motore: str | None = None, timeout_s: float = TIMEOUT_S) -> Audio:
    """`motore` None: the service's default (Kokoro), the request exactly as before; «voxcpm2»: the voice B."""
    body: dict = {"edizione": edizione, "seed": seed, "segmenti": segmenti}
    if motore is not None:
        body["motore"] = motore
    try:
        r = await http.post(f"{base_url.rstrip('/')}/episodio", json=body,
                            timeout=httpx.Timeout(timeout_s, connect=CONNECT_S))
    except httpx.HTTPError as e:
        raise VoceError(f"servizio voce non raggiungibile ({type(e).__name__})") from None
    if r.status_code != 200:
        raise VoceError(f"servizio voce: HTTP {r.status_code} {r.text[:200]}")
    if not r.content or r.headers.get("content-type", "").split(";")[0] != "audio/mpeg":
        raise VoceError("servizio voce: risposta senza audio")
    try:
        durata = Decimal(r.headers.get("x-durata-secondi", ""))
    except (InvalidOperation, ValueError):
        durata = None
    try:
        segs = json.loads(r.headers.get("x-segmenti-secondi") or "null")
    except ValueError:
        segs = None
    return Audio(r.content, durata, segs if isinstance(segs, dict) else None)


async def salute(http: httpx.AsyncClient, base_url: str) -> bool:
    try:
        r = await http.get(f"{base_url.rstrip('/')}/salute", timeout=httpx.Timeout(5.0, connect=CONNECT_S))
    except httpx.HTTPError:
        return False
    return r.status_code == 200
