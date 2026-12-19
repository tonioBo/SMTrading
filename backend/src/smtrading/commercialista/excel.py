"""Il fascicolo in Excel: gli stessi dati del PDF, con le formule visibili per rifare i conti."""

import io
from datetime import date, datetime
from decimal import Decimal

import xlsxwriter

from smtrading.commercialista.cambi import MESI
from smtrading.commercialista.motore import Fascicolo, Vendita, giorni_anno
from smtrading.commercialista.regole import DOMANDE, modello
from smtrading.commercialista.riquadri import PROMEMORIA, quadratura, riquadri, titolo_dati

VENDITE = ("Titolo", "Nome", "Tipo", "Valuta", "Quantità", "Data acquisto", "Prezzo acquisto", "Cambio acquisto", "Data vendita",
           "Prezzo vendita", "Cambio vendita", "Comm. acquisto $", "Comm. vendita $", "Comm. totale $", "Incasso €", "Costo €",
           "Risultato €")
LARGHE = (10, 32, 20, 8, 13, 12, 12, 10, 12, 12, 10, 11, 11, 11, 12, 12, 12)


class _Libro:
    def __init__(self, f: Fascicolo) -> None:
        self.f, self.uscita = f, io.BytesIO()
        # i testi dei titoli vengono da fuori: mai letti come formule o collegamenti
        self.wb = xlsxwriter.Workbook(self.uscita, {"in_memory": True, "strings_to_formulas": False, "strings_to_urls": False})
        x = self._formato
        self.avv = x(bold=True, font_color="white", bg_color="#B02A1E" if f.parziale else "#0D47A1", font_size=12)
        self.tes = x(bold=True, bg_color="#E9EEF6", text_wrap=True, bottom=1)
        self.txt, self.wrap, self.gr, self.grw = x(), x(text_wrap=True), x(bold=True), x(bold=True, text_wrap=True)
        self.dat, self.ora = x(num_format="dd/mm/yyyy"), x(num_format="dd/mm/yyyy hh:mm")
        self.n2, self.n3, self.n4 = x(num_format="#,##0.00"), x(num_format="#,##0.000"), x(num_format="0.0000")
        self.nq = x(num_format="0.#########")
        self.b2, self.b4 = x(num_format="#,##0.00", bold=True, top=1), x(num_format="0.0000", bold=True, top=1)
        self.n0b = x(num_format="#,##0", bold=True, align="right", bg_color="#FFF8D6")

    def _formato(self, **k):
        return self.wb.add_format({"font_name": "Calibri", "font_size": 11, "valign": "top", **k})

    def foglio(self, nome: str, testa, larghe, vert: bool = False):
        w, r = self.wb.add_worksheet(nome), self.f.registro
        w.merge_range(0, 0, 0, max(len(testa) - 1, 1), f"{titolo_dati(self.f)} · {r.broker} · {r.persona}", self.avv)
        for i, (t, l) in enumerate(zip(testa, larghe, strict=True)):
            w.write(2, i, t, self.tes)
            w.set_column(i, i, l)
        w.freeze_panes(3, 0)
        w.repeat_rows(0, 2)
        w.fit_to_pages(1, 0)
        w.set_paper(9)
        if not vert:
            w.set_landscape()
        return w

    def riga(self, w, i: int, celle, da: int = 0) -> None:
        for j, (v, formato) in enumerate(celle, da):
            if isinstance(v, datetime | date):
                w.write_datetime(i, j, v, formato)
            elif isinstance(v, Decimal | int | float):
                w.write_number(i, j, float(v), formato)
            else:
                w.write_string(i, j, v or "", formato)

    def vendite(self, nome: str, vendite: list[Vendita]) -> None:
        w, titoli = self.foglio(nome, VENDITE, LARGHE), self.f.registro.titoli
        for i, x in enumerate(vendite, 3):
            r, t = i + 1, titoli[x.symbol]
            self.riga(w, i, ((x.symbol, self.txt), (t.nome, self.txt), (t.tipo, self.txt), (x.valuta, self.txt), (x.q, self.nq),
                             (x.comprato, self.dat), (x.prezzo_acquisto, self.n3), (x.cambio_acquisto, self.n4),
                             (x.venduto, self.dat), (x.prezzo_vendita, self.n3), (x.cambio_vendita, self.n4),
                             (x.fee_acquisto, self.n4), (x.fee_vendita, self.n4)))
            w.write_formula(i, 13, f"=L{r}+M{r}", self.n4, float(x.fee_acquisto + x.fee_vendita))
            w.write_formula(i, 14, f'=ROUND(E{r}*J{r}/IF(D{r}="EUR",1,K{r}),2)', self.n2, float(x.incasso))
            w.write_formula(i, 15, f'=ROUND(E{r}*G{r}/IF(D{r}="EUR",1,H{r})+L{r}/H{r}+M{r}/K{r},2)', self.n2, float(x.costo))
            w.write_formula(i, 16, f"=O{r}-P{r}", self.n2, float(x.risultato))
        ultima = 3 + len(vendite)
        w.write(ultima, 0, "Totale", self.gr)
        if self.f.bloccato:
            self.riga(w, ultima, [("manca", self.gr)] * 4, 13)
        elif vendite:
            for col, v, formato in (("N", sum(x.fee_acquisto + x.fee_vendita for x in vendite), self.b4),
                                    ("O", sum(x.incasso for x in vendite), self.b2), ("P", sum(x.costo for x in vendite), self.b2),
                                    ("Q", sum(x.risultato for x in vendite), self.b2)):
                w.write_formula(f"{col}{ultima + 1}", f"=SUM({col}4:{col}{ultima})", formato, float(v))


def crea(f: Fascicolo) -> bytes:
    b, r, m = _Libro(f), f.registro, modello(f.anno)
    w = b.foglio("Leggimi", ("Voce", "Testo"), (26, 110), vert=True)
    modelli = f"Righi dei modelli {m.anno_modello} (redditi {m.anno})" + (
        f": da ricontrollare sui modelli {f.anno + 1}." if m.da_ricontrollare else ".")
    righe = [("Che cos'è", PROMEMORIA), ("Modelli", modelli), *(("Manca", x) for x in f.mancano),
             *(("Da chiedere", x.testo) for x in DOMANDE), *(("Regola: " + a, c) for a, c in m.regole)]
    for i, (a, c) in enumerate(righe, 3):
        b.riga(w, i, ((a, b.grw), (c, b.wrap)))

    tutti, totale = riquadri(f), 4 + len(f.vendite)
    for mod in m.righi:
        w = b.foglio(f"Riquadri {mod}", ("Rigo", "Colonna", "Che cosa", "Da copiare", "Nota"), (17, 18, 40, 24, 62))
        for i, x in enumerate([x for x in tutti if x.modello == mod], 3):
            b.riga(w, i, ((x.rigo, b.txt), (x.colonna, b.txt), (x.cosa, b.txt)))
            colonna = {"1": "O", "2": "P"}.get(x.colonna) if x.rigo == m.righi[mod]["azioni"] else None
            if colonna and f.vendite and not f.bloccato:
                w.write_formula(i, 3, f"=ROUND(Vendite!{colonna}{totale},0)", b.n0b, x.valore)
            else:
                b.riga(w, i, ((x.valore, b.n0b),), 3)
            w.write(i, 4, x.nota or None, b.wrap)
    b.vendite("Vendite", f.vendite)

    w = b.foglio("In portafoglio", ("Titolo", "Nome", "Tipo", "ISIN", "Valuta", "Quantità", "Data acquisto", "Prezzo", "Cambio",
                                    "Comm. $", "Costo €"), (10, 48, 20, 16, 8, 12, 12, 12, 10, 10, 12))
    for i, x in enumerate(f.aperti, 3):
        t = r.titoli[x.symbol]
        b.riga(w, i, ((x.symbol, b.txt), (t.nome, b.txt), (t.tipo, b.txt), (t.isin or "manca", b.txt), (x.op.valuta, b.txt),
                      (x.q, b.nq), (x.op.giorno, b.dat), (x.op.p, b.n3), (x.cambio or "manca", b.n4), (x.fee, b.n4)))
        if x.costo is not None:
            n = i + 1
            w.write_formula(i, 10, f'=ROUND(F{n}*H{n}/IF(E{n}="EUR",1,I{n})+J{n}/I{n},2)', b.n2, float(x.costo))
    if f.vendite_etf:
        b.vendite("Guadagni ETF", f.vendite_etf)

    w = b.foglio("Dividendi", ("Data", "Titolo", "Stato", "Lordo", "Valuta", "Ritenuta estera", "Cambio", "Lordo €", "Imposta 26% €"),
                 (12, 12, 12, 12, 8, 14, 10, 12, 14))
    for i, x in enumerate(f.entrate, 3):
        n = i + 1
        b.riga(w, i, ((x.giorno, b.dat), (x.symbol or x.descrizione, b.txt), (x.stato or "da confermare", b.txt), (x.lordo, b.n2),
                      (x.valuta, b.txt), (x.ritenuta, b.n2), (x.cambio, b.n4)))
        w.write_formula(i, 7, f"=ROUND(D{n}/G{n},2)", b.n2, float(x.lordo_eur))
        if x.imposta is None:
            w.write_string(i, 8, "IRPEF", b.txt)
        else:
            w.write_formula(i, 8, f"=ROUND(H{n}*0.26,2)", b.n2, float(x.imposta))
    if not f.entrate:
        w.write(3, 0, "Nessun dividendo registrato." if r.movimenti is not None and not f.proventi_incompleti else
                "Da riempire con l'estratto conto eToro: i nostri dati non li contengono." if r.broker != "Alpaca" else
                "Non si possono contare: vedi che cosa manca nel foglio Leggimi.", b.txt)

    w = b.foglio("Quadro RW", ("Titolo", "Situazione", "Dal", "Al", "Giorni", "Valore iniziale €", "Valore finale €", "IVAFE €"),
                 (12, 18, 12, 12, 10, 16, 16, 12))
    for i, x in enumerate(f.rw, 3):
        b.riga(w, i, ((x.symbol, b.txt), (x.nota, b.txt), (x.dal, b.dat), (x.al, b.dat), (x.giorni, b.txt), (x.iniziale, b.n2),
                      (x.finale, b.n2)))
        w.write_formula(i, 7, f"=G{i + 1}*0.002*E{i + 1}/{giorni_anno(x.al.year)}", b.n4, float(x.ivafe))
    u = 3 + len(f.rw)
    w.write(u, 0, "Totale", b.gr)
    if f.rw_incompleto:
        b.riga(w, u, [("manca", b.gr)] * 4, 4)
    elif f.rw:
        w.write_formula(u, 4, f"=SUMPRODUCT(E4:E{u},G4:G{u})/SUM(G4:G{u})", b.b2, float(f.rw_giorni))
        for col, v, formato in (("F", f.rw_iniziale, b.b2), ("G", f.rw_finale, b.b2), ("H", f.ivafe, b.b4)):
            w.write_formula(f"{col}{u + 1}", f"=SUM({col}4:{col}{u})", formato, float(v))

    w = b.foglio("Quadratura", ("Voce", "Importo", "Nota"), (28, 22, 70))
    controlli = [(f"Controllo: {c.nome}", {"ok": "torna", "avviso": "da guardare", "no": "NON torna"}[c.esito], c.testo) for c in f.controlli]
    for i, voce in enumerate([*quadratura(f), *controlli], 3):
        b.riga(w, i, [(x, b.txt) for x in voce])
    w = b.foglio("Eseguiti", ("Data e ora", "Titolo", "Operazione", "Quantità", "Prezzo", "Valuta", "Comm. $"), (18, 12, 12, 14, 12, 8, 10))
    for i, o in enumerate(f.operazioni, 3):
        b.riga(w, i, ((o.ts.replace(tzinfo=None), b.ora), (o.symbol, b.txt), ("acquisto" if o.lato == "buy" else "vendita", b.txt),
                      (o.q, b.nq), (o.p, b.n3), (o.valuta, b.txt), (f.fee[o.id], b.n4)))

    w = b.foglio("Cambi", ("Giorno", "Dollari per 1 euro", "Fonte"), (16, 18, 60), vert=True)
    i = 3
    for g, v in f.cambi.bce.items():
        if g <= f.fine:
            b.riga(w, i, ((g, b.dat), (v, b.n4), ("BCE, cambio di riferimento del giorno", b.txt)))
            i += 1
    medie = {(a, n): (v, fonte) for (a, n), (v, fonte) in f.cambi.ufficiali.items() if (f.anno - 1, 12) <= (a, n) <= (f.anno, f.fine.month)}
    if f.medio:
        medie[f.anno, f.fine.month] = (f.medio.valore, ("provvisoria: " if f.medio.provvisoria else "") + f.medio.fonte)
    for (a, n), (v, fonte) in sorted(medie.items()):
        b.riga(w, i, ((f"Media {MESI[n - 1][:3]}." + (f" {a}" if a != f.anno else ""), b.txt), (v, b.n4), (fonte, b.txt)))
        i += 1
    b.wb.close()
    return b.uscita.getvalue()
