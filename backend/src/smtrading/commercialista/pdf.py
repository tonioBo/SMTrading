"""Il fascicolo in PDF, con l'aspetto e i contenuti degli esempi approvati da Matteo il 19/12/2026."""

import re
import unicodedata
from decimal import Decimal
from pathlib import Path

from fpdf import FPDF
from fpdf.fonts import FontFace

from smtrading import reports
from smtrading.commercialista.motore import Fascicolo, Vendita
from smtrading.commercialista.regole import DOMANDE, modello
from smtrading.commercialista.riquadri import (
    PROMEMORIA,
    it,
    ivafe_totale,
    qta,
    quadratura,
    riquadri,
    testo_liquidita,
    testo_modelli,
    titolo_dati,
    voci_brevi,
)

FONT = Path(reports.__file__).parent / "fonts"
BLU, GRIGIO, NERO, ROSSO = (13, 71, 161), (95, 103, 110), (33, 37, 41), (176, 42, 30)


def nome_file(f: Fascicolo, estensione: str) -> str:
    nome = f"fascicolo {f.registro.broker} {f.registro.persona} {f.anno}{' parziale' if f.parziale else ''}".lower()
    nome = unicodedata.normalize("NFKD", nome).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", nome).strip("-") + "." + estensione


class _Doc(FPDF):
    def __init__(self, f: Fascicolo) -> None:
        super().__init__(format="A4")
        self.avviso, self.parziale = titolo_dati(f), f.parziale

    def header(self) -> None:
        if self.parziale:
            with self.local_context(text_color=(246, 238, 236)):
                self.set_font("dv", "B", 46)
                with self.rotation(32, self.w / 2, self.h / 2):
                    self.text(self.w / 2 - self.get_string_width("PARZIALE") / 2, self.h / 2, "PARZIALE")
        self.set_fill_color(*(ROSSO if self.parziale else BLU))
        self.set_text_color(255, 255, 255)
        self.set_font("dv", "B", 10)
        self.set_xy(0, 0)
        self.cell(self.w, 9, self.avviso, align="C", fill=True)
        self.set_xy(self.l_margin, 14)

    def footer(self) -> None:
        self.set_y(-11)
        self.set_font("dv", "", 7)
        self.set_text_color(*GRIGIO)
        self.cell(0, 5, PROMEMORIA)
        self.set_x(self.l_margin)
        self.cell(0, 5, f"Pagina {self.page_no()} di {{nb}}", align="R")

    def tit(self, t: str, dim: int = 13) -> None:
        if self.get_y() > self.h - 45:
            self.add_page()
        self.ln(2)
        self.set_font("dv", "B", dim)
        self.set_text_color(*BLU)
        self.multi_cell(0, dim * 0.55, t, new_x="LMARGIN", new_y="NEXT")
        self.ln(1.5)

    def par(self, t: str, dim: float = 9, colore=NERO) -> None:
        self.set_font("dv", "", dim)
        self.set_text_color(*colore)
        self.multi_cell(0, dim * 0.52, t, align="L", new_x="LMARGIN", new_y="NEXT")
        self.ln(0.8)

    def tab(self, testa, righe, larg, allinea, dim: float = 8, grassetto: int | None = None, ultima_b: bool = False) -> None:
        self.set_font("dv", "", dim)
        self.set_text_color(*NERO)
        self.set_draw_color(205, 210, 216)
        with self.table(col_widths=larg, text_align=allinea, line_height=dim * 0.56, padding=(0.9, 1.2),
                        borders_layout="HORIZONTAL_LINES",
                        headings_style=FontFace(emphasis="BOLD", color=NERO, fill_color=(233, 238, 246))) as t:
            t.row(testa)
            for n, r in enumerate(righe):
                riga = t.row()
                for i, x in enumerate(r):
                    b = i == grassetto or (ultima_b and n == len(righe) - 1)
                    riga.cell(str(x), style=FontFace(emphasis="BOLD") if b else None)
        self.ln(2)

    def vendite(self, vendite: list[Vendita], manca: bool) -> None:
        righe = [(v.symbol, qta(v.q), f"{v.comprato:%d/%m/%Y}", it(v.prezzo_acquisto, 3), it(v.cambio_acquisto, 4),
                  f"{v.venduto:%d/%m/%Y}", it(v.prezzo_vendita, 3), it(v.cambio_vendita, 4),
                  it(v.fee_acquisto + v.fee_vendita, 4), it(v.incasso), it(v.costo), it(v.risultato)) for v in vendite]

        def somma(campo, n=2):
            return "manca" if manca else it(sum((campo(v) for v in vendite), Decimal(0)), n)

        righe.append(("Totale", "", "", "", "", "", "", "", somma(lambda v: v.fee_acquisto + v.fee_vendita, 4),
                      somma(lambda v: v.incasso), somma(lambda v: v.costo), somma(lambda v: v.risultato)))
        self.tab(("Titolo", "Quantità", "Comprato", "Prezzo", "Cambio", "Venduto", "Prezzo", "Cambio", "Comm. $", "Incasso €",
                  "Costo €", "Risultato €"), righe, (20, 27, 23, 22, 17, 23, 22, 17, 18, 22, 22, 25),
                 ("LEFT",) + ("RIGHT",) * 11, 8, ultima_b=True)


def testo_movimenti(f: Fascicolo) -> str:
    r = f.registro
    if r.movimenti is None:
        return ("Non si possono verificare: eToro non ci manda l'elenco dei movimenti. Vanno presi dall'estratto conto."
                if r.broker != "Alpaca" else "Non si possono verificare: il conto è usato da più portafogli.")
    if f.proventi_incompleti:
        return "Ci sono movimenti che non si possono contare: vedi che cosa manca."
    dal = max(min((g for g, _ in r.versamenti or []), default=f.fine), f.fine.replace(month=1, day=1))
    return f"Nessun movimento registrato dal broker dal {dal:%d/%m} al {min(f.oggi, f.fine.replace(month=12, day=31)):%d/%m/%Y}."


def crea(f: Fascicolo) -> bytes:
    r, ivafe = f.registro, ivafe_totale(f)
    euro = any(o.valuta == "EUR" for o in r.operazioni)
    dollari = list(dict.fromkeys(o.symbol for o in r.operazioni if o.valuta == "USD"))
    p = _Doc(f)
    p.add_font("dv", "", str(FONT / "DejaVuSans.ttf"))
    p.add_font("dv", "B", str(FONT / "DejaVuSans-Bold.ttf"))
    p.set_margins(12, 14, 12)
    p.set_auto_page_break(True, 15)
    p.set_title(f"Fascicolo fiscale {f.anno} - {r.broker} - {r.persona}")
    p.add_page()
    p.tit(f"Fascicolo fiscale {f.anno} · {r.broker} · {r.persona}", 17)
    p.par(f"Redditi {f.anno}, dichiarazione da presentare nel {f.anno + 1}. {testo_modelli(f)}", colore=GRIGIO)
    p.tit("In breve")
    p.tab(("Voce", "Importo", "Nota"), voci_brevi(f), (45, 35, 106), ("LEFT", "RIGHT", "LEFT"), 9, grassetto=1)
    p.tit("Che cosa manca")
    for x in f.mancano:
        p.par("•  " + x)
    tutti = riquadri(f)
    for mod in modello(f.anno).righi:
        p.add_page()
        p.tit(f"Riquadri da copiare · Modello {mod}", 14)
        if mod == "730":
            p.par("Nel 730 l'imposta non si scrive in questi righi: la calcola chi presta assistenza. Come controllo: imposta sui "
                  f"guadagni {'manca' if f.bloccato else f'{f.imposta} €'}, IVAFE {'manca' if ivafe is None else it(ivafe) + ' €'}.", colore=GRIGIO)
        else:
            p.par("Da usare se si presenta Redditi Persone Fisiche al posto del 730.", colore=GRIGIO)
        p.tab(("Rigo", "Colonna", "Che cosa", "Da copiare", "Nota"),
              [(x.rigo, x.colonna, x.cosa, x.valore, x.nota) for x in tutti if x.modello == mod],
              (25, 27, 49, 36, 49), ("LEFT", "LEFT", "LEFT", "RIGHT", "LEFT"), 8.5, grassetto=3)
        p.par("Gli altri campi dei quadri restano vuoti. Importi a euro interi, come chiedono i modelli.", 8, GRIGIO)

    p.add_page(orientation="L")
    p.tit("Vendite e costo (ultimo comprato, primo venduto)")
    if f.incerto:
        p.par("Le righe dei titoli non sono mostrate perché non sono certe: vedi «Che cosa manca».")
    p.vendite(f.vendite, f.bloccato)
    prezzi = "in dollari" if not euro else "in euro" + (f", in dollari per {', '.join(dollari)}" if dollari else "")
    p.par(f"Prezzi {prezzi}{'; le commissioni sono in dollari' if euro else ''}. Cambio: dollari per 1 euro, BCE del "
          "giorno dell'ordine.", 8, GRIGIO)
    if f.vendite_etf:
        p.tit("Guadagni da ETF (fuori dal riquadro delle azioni)")
        p.vendite(f.vendite_etf, f.bloccato)
    p.tit("Titoli ancora in portafoglio")
    p.tab(("Titolo", "Nome", "Tipo", "Quantità", "Comprato", "Prezzo", "Cambio", "Costo €"),
          [(x.symbol, r.titoli[x.symbol].nome, r.titoli[x.symbol].tipo, qta(x.q), f"{x.op.giorno:%d/%m/%Y}", it(x.op.p, 3),
            it(x.cambio, 4) if x.cambio else "manca", it(x.costo) if x.costo is not None else "manca") for x in f.aperti],
          (22, 78, 30, 24, 25, 25, 20, 25), ("LEFT",) * 3 + ("RIGHT",) * 5)
    p.tit("Dividendi, interessi e ritenute")
    if f.entrate:
        p.tab(("Data", "Titolo", "Che cosa", "Stato", "Lordo", "Ritenuta estera", "Cambio", "Lordo €", "Imposta 26% €"),
              [(f"{x.giorno:%d/%m/%Y}", x.symbol or "", x.descrizione, x.stato or "da confermare", f"{it(x.lordo)} {x.valuta}",
                it(x.ritenuta), it(x.cambio, 4), it(x.lordo_eur), it(x.imposta) if x.imposta is not None else "IRPEF") for x in f.entrate],
              (25, 25, 30, 30, 30, 32, 22, 28, 30), ("LEFT",) * 4 + ("RIGHT",) * 5)
    else:
        p.par(testo_movimenti(f))

    p.add_page(orientation="L")
    p.tit("Dettaglio del quadro W / RW: titoli")
    righe = [(x.symbol, x.nota, f"{x.dal:%d/%m/%Y}", f"{x.al:%d/%m/%Y}", x.giorni, it(x.iniziale), it(x.finale), it(x.ivafe, 4))
             for x in f.rw]
    righe.append(("Totale", "", "", "", *(["manca"] * 4 if f.rw_incompleto else
                                          [it(f.rw_giorni, 1), it(f.rw_iniziale), it(f.rw_finale), it(f.ivafe, 4)])))
    p.tab(("Titolo", "Stato", "Dal", "Al", "Giorni", "Iniziale €", "Finale €", "IVAFE €"), righe,
          (28, 40, 30, 30, 22, 32, 32, 30), ("LEFT", "LEFT") + ("RIGHT",) * 6, 8, ultima_b=True)
    if dollari or not euro:
        cambio = (f"Cambio usato: {it(f.medio.valore, 4)}, {f.medio.fonte}{', provvisorio' if f.medio.provvisoria else ''}."
                  if f.medio else "Manca il cambio medio.")
    else:
        cambio = "Titoli quotati in euro: nessun cambio."
    p.par("Giorni: conta il giorno dell'acquisto, non quello della vendita; minimo 1. Nel totale è la media pesata. " + cambio, 8, GRIGIO)
    if liquidita := testo_liquidita(f):
        p.par(liquidita)

    p.add_page()
    p.tit("Quadratura con il conto")
    p.tab(("Voce", "Importo", "Nota"), quadratura(f), (50, 42, 92), ("LEFT", "RIGHT", "LEFT"), 9, grassetto=1)
    quantita = next(c for c in f.controlli if c.nome == "Quantità")
    p.par(f"Titoli: le quantità calcolate sono uguali a quelle del broker per tutti e {len(f.aperti)} i titoli (controllo del "
          f"{r.quantita_il:%d/%m/%Y})." if quantita.esito == "ok" and r.quantita_il and f.aperti else "Titoli: " + quantita.testo)
    p.tit("Da chiedere al commercialista")
    for n, x in enumerate(DOMANDE, 1):
        p.par(f"{n}.  {x.testo}", 8.5)
    p.tit("Regole usate e dove sono scritte")
    m = modello(f.anno)
    p.tab(("Regola", f"Istruzioni ufficiali {m.anno_modello}"), m.regole, (92, 94), ("LEFT", "LEFT"), 8)
    return bytes(p.output())
