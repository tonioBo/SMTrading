"""Text preparation: light normalisation and splitting into paragraphs and sentences."""

import re

# Abbreviations that end with a dot but do not end a sentence.
_ABBREVIAZIONI = {
    "dott", "dr", "sig", "sigg", "sig.ra", "prof", "ing", "avv", "ecc", "es", "pag", "n", "nr",
    "art", "mln", "mld", "mrd", "spa", "s.p.a", "inc", "corp", "ltd", "co", "vs", "st", "mr", "mrs",
}

_FINE_FRASE = re.compile(r"(?<=[.!?…])[\"»”')\]]*\s+(?=[\"«“'(\[]?[A-ZÀ-ÖØ-Þ0-9])")
_PARAGRAFI = re.compile(r"\n\s*\n+")


def normalizza(testo: str) -> str:
    """Tidy the text so espeak reads it well in Italian."""
    t = testo.replace("\r\n", "\n").replace("\r", "\n")
    t = re.sub(r"\bS\s*&\s*P\b", "esse and pi", t)  # as Italians say it
    t = re.sub(r"(\w)\s*&\s*(\w)", r"\1 and \2", t)
    t = re.sub(r"(\d)\s*%", r"\1 per cento", t)
    t = re.sub(r"\$\s*(\d+(?:[.,]\d+)*)", r"\1 dollari", t)
    t = re.sub(r"€\s*(\d+(?:[.,]\d+)*)", r"\1 euro", t)
    t = t.replace("€", " euro ").replace("$", " dollari ")
    t = re.sub(r"[*_#`~|<>]+", " ", t)  # stray markdown
    t = re.sub(r"[ \t]+", " ", t)
    return t.strip()


def _ultima_parola(pezzo: str) -> str:
    m = re.search(r"(\S+)\.\W*$", pezzo)
    return m.group(1).lower().lstrip("(«\"'") if m else ""


def dividi_frasi(paragrafo: str) -> list[str]:
    """Split one paragraph into sentences, keeping abbreviations and decimals together."""
    paragrafo = " ".join(paragrafo.split())
    if not paragrafo:
        return []
    pezzi = _FINE_FRASE.split(paragrafo)
    frasi: list[str] = []
    for p in pezzi:
        p = p.strip()
        if not p:
            continue
        if frasi and _ultima_parola(frasi[-1]) in _ABBREVIAZIONI:
            frasi[-1] = f"{frasi[-1]} {p}"
        else:
            frasi.append(p)
    return frasi


def dividi(testo: str) -> list[list[str]]:
    """Normalise and split into paragraphs, each a list of sentences (empty ones dropped)."""
    paragrafi = []
    for par in _PARAGRAFI.split(normalizza(testo)):
        frasi = dividi_frasi(par)
        if frasi:
            paragrafi.append(frasi)
    return paragrafi


def raggruppa(frasi: list[str], massimo: int = 350) -> list[str]:
    """Join consecutive sentences into pieces of at most `massimo` characters (joined by one space), in order.
    A sentence is never cut (so neither is a number): one longer than `massimo` is a piece of its own, whole.
    VoxCPM2 reads a long text in one call badly (prova vera 17/12: wrong numbers in a 1.768-character paragraph)."""
    gruppi: list[str] = []
    for f in frasi:
        if gruppi and len(gruppi[-1]) + 1 + len(f) <= massimo:
            gruppi[-1] = f"{gruppi[-1]} {f}"
        else:
            gruppi.append(f)
    return gruppi
