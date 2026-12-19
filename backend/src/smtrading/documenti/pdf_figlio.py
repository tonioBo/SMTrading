"""The child process that opens a PDF nobody vouches for (`documenti.pdf` starts it; never imported by the program).

Run as a file with `python -I`, an empty environment (no key, no password to steal) and its own limits on memory, CPU
time and files written, set here before the first byte is parsed. The PDF comes on stdin, the answer goes out on
stdout as JSON lines: {"pagine": N} (or {"errore": protetto | rotto}), then one line per page read:
{"n", "testo", "immagine": base64 JPEG | null}. pypdfium2's PDFium is built without JavaScript and XFA, and no form is
initialised: nothing written in the file is run. Only the standard library, pypdfium2 and Pillow."""

import base64
import io
import itertools
import json
import resource
import sys

LATO = 1700  # the longest side of a page given to the vision model, in pixels
SENZA_TESTO = 20  # characters: under this a page has no text (a page number at most)
AREA_FIGURA = 0.15  # an image this big (share of the page) is a figure, not a logo
CIFRE_DIAPOSITIVA = 8  # a landscape page with fewer digits has no figures worth a look
CARATTERI_PER_CIFRA = 15  # characters for each digit: a slide with more is words (a disclaimer), not figures
MAX_OGGETTI = 3000
MAX_TESTO_PAGINA = 20_000  # as much as `protezione.schemi` reads whole


def limiti(memoria: int, cpu_s: int) -> None:
    resource.setrlimit(resource.RLIMIT_AS, (memoria, memoria))
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_s, cpu_s))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def priorita(testo: str, larga: float, alta: float, figura: float, prima: bool) -> int:
    """0 a page without text whose figure must be seen, 1 a slide with figures, 2 a page of text with a large image, or
    the cover of a presentation; -1 its text is enough."""
    if figura >= AREA_FIGURA and len(testo.strip()) < SENZA_TESTO:
        return 2 if prima and larga > alta else 0
    cifre = sum(c.isdigit() for c in testo)
    if larga > alta and cifre >= CIFRE_DIAPOSITIVA and cifre * CARATTERI_PER_CIFRA >= len(testo):
        return 2 if prima else 1
    return 2 if figura >= AREA_FIGURA else -1


def _figura(pagina, larga: float, alta: float, tipo_immagine: int) -> float:
    """The share of the page covered by its largest image."""
    best = 0.0
    for o in itertools.islice(pagina.get_objects(filter=[tipo_immagine]), MAX_OGGETTI):
        try:
            x0, y0, x1, y1 = o.get_bounds()
        except Exception:  # noqa: BLE001, S112  an object without bounds
            continue
        w = max(0.0, min(x1, larga) - max(x0, 0.0))
        h = max(0.0, min(y1, alta) - max(y0, 0.0))
        best = max(best, w * h / (larga * alta))
    return best


def main() -> None:
    memoria, cpu_s, max_pagine, max_immagini = (int(a) for a in sys.argv[1:5])
    limiti(memoria, cpu_s)
    import pypdfium2 as pdfium
    from pypdfium2 import raw

    def scrivi(d: dict) -> None:
        sys.stdout.write(json.dumps(d) + "\n")

    dati = sys.stdin.buffer.read()
    try:
        doc = pdfium.PdfDocument(dati)
        totale = len(doc)
    except Exception as e:  # noqa: BLE001
        scrivi({"errore": "protetto" if "password" in str(e).lower() else "rotto"})
        return
    scrivi({"pagine": totale})
    pagine: list[dict] = []
    da_vedere: list[tuple[int, int]] = []
    for i in range(min(totale, max_pagine)):
        try:
            p = doc[i]
            larga, alta = p.get_size()
            testo = p.get_textpage().get_text_bounded()[:MAX_TESTO_PAGINA]
            prio = priorita(testo, larga, alta, _figura(p, larga, alta, raw.FPDF_PAGEOBJ_IMAGE), i == 0)
        except Exception:  # noqa: BLE001  a broken page never hides the others
            pagine.append({"n": i + 1, "testo": "", "immagine": None})
            continue
        if prio >= 0:
            da_vedere.append((prio, i))
        pagine.append({"n": i + 1, "testo": testo, "immagine": None})
    for _prio, i in sorted(da_vedere)[:max_immagini]:
        try:
            p = doc[i]
            im = p.render(scale=LATO / max(p.get_size())).to_pil().convert("RGB")
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=90)
            pagine[i]["immagine"] = base64.b64encode(buf.getvalue()).decode()
        except Exception:  # noqa: BLE001, S112  not drawn: its text, if any, stays
            continue
    for d in pagine:
        scrivi({**d, "da_vedere": any(i == d["n"] - 1 for _, i in da_vedere)})
    sys.stdout.flush()


if __name__ == "__main__":
    main()
