"""The podcast's script, composed by SMTrading from the facts (`Fatti`): every number and fact is written here from
templates, spoken in words (`parole`); the local model only adds two pieces of narration without numbers (`in_breve`,
the opening's summary, and `notizie`, the news told in Italian), already validated by `narrazione`. Without them the
templates say the same things more plainly. Pure.

Segments, in order: apertura → conti → segnali → notizie → chiusura (the voice service puts the sigla before and
after, the music bed under the first and the last, a stinger between them). `sommario` is the written caption of
the Telegram audio (digits, Italian format)."""

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from smtrading.podcast import parole
from smtrading.podcast.edizioni import Edizione
from smtrading.telegram.details import money, pct_text

MAX_OPERAZIONI = 6
MAX_POSIZIONI = 8
MAX_SEGNALI = 4
MAX_DECISIONI = 3
MAX_NOTIZIE_FALLBACK = 5
CAPTION_MAX = 1000

TIPI_PARLATI = {
    "utili": "i conti trimestrali", "stime_guidance": "le stime e le previsioni", "giudizio_analisti": "i giudizi degli analisti",
    "acquisizione_fusione": "un'acquisizione", "capitale_dividendi": "capitale e dividendi", "management": "il management",
    "prodotto_contratto": "prodotti e contratti", "legale_regolatorio": "il fronte legale e regolatorio",
    "macro": "la macroeconomia", "mercato_generale": "il mercato in generale", "altro": "altri temi",
}
ESITI = {"approvata": "approvata", "respinta": "respinta", "sospesa": "sospesa", "modificata": "modificata"}
_CODICI = re.compile(r"\s*\((?:[A-Z]{2,}-\d+|[^)]*\d{2}/\d{2}[^)]*)\)|\b[A-Z]{2,}-\d+\b")
DIREZIONI_PARLATE = {"positiva": "positiva", "negativa": "negativa", "neutra": "neutra"}


@dataclass
class Indice:
    nome: str  # spoken, with its article
    simbolo: str
    pct: Decimal


@dataclass
class Conto:
    nome: str
    pnl_eur: Decimal | None
    pct: Decimal | None


@dataclass
class Posizione:
    simbolo: str
    nome: str  # spoken
    qty: Decimal
    pnl_eur: Decimal
    pct: Decimal | None
    stop: Decimal | None
    valuta: str
    conto: str


@dataclass
class Operazione:
    simbolo: str
    nome: str
    lato: str  # buy | sell
    qty: Decimal
    prezzo: Decimal
    valuta: str
    conto: str


@dataclass
class Segnale:
    simbolo: str
    nome: str
    strategia: str
    scattato: bool


@dataclass
class Decisione:
    testo: str
    esito: str | None


@dataclass
class Notizia:
    titolo: str
    simbolo: str | None
    nome: str | None  # spoken
    tipo: str | None
    direzione: str | None
    grave: bool
    nostra: bool  # held or in watch on a real-money account


@dataclass
class Fatti:
    edizione: Edizione
    giorno: date
    indici: list[Indice] = field(default_factory=list)
    conti: list[Conto] = field(default_factory=list)
    posizioni: list[Posizione] = field(default_factory=list)
    operazioni: list[Operazione] = field(default_factory=list)
    segnali: list[Segnale] = field(default_factory=list)
    decisioni: list[Decisione] = field(default_factory=list)
    notizie: list[Notizia] = field(default_factory=list)
    ordini_aperti: int = 0
    mancanti: list[str] = field(default_factory=list)  # parts that could not be read (logged, told plainly)


@dataclass
class Segmento:
    tipo: str
    testo: str


@dataclass
class Copione:
    titolo: str
    segmenti: list[Segmento]
    sommario: str

    def as_json(self) -> list[dict[str, str]]:
        return [{"tipo": s.tipo, "testo": s.testo} for s in self.segmenti]


def titolo(ed: Edizione, giorno: date) -> str:
    return f"SMTrading · {ed.nome} · {giorno:%d/%m}"


def _join(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " e " + items[-1]


def _conteggio(n: int, uno: str, molti: str) -> str:
    return uno if n == 1 else f"{parole.intero(n)} {molti}"


def _apertura(f: Fatti, in_breve: str | None) -> str:
    ed = f.edizione
    out = [f"Benvenuti a {ed.programma}, il podcast di fine giornata sui nostri conti reali.",
           f"Oggi è {parole.data_parlata(f.giorno)} e {ed.seduta} si è appena chiusa."]
    if f.indici:
        bits = []
        for i in f.indici:
            if abs(i.pct) < Decimal("0.005"):
                bits.append(f"{i.nome} chiude in parità")
            else:
                verso = "in rialzo" if i.pct > 0 else "in ribasso"
                bits.append(f"{i.nome} chiude {verso}, {parole.percentuale(i.pct)}")
        text = _join(bits)
        out.append(text[0].upper() + text[1:] + ".")
    out.append(in_breve if in_breve else _in_breve_modello(f))
    out.append("Cominciamo.")
    return " ".join(out)


def _in_breve_modello(f: Fatti) -> str:
    ops = _conteggio(len(f.operazioni), "un'operazione eseguita", "operazioni eseguite") if f.operazioni \
        else "nessuna operazione eseguita"
    pos = _conteggio(len(f.posizioni), "una posizione aperta", "posizioni aperte") if f.posizioni \
        else "nessuna posizione aperta"
    nws = _conteggio(len(f.notizie), "una notizia", "notizie") if f.notizie else "nessuna notizia di rilievo"
    return f"In breve: oggi {ops}, {pos} su questo mercato e {nws} da raccontare."


def _conto_line(c: Conto) -> str:
    if c.pnl_eur is None:
        return f"Per il {c.nome} il risultato di oggi non è disponibile."
    if c.pnl_eur == 0:
        return f"Il {c.nome} chiude la giornata in pari."
    esito = "un guadagno" if c.pnl_eur > 0 else "una perdita"
    pct = f", {parole.percentuale(c.pct)}" if c.pct is not None else ""
    return f"Il {c.nome} chiude la giornata con {esito} di {parole.soldi(c.pnl_eur, 'EUR')}{pct}."


def _conti(f: Fatti) -> str:
    out = ["Passiamo ai nostri conti."]
    out += [_conto_line(c) for c in f.conti] or ["Su questo mercato oggi non abbiamo conti reali da raccontare."]
    if f.operazioni:
        bits = []
        for o in f.operazioni[:MAX_OPERAZIONI]:
            verbo = "abbiamo comprato" if o.lato == "buy" else "abbiamo venduto"
            bits.append(f"{verbo} {parole.quantita(o.qty)} di {o.nome} a {parole.soldi(o.prezzo, o.valuta)}")
        extra = len(f.operazioni) - MAX_OPERAZIONI
        tail = f", più altre {parole.intero(extra)}" if extra > 0 else ""
        out.append(f"Le operazioni di oggi: {'; '.join(bits)}{tail}.")
    else:
        out.append("Oggi nessuna operazione eseguita su questo mercato.")
    if f.posizioni:
        out.append("In portafoglio abbiamo " + _conteggio(len(f.posizioni), "una posizione", "posizioni") + ".")
        for p in f.posizioni[:MAX_POSIZIONI]:
            if p.pnl_eur == 0:
                res = "per ora in pari"
            else:
                res = (f"{'un guadagno' if p.pnl_eur > 0 else 'una perdita'} latente di "
                       f"{parole.soldi(p.pnl_eur, 'EUR')}")
                if p.pct is not None:
                    res += f", {parole.percentuale(p.pct)}"
            stop = (f"con lo stop a {parole.soldi(p.stop, p.valuta)}" if p.stop is not None
                    else "senza uno stop di protezione")
            out.append(f"{p.nome}, {parole.quantita(p.qty)}: {res}, {stop}.")
    else:
        out.append("Nessuna posizione aperta su questo mercato.")
    if f.ordini_aperti:
        out.append("In attesa di esecuzione " + ("c'è un ordine d'ingresso." if f.ordini_aperti == 1
                                                   else f"ci sono {parole.intero(f.ordini_aperti)} ordini d'ingresso."))
    return " ".join(out)


def _senza_codici(text: str) -> str:
    """A decision's subject without internal codes («(SAN-1185)»)."""
    return " ".join(_CODICI.sub("", text).split()).rstrip(" .;:")


def _segnali(f: Fatti) -> str:
    out = ["Ora i segnali e le decisioni degli agenti."]
    scattati = [s for s in f.segnali if s.scattato]
    vicini = [s for s in f.segnali if not s.scattato]
    for s in scattati[:MAX_SEGNALI]:
        out.append(f"Segnale d'ingresso scattato su {s.nome}, con la strategia {s.strategia}.")
    if vicini:
        nomi = list(dict.fromkeys(s.nome for s in vicini))[:MAX_SEGNALI]
        out.append(f"Vicini alla soglia d'ingresso: {_join(nomi)}.")
    if not f.segnali:
        out.append("Nessun segnale d'ingresso scattato o vicino, oggi, su questo mercato.")
    decise = [d for d in f.decisioni if d.esito not in (None, "informativa")]
    if not f.decisioni:
        out.append("Nessuna decisione nuova degli agenti, oggi.")
    elif not decise:
        out.append("Gli agenti oggi hanno registrato " + _conteggio(len(f.decisioni), "una nota", "note")
                   + (", informativa" if len(f.decisioni) == 1 else ", tutte informative")
                   + ": nessuna strategia approvata o respinta.")
    else:
        out.append("Gli agenti oggi hanno registrato " + _conteggio(len(f.decisioni), "una decisione", "decisioni")
                   + "; " + ("quella che conta: " if len(decise) == 1 else "quelle che contano: ")
                   + "; ".join(f"{_senza_codici(d.testo)}, {ESITI.get(d.esito or '', d.esito)}"
                               for d in decise[:MAX_DECISIONI]) + ".")
    return " ".join(out)


def _notizie_modello(f: Fatti) -> str:
    out = []
    for n in f.notizie[:MAX_NOTIZIE_FALLBACK]:
        tema = TIPI_PARLATI.get(n.tipo or "", "altri temi")
        verso = DIREZIONI_PARLATE.get(n.direzione or "", "")
        chi = f"su {n.nome}" if n.nome else "sul mercato"
        frase = f"una notizia {verso} {chi}, riguardo {tema}".replace("  ", " ")
        if n.nostra:
            frase += ": un titolo che seguiamo da vicino"
        out.append(("Attenzione: " + frase if n.grave else frase[0].upper() + frase[1:]) + ".")
    return " ".join(out)


def _notizie(f: Fatti, racconto: str | None) -> str:
    head = "E ora le notizie della giornata."
    if not f.notizie:
        return f"{head} Oggi nessuna notizia di rilievo per i nostri titoli."
    return f"{head} {racconto if racconto else _notizie_modello(f)}"


def _chiusura(f: Fatti) -> str:
    ed = f.edizione
    dopo = ("Appuntamento a stasera alle ventidue e trenta con Wall Street." if ed.codice == "ita"
            else "Appuntamento a domani: alle diciotto con Borsa Italiana e alle ventidue e trenta con Wall Street.")
    return (f"È tutto per questa edizione di {ed.programma}. Ricordate: quella che avete ascoltato è "
            f"informazione, non un consiglio d'investimento. {dopo} Buona serata!")


def sommario(f: Fatti) -> str:
    """The written caption of the audio (Telegram, at most CAPTION_MAX characters)."""
    ed = f.edizione
    lines = [f"{ed.bandiera} {titolo(ed, f.giorno)}"]
    if f.indici:
        lines.append(" · ".join(f"{i.simbolo} {pct_text(i.pct)}" for i in f.indici))
    for c in f.conti:
        if c.pnl_eur is not None:
            pct = f" ({pct_text(c.pct)})" if c.pct is not None else ""
            lines.append(f"{c.nome}: {money(c.pnl_eur, 'EUR', sign=True)}{pct}")
    lines.append(f"Operazioni: {len(f.operazioni)} · Posizioni: {len(f.posizioni)} · "
                 f"Segnali scattati: {sum(1 for s in f.segnali if s.scattato)}")
    for n in f.notizie[:4]:
        mark = "⚠️ " if n.grave else "• "
        lines.append(mark + (n.titolo if len(n.titolo) <= 110 else n.titolo[:109] + "…"))
    lines.append("Capitoli: apertura · i nostri conti · segnali e decisioni · notizie · chiusura")
    lines.append("Informazione, non consiglio d'investimento.")
    text = "\n".join(lines)
    return text if len(text) <= CAPTION_MAX else text[:CAPTION_MAX - 1] + "…"


def componi(f: Fatti, narrazione: dict[str, str] | None = None) -> Copione:
    n = narrazione or {}
    segs = [Segmento("apertura", _apertura(f, n.get("in_breve"))), Segmento("conti", _conti(f)),
            Segmento("segnali", _segnali(f)), Segmento("notizie", _notizie(f, n.get("notizie"))),
            Segmento("chiusura", _chiusura(f))]
    return Copione(titolo=titolo(f.edizione, f.giorno), segmenti=segs, sommario=sommario(f))
