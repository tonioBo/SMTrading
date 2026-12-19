"""A company's PDF as pages of text and, for the pages that need eyes, pictures (E22 punto 3, 19/12).

The file is not trusted: it is opened only by a child process (`pdf_figlio`) with an empty environment and limits on
memory, CPU, time, pages and output. Whatever happens in there (a broken file, one that asks too much memory, a crash
of the parser) comes back here as PdfNonLeggibile, in plain Italian.

Text when there is some; a picture only for the pages without text, the slides and the pages with a large figure, at
most `max_immagini` (pages without text first)."""

import asyncio
import base64
import contextlib
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

MAX_BYTES = 20_000_000
MAX_PAGINE = 80
MAX_IMMAGINI = 8  # per PDF: about 45 s each on the card
TEMPO_S = 60.0
CPU_S = 45
MEMORIA = 1_500_000_000
MAX_USCITA = 40_000_000
FIGLIO = Path(__file__).with_name("pdf_figlio.py")


class PdfNonLeggibile(ValueError):
    """Why this PDF cannot be read, in plain Italian."""


class PdfNonScaricato(PdfNonLeggibile):
    """The site did not give it this time: worth asking again."""


@dataclass
class Pagina:
    n: int
    testo: str
    immagine: bytes | None = None
    da_vedere: bool = False  # needs eyes, drawn or not (over the limit)


@dataclass
class Pdf:
    totale: int
    pagine: list[Pagina] = field(default_factory=list)  # at most MAX_PAGINE


async def _scrivi(p: asyncio.subprocess.Process, dati: bytes) -> None:
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):  # the child went away: its answer says why
        p.stdin.write(dati)
        await p.stdin.drain()
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
        p.stdin.close()


async def _leggi(p: asyncio.subprocess.Process) -> bytes:
    out = bytearray()
    while chunk := await p.stdout.read(1 << 16):
        out += chunk
        if len(out) > MAX_USCITA:
            raise PdfNonLeggibile("PDF troppo pesante da leggere")
    return bytes(out)


def _pagine(uscita: bytes) -> Pdf:
    righe = [json.loads(r) for r in uscita.splitlines() if r.strip()]
    if not righe:
        raise PdfNonLeggibile("PDF rotto o troppo pesante da leggere")
    if righe[0].get("errore") == "protetto":
        raise PdfNonLeggibile("PDF protetto da password")
    if not righe[0].get("pagine"):
        raise PdfNonLeggibile("PDF rotto o senza pagine")
    if len(righe) == 1:
        raise PdfNonLeggibile("PDF rotto o troppo pesante da leggere")
    return Pdf(int(righe[0]["pagine"]), [
        Pagina(int(r["n"]), str(r["testo"]), base64.b64decode(r["immagine"]) if r["immagine"] else None,
               bool(r["da_vedere"])) for r in righe[1:]])


async def leggi(dati: bytes, *, max_immagini: int = MAX_IMMAGINI, max_pagine: int = MAX_PAGINE,
                tempo_s: float = TEMPO_S, memoria: int = MEMORIA) -> Pdf:
    if len(dati) > MAX_BYTES:
        raise PdfNonLeggibile(f"PDF troppo grande (oltre {MAX_BYTES // 1_000_000} MB)")
    if b"%PDF-" not in dati[:1024]:
        raise PdfNonLeggibile("il file non è un PDF")
    p = await asyncio.create_subprocess_exec(
        sys.executable, "-I", str(FIGLIO), str(memoria), str(CPU_S), str(max_pagine), str(max_immagini),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, env={})
    scrive = asyncio.create_task(_scrivi(p, dati))
    try:
        async with asyncio.timeout(tempo_s):
            uscita = await _leggi(p)
            await p.wait()
    except TimeoutError:
        raise PdfNonLeggibile("PDF troppo lento da leggere") from None
    finally:
        scrive.cancel()
        if p.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                p.kill()
            while await p.stdout.read(1 << 16):  # what it had already written: `wait` ends only after the pipe does
                pass
            await p.wait()
    try:
        return _pagine(uscita)
    except PdfNonLeggibile:
        raise
    except (ValueError, KeyError, TypeError, AttributeError):  # the child stopped halfway through a line
        raise PdfNonLeggibile("PDF rotto o troppo pesante da leggere") from None
