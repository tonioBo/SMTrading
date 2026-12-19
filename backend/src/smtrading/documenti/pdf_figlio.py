"""The child process that opens a PDF nobody vouches for (`documenti.pdf` starts it; never imported by the program).

Run as a file with `python -I` and an empty environment. Before the first byte of the PDF is read it sets its own
limits (memory, CPU time, no file written) and shuts itself in (`chiudi`): from then on the kernel refuses every
system call that is not in CONCESSE, so that hostile code running in here could still compute and answer, but not open
a file (the parent's environment in /proc is one), make a connection, start a program or touch another process. If the
cage does not close, nothing is read.

The PDF comes on stdin, the answer goes out on stdout as JSON lines: {"pronto": true} when the cage is closed, then
{"pagine": N} (or {"errore": protetto | rotto}), then a line per page. With the order `da`: {"n", "testo", "prio",
"invisibili"} for each page from that one ("testo": null when it could not be read), only the words that can be seen
on the page drawn; with the order `immagini`: {"n", "immagine": base64 JPEG | null} for those pages. pypdfium2's PDFium
is built without JavaScript and XFA, and no form is initialised. Only the standard library, pypdfium2 and Pillow."""

import base64
import ctypes
import io
import json
import os
import platform
import resource
import struct
import sys

LATO = 1700  # the longest side of a page given to the vision model, in pixels
LATO_PROVA = 1600  # of the drawing that tells which words can be seen
SENZA_TESTO = 20  # characters: under this a page has no text (a page number at most); `documenti.visione` has the same
AREA_FIGURA = 0.15  # images this big together (share of the page) are a figure, not a logo
SEGNI = 0.005  # share of a page without text that is not background: less than this is a rule or a small logo
CIFRE_DIAPOSITIVA = 8  # a landscape page with fewer digits has no figures worth a look
CARATTERI_PER_CIFRA = 15  # characters for each digit: a slide with more is words (a disclaimer), not figures
MAX_OGGETTI = 3000
MAX_TESTO_PAGINA = 20_000  # as much as `protezione.schemi` reads whole
CONTRASTO = 40  # of 255: a word that changes the page less than this cannot be read
COPERTA = 0.08  # share of a character's box that must change

ARCHITETTURA = platform.machine()
# x86_64 only (the machine of the program): elsewhere the cage does not close and no PDF is read
CONCESSE = {
    "x86_64": (0xC000003E, (
        0, 1, 3, 5, 8,  # read, write, close, fstat, lseek
        9, 10, 11, 12, 25, 28,  # mmap, mprotect, munmap, brk, mremap, madvise
        13, 14, 15, 131,  # rt_sigaction, rt_sigprocmask, rt_sigreturn, sigaltstack
        24, 39, 186, 202,  # sched_yield, getpid, gettid, futex
        35, 96, 201, 228, 230,  # nanosleep, gettimeofday, time, clock_gettime, clock_nanosleep
        60, 231, 318)),  # exit, exit_group, getrandom
}


def limiti(memoria: int, cpu_s: int) -> None:
    resource.setrlimit(resource.RLIMIT_AS, (memoria, memoria))
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_s, cpu_s))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def chiudi() -> None:
    """The kernel's filter on system calls (seccomp), for good: any other call fails with EPERM. Raises when it cannot."""
    arch, concesse = CONCESSE[ARCHITETTURA]

    def istr(codice: int, k: int, vero: int = 0, falso: int = 0) -> bytes:
        return struct.pack("HBBI", codice, vero, falso, k)

    carica, uguale, rispondi = 0x20, 0x15, 0x06  # LD|W|ABS, JMP|JEQ|K, RET|K
    si, no, muori = 0x7FFF0000, 0x00050000 | 1, 0x80000000  # ALLOW, ERRNO(EPERM), KILL_PROCESS
    n = len(concesse)
    prog = [istr(carica, 4), istr(uguale, arch, 1, 0), istr(rispondi, muori), istr(carica, 0)]
    prog += [istr(uguale, nr, n - i, 0) for i, nr in enumerate(concesse)]
    prog += [istr(rispondi, no), istr(rispondi, si)]

    class Programma(ctypes.Structure):
        _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_char_p)]

    libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong]
    filtro = Programma(len(prog), b"".join(prog))
    if libc.prctl(38, 1, None, 0, 0) or libc.prctl(22, 2, ctypes.addressof(filtro), 0, 0):  # NO_NEW_PRIVS, SECCOMP
        raise OSError(ctypes.get_errno(), "seccomp")
    try:  # the proof, on what matters most
        os.close(os.open("/proc/self/environ", os.O_RDONLY))
    except PermissionError:
        return
    raise OSError("the cage is open")


def priorita(testo: str, larga: float, alta: float, figura: float, prima: bool) -> int:
    """0 a page without text whose figure must be seen, 1 a slide with figures, 2 a page of text with a large image, or
    the cover of a presentation; -1 its text is enough."""
    if figura >= AREA_FIGURA and len(testo.strip()) < SENZA_TESTO:
        return 2 if prima and larga > alta else 0
    cifre = sum(c.isdigit() for c in testo)
    if larga > alta and cifre >= CIFRE_DIAPOSITIVA and cifre * CARATTERI_PER_CIFRA >= len(testo):
        return 2 if prima else 1
    return 2 if figura >= AREA_FIGURA else -1


def _figura(oggetti, larga: float, alta: float) -> float:
    """The share of the page covered by its images together."""
    somma = 0.0
    for o in oggetti[:MAX_OGGETTI]:
        try:
            x0, y0, x1, y1 = o.get_bounds()
        except Exception:  # noqa: BLE001, S112  an object without bounds
            continue
        w = max(0.0, min(x1, larga) - max(x0, 0.0))
        h = max(0.0, min(y1, alta) - max(y0, 0.0))
        somma += w * h / (larga * alta)
    return min(1.0, somma)


def _segni(grigia) -> float:
    """The share of a drawing that is not its background (its most common grey)."""
    h = grigia.histogram()
    fondo = max(range(256), key=h.__getitem__)
    return sum(n for g, n in enumerate(h) if abs(g - fondo) > 24) / max(1, sum(h))


def _disegna(pagina, lato: int):
    im = pagina.render(scale=lato / max(pagina.get_size())).to_pil()
    return im.convert("RGB")


def _visibile(pagina, tp, raw, cambia) -> tuple[str, int]:
    """(the text of the page without the words nobody can see, how many those are). `cambia`: an L picture, 255 where
    the page is different without its text."""
    largo, alto = cambia.size
    lati = [ctypes.c_double() for _ in range(4)]  # left, right, bottom, top
    x, y = ctypes.c_int(), ctypes.c_int()

    def riquadro(i: int) -> tuple[int, int, int, int] | None:
        if not raw.FPDFText_GetCharBox(tp, i, *lati):
            return None
        sx, dx, giu, su = (v.value for v in lati)
        raw.FPDF_PageToDevice(pagina, 0, 0, largo, alto, 0, sx, su, x, y)
        x0, y0 = x.value, y.value
        raw.FPDF_PageToDevice(pagina, 0, 0, largo, alto, 0, dx, giu, x, y)
        q = (max(0, min(x0, x.value)), max(0, min(y0, y.value)),
             min(largo, max(x0, x.value) + 1), min(alto, max(y0, y.value) + 1))
        return q if q[2] > q[0] and q[3] > q[1] else None

    def si_vede(i: int) -> bool:
        q = riquadro(i)
        if q is None:
            return False
        h = cambia.crop(q).histogram()
        return h[255] >= COPERTA * (q[2] - q[0]) * (q[3] - q[1])

    fuori: list[str] = []
    parola: list[str] = []
    vista, invisibili = True, 0

    def fine() -> None:
        nonlocal parola, vista, invisibili
        if parola and vista:
            fuori.extend(parola)
        elif parola:
            invisibili += 1
        parola, vista = [], True

    for i in range(min(tp.count_chars(), MAX_TESTO_PAGINA)):
        u = raw.FPDFText_GetUnicode(tp, i)
        c = "-" if u in (0x02, 0xFFFE) else chr(u) if 0 < u < 0x110000 and not 0xD800 <= u < 0xE000 else ""
        if not c or c.isspace():
            fine()
            fuori.append(c or " ")
            continue
        parola.append(c)
        # one letter or digit hidden is enough to change a figure: the word goes
        if vista and c.isalnum() and not si_vede(i):
            vista = False
    fine()
    return "".join(fuori), invisibili


def leggi_pagina(doc, i: int, raw, image_chops) -> dict:
    p = doc[i]
    larga, alta = p.get_size()
    figura = _figura(list(p.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE])), larga, alta)
    tp = p.get_textpage()  # before: the text switched off is not in it
    intera = _disegna(p, LATO_PROVA)
    testi = list(p.get_objects(filter=[raw.FPDF_PAGEOBJ_TEXT]))
    for o in testi:
        raw.FPDFPageObj_SetIsActive(o, False)
    senza = _disegna(p, LATO_PROVA) if testi else intera
    r, g, b = image_chops.difference(intera, senza).split()
    cambia = image_chops.lighter(image_chops.lighter(r, g), b).point([255 if v >= CONTRASTO else 0 for v in range(256)])
    testo, invisibili = _visibile(p, tp, raw, cambia)
    if len(testo.strip()) < SENZA_TESTO:  # a scan in strips, a page all drawn: whatever there is to see
        figura = 1.0 if _segni(senza.convert("L")) >= SEGNI else 0.0
    return {"n": i + 1, "testo": testo, "prio": priorita(testo, larga, alta, figura, i == 0), "invisibili": invisibili}


def scrivi(d: dict) -> None:
    sys.stdout.write(json.dumps(d) + "\n")
    sys.stdout.flush()  # line by line: a page that kills this process costs only itself


def lavora(ordini: dict, pdfium, raw, image_chops) -> None:
    dati = sys.stdin.buffer.read()
    try:
        doc = pdfium.PdfDocument(dati)
        totale = len(doc)
    except Exception as e:  # noqa: BLE001
        scrivi({"errore": "protetto" if "password" in str(e).lower() else "rotto"})
        return
    scrivi({"pagine": totale})
    if "immagini" in ordini:
        for n in ordini["immagini"]:
            try:
                buf = io.BytesIO()
                _disegna(doc[n - 1], LATO).save(buf, "JPEG", quality=90)
                scrivi({"n": n, "immagine": base64.b64encode(buf.getvalue()).decode()})
            except Exception:  # noqa: BLE001  not drawn: its text, if any, stays
                scrivi({"n": n, "immagine": None})
        return
    for i in range(ordini["da"] - 1, min(totale, ordini["max_pagine"])):
        try:
            scrivi(leggi_pagina(doc, i, raw, image_chops))
        except Exception:  # noqa: BLE001  a broken page never hides the others
            scrivi({"n": i + 1, "testo": None, "prio": -1, "invisibili": 0})


def main() -> None:
    ordini = json.loads(sys.argv[1])
    os.nice(10)  # the worker checks its stops meanwhile
    with open("/proc/self/oom_score_adj", "w") as f:  # short of memory, the kernel takes this process, never the worker
        f.write("1000")
    limiti(ordini["memoria"], ordini["cpu_s"])
    import pypdfium2 as pdfium
    from PIL import Image, ImageChops
    from pypdfium2 import raw

    # everything that would be loaded from disk later: the cage opens no file
    Image.new("RGB", (8, 8)).save(io.BytesIO(), "JPEG", quality=90)
    pdfium.PdfDocument.new().new_page(8, 8).render().to_pil()
    chiudi()
    scrivi({"pronto": True})
    lavora(ordini, pdfium, raw, ImageChops)


if __name__ == "__main__":
    main()
