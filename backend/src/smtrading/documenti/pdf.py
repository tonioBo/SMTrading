"""A company's PDF as pages of text and, for the pages that need eyes, pictures (E22 punto 3, 19/12).

The file is not trusted: it is opened only by a child process (`pdf_figlio`) with an empty environment, limits on
memory, CPU, time, pages and output, and a filter of the kernel that leaves it no file, no connection and no other
process. The child answers a line per page: a page that is too slow or makes it crash costs only itself
(`Pdf.non_lette`), the reading goes on after it.

PdfNonLeggibile: this PDF cannot be read, ever. PdfGuasto: it was not read this time, and it may be our fault (the
child did not start, was killed, ran out of time): worth asking again a few times.

Text: only the words that can be seen on the page (white on white, or the hidden text layer of a scan, are counted and
left out). Pictures: only the pages without text, the slides and the pages with a large figure, at most `max_immagini`
(pages without text first)."""

import asyncio
import base64
import contextlib
import json
import logging
import sys
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

MAX_BYTES = 20_000_000
MAX_PAGINE = 80
MAX_IMMAGINI = 8  # per PDF: about 45 s each on the card
MAX_TESTO = 128_000  # characters of a document's PDFs: as much as the model is asked to read (8 pieces of 16,000)
TEMPO_S = 60.0
AVVIO_S = 20.0  # for the child to be ready
PAGINA_S = 10.0  # for a page
RIPARTENZE = 3  # children started again after a page that stopped one
CPU_S = 45
MEMORIA = 1_500_000_000
MAX_USCITA = 40_000_000
MAX_RIGA = 8_000_000
FIGLIO = Path(__file__).with_name("pdf_figlio.py")


class PdfNonLeggibile(ValueError):
    """Why this PDF cannot be read, in plain Italian."""


class PdfNonScaricato(PdfNonLeggibile):
    """The site did not give it this time: worth asking again."""


class PdfGuasto(PdfNonLeggibile):
    """Not read this time, and not surely for what is written in it: worth asking again a few times."""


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
    non_lette: list[int] = field(default_factory=list)  # pages too slow, or that stopped the child
    parole_invisibili: int = 0
    troncato: bool = False  # text left out: over MAX_TESTO


class _Fermo(Exception):
    """The child stopped, or was too slow, before its last line."""


def ordini_testi(da: int = 1, *, max_pagine: int = MAX_PAGINE, memoria: int = MEMORIA) -> str:
    return json.dumps({"memoria": memoria, "cpu_s": CPU_S, "max_pagine": max_pagine, "da": da})


def _ordini_immagini(pagine: list[int], memoria: int) -> str:
    return json.dumps({"memoria": memoria, "cpu_s": CPU_S, "immagini": pagine})


async def _scrivi(p: asyncio.subprocess.Process, dati: bytes) -> None:
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):  # the child went away: its answer says why
        p.stdin.write(dati)
        await p.stdin.drain()
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
        p.stdin.close()


async def _righe(p: asyncio.subprocess.Process) -> AsyncIterator[dict[str, Any]]:
    """The child's lines, never trusted: hostile code may have written them."""
    resto, totale = bytearray(), 0
    while chunk := await p.stdout.read(1 << 16):
        totale += len(chunk)
        resto += chunk
        if totale > MAX_USCITA or len(resto) > MAX_RIGA:
            raise PdfNonLeggibile("PDF troppo pesante da leggere")
        if b"\n" not in chunk:
            continue
        *intere, ultima = resto.split(b"\n")
        resto = bytearray(ultima)
        for r in intere:
            try:
                d = json.loads(r)
            except (ValueError, RecursionError):
                raise _Fermo from None
            if not isinstance(d, dict):
                raise _Fermo
            yield d


async def _figlio(dati: bytes, ordini: str) -> AsyncIterator[dict[str, Any]]:
    """The lines after «pronto» of one child: {"pagine": N} first. PdfGuasto when it does not start, _Fermo when it
    stops or is slow on a page."""
    try:
        p = await asyncio.create_subprocess_exec(
            sys.executable, "-I", str(FIGLIO), ordini, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, env={})
    except OSError as e:
        log.warning("documenti: the PDF reader cannot be started (%s)", type(e).__name__)
        raise PdfGuasto("il lettore dei PDF non è partito") from None
    scrive = asyncio.create_task(_scrivi(p, dati))
    righe = _righe(p)
    try:
        try:
            async with asyncio.timeout(AVVIO_S):
                prima = await anext(righe, None)
        except (TimeoutError, _Fermo):
            prima = None
        if prima is None or not ("pronto" in prima or "errore" in prima):
            log.warning("documenti: the PDF reader did not start")
            raise PdfGuasto("il lettore dei PDF non è partito")
        if "errore" in prima:
            yield prima
            return
        while True:
            try:
                async with asyncio.timeout(PAGINA_S):
                    riga = await anext(righe, None)
            except TimeoutError:
                raise _Fermo from None
            if riga is None:
                async with asyncio.timeout(PAGINA_S):
                    if await p.wait() != 0:
                        raise _Fermo
                return
            yield riga
    finally:
        scrive.cancel()
        await righe.aclose()
        # kills it and closes the pipes, whoever else holds them: `wait` alone would last as long as they do
        p._transport.close()  # type: ignore[attr-defined]
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(5):
                await p.wait()


def _intero(v: Any, minimo: int, massimo: int) -> int:
    if type(v) is not int or not minimo <= v <= massimo:
        raise _Fermo
    return v


async def _testi(dati: bytes, doc: Pdf, prio: dict[int, int], max_pagine: int, memoria: int) -> None:
    """Fills `doc` a page at a time (what is read stays, whatever happens after)."""
    prossima, ripartenze, usati = 1, 0, 0
    while True:
        figlio = _figlio(dati, ordini_testi(prossima, max_pagine=max_pagine, memoria=memoria))
        try:
            async with contextlib.aclosing(figlio):
                testa = await anext(figlio, {})
                if testa.get("errore") == "protetto":
                    raise PdfNonLeggibile("PDF protetto da password")
                if "errore" in testa or testa.get("pagine") == 0:
                    raise PdfNonLeggibile("PDF rotto o senza pagine")
                doc.totale = _intero(testa.get("pagine"), 1, 1_000_000)
                ultima = min(doc.totale, max_pagine)
                async for r in figlio:
                    n = _intero(r.get("n"), prossima, prossima)
                    if n > ultima:
                        raise _Fermo
                    prossima += 1
                    testo = r.get("testo")
                    if not isinstance(testo, str):
                        doc.non_lette.append(n)
                        continue
                    testo = testo.encode("utf-8", "replace").decode().replace("\x00", " ")  # what Postgres refuses
                    doc.parole_invisibili += _intero(r.get("invisibili"), 0, 1_000_000)
                    if usati >= MAX_TESTO and testo.strip():
                        testo, doc.troncato = "", True
                    usati += len(testo)
                    prio[n] = _intero(r.get("prio"), -1, 2)
                    doc.pagine.append(Pagina(n, testo, da_vedere=prio[n] >= 0))
            if prossima > ultima:
                return
        except _Fermo:
            pass
        if not doc.totale:  # it never came to the pages: the file, or a machine without memory or time
            log.warning("documenti: the PDF reader stopped before the first page")
            raise PdfGuasto("PDF rotto o troppo pesante da leggere")
        if prossima <= min(doc.totale, max_pagine):
            doc.non_lette.append(prossima)
            prossima += 1
        ripartenze += 1
        if prossima > min(doc.totale, max_pagine) or ripartenze > RIPARTENZE:
            return


async def _immagini(dati: bytes, doc: Pdf, scelte: list[int], memoria: int) -> None:
    per_n = {p.n: p for p in doc.pagine}
    for _ in range(RIPARTENZE + 1):
        if not scelte:
            return
        figlio = _figlio(dati, _ordini_immagini(scelte, memoria))
        with contextlib.suppress(_Fermo):
            async with contextlib.aclosing(figlio):
                await anext(figlio, None)
                async for r in figlio:
                    n = _intero(r.get("n"), 1, MAX_PAGINE)
                    if not scelte or n != scelte[0]:
                        raise _Fermo
                    scelte = scelte[1:]
                    if isinstance(r.get("immagine"), str):
                        with contextlib.suppress(ValueError):
                            per_n[n].immagine = base64.b64decode(r["immagine"], validate=True)
        scelte = scelte[1:]  # the one that stopped it


async def leggi(dati: bytes, *, max_immagini: int = MAX_IMMAGINI, max_pagine: int = MAX_PAGINE,
                tempo_s: float = TEMPO_S, memoria: int = MEMORIA) -> Pdf:
    if len(dati) > MAX_BYTES:
        raise PdfNonLeggibile(f"PDF troppo grande (oltre {MAX_BYTES // 1_000_000} MB)")
    if b"%PDF-" not in dati[:1024]:
        raise PdfNonLeggibile("il file non è un PDF")
    doc, prio = Pdf(0), {}
    tempo_finito = False
    try:
        async with asyncio.timeout(tempo_s):
            await _testi(dati, doc, prio, max_pagine, memoria)
            scelte = sorted((k, n) for n, k in prio.items() if k >= 0)[:max(0, max_immagini)]
            try:
                await _immagini(dati, doc, [n for _, n in scelte], memoria)
            except PdfNonLeggibile as e:  # the text is there: the pages stay «da vedere», not drawn
                log.info("documenti: pages not drawn (%s)", e)
    except TimeoutError:
        tempo_finito = True
    if not doc.totale:
        raise PdfGuasto("PDF troppo lento da leggere")
    viste = {p.n for p in doc.pagine} | set(doc.non_lette)
    doc.non_lette += [n for n in range(1, min(doc.totale, max_pagine) + 1) if n not in viste]
    if not doc.pagine:
        raise PdfGuasto("PDF troppo lento da leggere" if tempo_finito else "PDF rotto o troppo pesante da leggere")
    return doc
