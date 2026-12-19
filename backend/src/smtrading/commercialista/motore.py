"""I conti del fascicolo, senza database né rete: dal `Registro` di un conto al `Fascicolo` di un anno.

Regole usate (fonti in `regole`, punti aperti in `regole.DOMANDE`):
- lotti LIFO per titolo; le commissioni addebitate a giornata si dividono in proporzione al valore, CAT su tutte le
  operazioni del giorno e le altre sulle vendite;
- euro al cambio BCE del giorno dell'ordine, ogni riga arrotondata al centesimo; euro interi solo nei riquadri;
- una vendita conta nell'anno in cui si incassa (`data_regolamento`);
- il guadagno da un ETF esce dal riquadro delle azioni (UCITS: redditi di capitale, lettera B; non UCITS: codice 4),
  la perdita ci resta;
- W / RW: un valore per lotto, al cambio medio mensile.

Niente è indovinato: ciò che manca va in `problemi` e il fascicolo è `parziale`. Se tocca le vendite è `bloccato` e nessun
loro riquadro ha un numero; se i lotti stessi sono in dubbio (frazionamento, storno, quantità diverse da quelle del
broker) è `incerto` e spariscono anche le righe di dettaglio."""

from calendar import isleap
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from smtrading.commercialista.cambi import MESI, Cambi, CambioMancante, Media
from smtrading.commercialista.dati import Operazione, Registro
from smtrading.commercialista.titoli import DA_CHIARIRE, ETF_UCITS, ETF_USA

ZERO = Decimal(0)
ALIQUOTA = Decimal("0.26")
IVAFE = Decimal("0.002")
IVAFE_CONTO = Decimal("34.20")
SOGLIA_GIACENZA = 5000
POLVERE = Decimal("1e-8")  # la differenza di quantità che anche la riconciliazione ignora
T1_EUROPA = date(2027, 10, 11)  # da questo giorno anche le borse europee regolano in un giorno


def cent(x: Decimal) -> Decimal:
    return Decimal(x).quantize(Decimal("0.01"), ROUND_HALF_UP)


def euro(x: Decimal) -> int:
    return int(Decimal(x).quantize(Decimal(1), ROUND_HALF_UP))


def giorni_anno(anno: int) -> int:
    return 366 if isleap(anno) else 365


@dataclass
class Vendita:
    symbol: str
    valuta: str
    q: Decimal
    comprato: date
    prezzo_acquisto: Decimal
    cambio_acquisto: Decimal
    venduto: date
    prezzo_vendita: Decimal
    cambio_vendita: Decimal
    fee_acquisto: Decimal
    fee_vendita: Decimal
    incasso: Decimal
    costo: Decimal

    @property
    def risultato(self) -> Decimal:
        return self.incasso - self.costo


@dataclass
class Lotto:
    op: Operazione
    fee_totale: Decimal
    q: Decimal  # ciò che resta
    cambio: Decimal | None = None
    costo: Decimal | None = None

    @property
    def symbol(self) -> str:
        return self.op.symbol

    @property
    def fee(self) -> Decimal:
        return self.fee_totale * self.q / self.op.q


@dataclass
class RigaRW:
    symbol: str
    nota: str  # venduto | in portafoglio
    dal: date
    al: date
    giorni: int
    iniziale: Decimal
    finale: Decimal

    @property
    def ivafe(self) -> Decimal:
        return self.finale * IVAFE * self.giorni / giorni_anno(self.al.year)


@dataclass
class Provento:
    """Un reddito di capitale: dividendo (H), interesse (G), ETF UCITS (B), ETF non UCITS (4, quadro D / RL)."""

    giorno: date
    symbol: str | None
    lettera: str
    stato: str | None
    descrizione: str
    lordo: Decimal
    valuta: str
    ritenuta: Decimal
    cambio: Decimal
    lordo_eur: Decimal
    certo: bool = True  # tipo del titolo e, se serve, Stato: senza non si sa in quale rigo va

    @property
    def imposta(self) -> Decimal | None:
        return None if self.lettera == "4" else cent(self.lordo_eur * ALIQUOTA)


@dataclass
class Cassa:
    dal: date
    iniziale: Decimal
    cambio_iniziale: Media | None
    media: Decimal
    massimo: Decimal
    giorni: int


@dataclass
class Quadratura:
    versamenti: Decimal | None
    vendite: Decimal
    acquisti: Decimal
    commissioni: Decimal
    proventi: Decimal | None
    calcolata: Decimal | None
    scarto: Decimal | None
    vendite_per: dict[str, Decimal] = field(default_factory=dict)  # per valuta
    acquisti_per: dict[str, Decimal] = field(default_factory=dict)


@dataclass
class Controllo:
    nome: str
    esito: str  # ok | avviso | no
    testo: str


@dataclass
class Fascicolo:
    registro: Registro
    anno: int
    fine: date
    oggi: date
    cambi: Cambi
    operazioni: list[Operazione] = field(default_factory=list)  # dell'anno
    fee: dict[str, Decimal] = field(default_factory=dict)  # dollari per operazione
    vendite: list[Vendita] = field(default_factory=list)  # riquadro delle azioni
    vendite_etf: list[Vendita] = field(default_factory=list)  # guadagni da ETF, in `proventi`
    aperti: list[Lotto] = field(default_factory=list)
    proventi: list[Provento] = field(default_factory=list)
    rw: list[RigaRW] = field(default_factory=list)
    rw_incompleto: bool = False
    medio: Media | None = None
    cassa: Cassa | None = None
    quadratura: Quadratura | None = None
    controlli: list[Controllo] = field(default_factory=list)
    mancano: list[str] = field(default_factory=list)
    problemi: list[str] = field(default_factory=list)
    avvisi: list[str] = field(default_factory=list)
    bloccato: bool = False  # una vendita non si può calcolare: nessun totale
    incerto: bool = False  # i lotti stessi sono in dubbio
    proventi_incompleti: bool = False
    medie_provvisorie: dict[str, str] = field(default_factory=dict)  # mese: fonte, oltre a `medio`

    @property
    def entrate(self) -> list[Provento]:
        """Dividendi e interessi, senza i guadagni da ETF."""
        return [p for p in self.proventi if not p.descrizione.startswith("Guadagno")]

    @property
    def chiuso(self) -> bool:
        return self.fine == date(self.anno, 12, 31)

    @property
    def incasso(self) -> Decimal:
        return sum((v.incasso for v in self.vendite), ZERO)

    @property
    def costo(self) -> Decimal:
        return sum((v.costo for v in self.vendite), ZERO)

    @property
    def differenza(self) -> int:
        """Come nei modelli: la differenza dei due importi già a euro interi."""
        return euro(self.incasso) - euro(self.costo)

    @property
    def imposta(self) -> int:
        return euro(max(self.differenza, 0) * ALIQUOTA)

    @property
    def rw_iniziale(self) -> Decimal:
        return sum((x.iniziale for x in self.rw), ZERO)

    @property
    def rw_finale(self) -> Decimal:
        return sum((x.finale for x in self.rw), ZERO)

    @property
    def rw_giorni(self) -> Decimal:
        return sum((x.finale * x.giorni for x in self.rw), ZERO) / self.rw_finale if self.rw_finale else ZERO

    @property
    def ivafe(self) -> Decimal:
        return sum((x.ivafe for x in self.rw), ZERO)

    @property
    def giacenza_eur(self) -> Decimal | None:
        return self.cassa.media / self.medio.valore if self.cassa and self.medio else None

    @property
    def ivafe_conto(self) -> Decimal:
        """I 34,20 € fissi della liquidità, solo da 5.000 € di giacenza media in su."""
        g = self.giacenza_eur
        return IVAFE_CONTO * self.cassa.giorni / giorni_anno(self.anno) if g is not None and g >= SOGLIA_GIACENZA else ZERO

    @property
    def parziale(self) -> bool:
        return (not self.chiuso or self.medio is None or self.medio.provvisoria or bool(self.problemi)
                or self.bloccato or self.rw_incompleto or bool(self.medie_provvisorie) or bool(self.entrate)
                or self.registro.broker != "Alpaca" or any(c.esito == "no" for c in self.controlli))


def fine_dati(anno: int, oggi: date) -> date:
    """L'ultimo giorno feriale finito, mai oltre il 31/12; ValueError se l'anno non ne ha ancora uno."""
    if oggi.year > anno:
        return date(anno, 12, 31)
    g = oggi - timedelta(days=1)
    while g.weekday() > 4:
        g -= timedelta(days=1)
    if g.year < anno:
        raise ValueError(f"nessun giorno finito nel {anno}")
    return g


def ultimo_anno(oggi: date) -> int:
    """L'ultimo anno con un giorno feriale finito: nei primi giorni di gennaio è ancora quello prima."""
    try:
        return fine_dati(oggi.year, oggi).year
    except ValueError:
        return oggi.year - 1


def data_regolamento(giorno: date, valuta: str) -> date:
    """Quando si incassa: un giorno di borsa in America, due in Europa (uno dall'11/10/2027)."""
    europa = valuta != "USD"
    mancano = 2 if europa and giorno < T1_EUROPA else 1
    chiuso = {(1, 1), (12, 25)} | ({(12, 26)} if europa else set())
    while mancano:
        giorno += timedelta(days=1)
        if giorno.weekday() < 5 and (giorno.month, giorno.day) not in chiuso:
            mancano -= 1
    return giorno


def _ripartisci(f: Fascicolo) -> list[tuple[date | None, Decimal]]:
    """Mette in `f.fee` le commissioni di ogni operazione; ritorna quelle senza operazione."""
    ops, sole = f.registro.operazioni, []
    for o in ops:
        f.fee[o.id] = o.fee * f.cambi.giorno(o.giorno) if o.fee and o.fee_valuta == "EUR" else o.fee
        if o.fee and o.fee_valuta not in ("EUR", "USD"):
            f.bloccato = True
            f.problemi.append(f"{o.symbol}: commissione in {o.fee_valuta}, valuta non gestita: il costo non si può calcolare.")
    for c in f.registro.commissioni:
        if c.operazione is not None and c.operazione in f.fee:
            f.fee[c.operazione] += c.importo
            continue
        gruppo = [o for o in ops if c.giorno and o.giorno == c.giorno and (c.tipo == "CAT" or o.lato == "sell")]
        totale = sum((o.q * o.p for o in gruppo), ZERO)
        if not totale:
            sole.append((c.giorno, c.importo))
            continue
        for o in gruppo:
            f.fee[o.id] += c.importo * o.q * o.p / totale
    if sole:
        f.problemi.append(f"{len(sole)} commissioni non si legano a nessuna operazione: non sono nei costi.")
    return sole


def _lotti(f: Fascicolo, ops: list[Operazione]) -> tuple[list[tuple[Operazione, Lotto, Decimal]], list[Lotto], list[str]]:
    """LIFO: (vendita, lotto, quantità) per ogni pezzo venduto, i lotti rimasti, le vendite senza acquisto."""
    pile: dict[str, list[Lotto]] = defaultdict(list)
    pezzi, scoperte = [], []
    for o in ops:
        if o.lato == "buy":
            pile[o.symbol].append(Lotto(o, f.fee[o.id], o.q))
            continue
        manca = o.q
        while manca > 0 and pile[o.symbol]:
            lotto = pile[o.symbol][-1]
            q = min(manca, lotto.q)
            pezzi.append((o, lotto, q))
            lotto.q -= q
            manca -= q
            if not lotto.q:
                pile[o.symbol].pop()
        if manca > 0:
            scoperte.append(f"{o.symbol}: venduto il {o.giorno:%d/%m/%Y} senza il suo acquisto nei nostri dati; "
                            "il costo manca e la vendita non è contata.")
    return pezzi, [x for p in pile.values() for x in p], scoperte


def _vendite(f: Fascicolo, pezzi: list[tuple[Operazione, Lotto, Decimal]]) -> None:
    for o, lotto, q in pezzi:
        a, anno = lotto.op, data_regolamento(o.giorno, o.valuta).year
        if o.giorno.year == f.anno and anno != f.anno:
            f.avvisi.append(f"{o.symbol}, venduto il {o.giorno:%d/%m/%Y}: si incassa nel {anno}, quindi è nel fascicolo "
                            f"{anno}. Da confermare col commercialista.")
        if anno != f.anno:
            continue
        try:
            ca, cv = f.cambi.giorno(a.giorno), f.cambi.giorno(o.giorno)
        except CambioMancante as e:
            f.bloccato = True
            f.problemi.append(f"{o.symbol}: manca il cambio BCE del {e}; la vendita non è contata.")
            continue
        eur = o.valuta == "EUR"
        fa, fv = lotto.fee_totale * q / a.q, f.fee[o.id] * q / o.q
        v = Vendita(o.symbol, o.valuta, q, a.giorno, a.p, ca, o.giorno, o.p, cv, fa, fv,
                    incasso=cent(q * o.p / (1 if eur else cv)),
                    costo=cent(q * a.p / (1 if eur else ca) + fa / ca + fv / cv))
        t = f.registro.titoli[o.symbol]
        if t.tipo == DA_CHIARIRE:
            f.bloccato = True
        if t.tipo in (ETF_UCITS, ETF_USA) and v.risultato > 0:
            f.vendite_etf.append(v)
            # in Lussemburgo la lettera è J solo per quote collocate in Italia: qui B, come gli altri UCITS
            f.proventi.append(Provento(o.giorno, o.symbol, "B" if t.tipo == ETF_UCITS else "4", t.stato,
                                       f"Guadagno da {t.tipo}", v.risultato, "EUR", ZERO, Decimal(1), v.risultato))
        else:
            f.vendite.append(v)


def _movimenti(f: Fascicolo) -> None:
    """Dividendi e interessi dell'anno, lordi, con la ritenuta estera del giorno a parte."""
    gruppi: dict[tuple, dict[str, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    for m in f.registro.movimenti or []:
        if m.giorno.year == f.anno and m.giorno <= f.fine:
            gruppi[m.giorno, m.symbol, m.valuta, m.tipo.startswith("INT")][m.tipo] += m.importo
    for (giorno, symbol, valuta, interesse), v in gruppi.items():
        lordo = v["INT"] if interesse else v["DIV"] + v["CGD"]
        ritenuta = -(v["INTNRA"] + v["INTTW"] + v["DIVNRA"])
        if v["DIVFEE"]:
            f.avvisi.append(f"Spesa sul dividendo di {symbol or 'un titolo'} del {giorno:%d/%m/%Y}: è nella cassa, non nei riquadri.")
        if not lordo and not ritenuta:
            continue
        t = f.registro.titoli.get(symbol or "")
        lettera = "G" if interesse else {ETF_UCITS: "B", ETF_USA: "4"}.get(t.tipo if t else "", "H")
        if not interesse and (t is None or t.tipo == DA_CHIARIRE):
            f.problemi.append(f"Dividendo di {symbol or 'un titolo'} del {giorno:%d/%m/%Y}: tipo di titolo da chiarire.")
        elif lettera in ("B", "H") and not t.stato:
            f.problemi.append(f"Dividendo di {symbol}: manca lo Stato della società, che va scritto nel rigo M31 / RM31.")
        try:
            cambio = Decimal(1) if valuta == "EUR" else f.cambi.giorno(giorno)
        except CambioMancante as e:
            f.proventi_incompleti = True
            f.problemi.append(f"Manca il cambio BCE del {e} per un dividendo: non è contato.")
            continue
        if valuta not in ("EUR", "USD"):
            f.proventi_incompleti = True
            f.problemi.append(f"Dividendo in {valuta}: valuta non gestita, non è contato.")
            continue
        f.proventi.append(Provento(giorno, symbol, lettera, "069" if interesse else (t.stato if t else None),
                                   "Interessi" if interesse else "Dividendo", lordo, valuta, ritenuta, cambio, cent(lordo / cambio),
                                   certo=interesse or (t is not None and t.tipo != DA_CHIARIRE and (lettera == "4" or bool(t.stato)))))


def _rw(f: Fascicolo, pezzi: list[tuple[Operazione, Lotto, Decimal]]) -> None:
    inizio, prima = date(f.anno, 1, 1), date(f.anno - 1, 12, 31)

    def valore(x: Decimal, valuta: str, medio: Media) -> Decimal:
        return cent(x if valuta == "EUR" else x / medio.valore)

    def riga(a: Operazione, q: Decimal, al: date, finale: Decimal | None, giorni: int, nota: str) -> None:
        dal, p, medio = a.giorno, a.p, f.medio
        if dal < inizio:
            dal, p = inizio, f.registro.prezzi.get(a.symbol, {}).get(prima)
            try:
                medio = f.cambi.media(f.anno - 1, 12, prima)
                if medio.provvisoria and a.valuta != "EUR":
                    f.medie_provvisorie[f"dicembre {f.anno - 1}"] = medio.fonte
            except CambioMancante:
                medio = None
        if p is None or finale is None:
            f.rw_incompleto = True
            f.problemi.append(f"{a.symbol}: manca il prezzo di {'inizio' if p is None else 'fine'} periodo per il quadro W / RW.")
            return
        if a.valuta != "EUR" and (medio is None or f.medio is None):
            f.rw_incompleto = True
            return
        f.rw.append(RigaRW(a.symbol, nota, dal, al, giorni, valore(q * p, a.valuta, medio), valore(q * finale, a.valuta, f.medio)))

    for o, lotto, q in pezzi:
        if o.giorno >= inizio:
            dal = max(lotto.op.giorno, inizio)
            riga(lotto.op, q, o.giorno, o.p, max(1, (o.giorno - dal).days), "venduto")
    for x in f.aperti:
        dal = max(x.op.giorno, inizio)
        riga(x.op, x.q, f.fine, f.registro.prezzi.get(x.symbol, {}).get(f.fine), (f.fine - dal).days + 1, "in portafoglio")


def _cassa(f: Fascicolo, sole: list[tuple[date | None, Decimal]]) -> None:
    """La liquidità giorno per giorno: serve l'elenco dei versamenti."""
    r = f.registro
    if not r.versamenti:
        return
    mosse: dict[date, Decimal] = defaultdict(Decimal)
    for g, v in r.versamenti:
        mosse[g] += v
    for m in r.movimenti or []:
        if m.valuta == "USD":
            mosse[m.giorno] += m.importo
    for g, v in sole:
        if g:
            mosse[g] -= v
    for o in r.operazioni:
        mosse[o.giorno] += (1 if o.lato == "sell" else -1) * o.q * o.p - f.fee[o.id]
    inizio, primo = date(f.anno, 1, 1), min(mosse)
    if primo > f.fine:
        return
    dal = max(primo, inizio)
    saldo = sum((v for g, v in mosse.items() if g < dal), ZERO)
    iniziale = saldo if primo < inizio else sum((v for g, v in r.versamenti if g == primo), ZERO)
    mese = (f.anno - 1, 12) if primo < inizio else (dal.year, dal.month)
    try:
        cambio = f.cambi.media(*mese, f.fine)
        if cambio.provvisoria and mese != (f.fine.year, f.fine.month):
            f.medie_provvisorie[f"{MESI[mese[1] - 1]} {mese[0]}"] = cambio.fonte
    except CambioMancante:
        cambio = None
        f.problemi.append(f"Manca il cambio medio di {MESI[mese[1] - 1]} {mese[0]}.")
    saldi, g = [], dal
    while g <= f.fine:
        saldo += mosse.get(g, ZERO)
        saldi.append(saldo)
        g += timedelta(days=1)
    f.cassa = Cassa(dal, iniziale, cambio, sum(saldi, ZERO) / len(saldi), max(saldi), len(saldi))


def _quadra(f: Fascicolo, sole: list[tuple[date | None, Decimal]]) -> None:
    """La cassa e le quantità, dall'apertura all'ultima lettura del broker."""
    r = f.registro
    ops = [o for o in r.operazioni if r.letto_il is None or o.ts <= r.letto_il]
    vendite = sum((o.q * o.p for o in ops if o.lato == "sell"), ZERO)
    acquisti = sum((o.q * o.p for o in ops if o.lato == "buy"), ZERO)
    fee = sum((f.fee[o.id] for o in ops), ZERO) + sum((v for _, v in sole), ZERO)
    q = Quadratura(None, vendite, acquisti, fee, None, None, None)
    if r.versamenti is not None:
        q.versamenti = sum((v for _, v in r.versamenti), ZERO)
        q.proventi = sum((m.importo for m in r.movimenti or []), ZERO)
        q.calcolata = q.versamenti + vendite - acquisti - fee + q.proventi
        q.scarto = None if r.cassa_broker is None else r.cassa_broker - q.calcolata
    for o in ops:
        per = q.vendite_per if o.lato == "sell" else q.acquisti_per
        per[o.valuta] = per.get(o.valuta, ZERO) + o.q * o.p
    f.quadratura = q
    if q.versamenti is None:
        f.controlli.append(Controllo("Cassa", "no", "Non quadra: mancano i versamenti e le operazioni di prima, che sono "
                                                    "solo nell'estratto conto."))
    elif r.cassa_broker is None:
        f.controlli.append(Controllo("Cassa", "no", "Manca la lettura della cassa del broker."))
    else:
        # il broker arrotonda ogni operazione al centesimo: così il conto deve tornare esatto
        al_centesimo = q.versamenti - cent(fee) + q.proventi + sum(
            ((1 if o.lato == "sell" else -1) * cent(o.q * o.p) for o in ops), ZERO)
        giusto = cent(al_centesimo) == cent(r.cassa_broker)
        f.controlli.append(Controllo("Cassa", "ok" if giusto else "no",
                                     "Uguale al centesimo a quella del broker." if giusto else
                                     "Non è uguale a quella del broker: manca qualcosa."))
    f.controlli.append(_quantita(f))


def _quantita(f: Fascicolo) -> Controllo:
    r, testo = f.registro, None
    if r.quantita_broker is None:
        testo = "Nessun confronto con il broker nei nostri dati."
    elif r.confronto != "ok":
        testo = "L'ultimo confronto con il broker non è riuscito: le quantità non sono verificate."
    else:
        nostre: dict[str, Decimal] = defaultdict(Decimal)
        for o in r.operazioni:
            if r.quantita_il is None or o.ts <= r.quantita_il:
                nostre[o.symbol] += o.q if o.lato == "buy" else -o.q
        diverse = sorted(s for s in (nostre.keys() | r.quantita_broker.keys()) - set(r.in_corso)
                         if abs(nostre.get(s, ZERO) - r.quantita_broker.get(s, ZERO)) > POLVERE)
        if diverse:
            f.incerto = True
            testo = ("Diverse da quelle del broker: " + ", ".join(diverse) + ". Manca un'operazione o c'è stato un frazionamento: "
                     "i numeri dei titoli non sono mostrati.")
        elif r.in_corso:
            testo = "C'è un ordine in corso su " + ", ".join(r.in_corso) + ": da ricontrollare fra poco."
        elif r.quantita_il and any(o.ts > r.quantita_il and o.giorno <= f.fine for o in r.operazioni):
            testo = f"L'ultimo confronto con il broker, del {r.quantita_il:%d/%m/%Y}, è prima delle ultime operazioni."
    return Controllo("Quantità", "no" if testo else "ok", testo or "Uguali a quelle del broker per tutti i titoli.")


def _controlla(f: Fascicolo, pezzi: list[tuple[Operazione, Lotto, Decimal]], ops: list[Operazione]) -> None:
    storti = []
    for s in sorted({o.symbol for o in ops}):
        comprato = sum((o.q for o in ops if o.symbol == s and o.lato == "buy"), ZERO)
        venduto = sum((q for o, _, q in pezzi if o.symbol == s), ZERO)
        if comprato != venduto + sum((x.q for x in f.aperti if x.symbol == s), ZERO):
            storti.append(s)
    f.controlli.append(Controllo("Comprato e venduto", "no" if storti or f.bloccato else "ok",
                                 "Comprato = venduto + rimasto, titolo per titolo." if not storti and not f.bloccato else
                                 "Non torna: " + (", ".join(storti) or "vedi sotto che cosa manca") + "."))
    r = f.registro
    if r.movimenti is None:
        f.controlli.append(Controllo("Dividendi", "no", "Non si possono verificare: servono dall'estratto conto."))
    elif f.entrate or f.proventi_incompleti:
        f.controlli.append(Controllo("Dividendi", "avviso", "Da confrontare con il modulo 1042-S del broker."))
    else:
        f.controlli.append(Controllo("Dividendi", "ok", "Nessuno registrato dal broker."))
    usati = {o.symbol for o in f.operazioni} | {x.symbol for x in f.aperti}
    dubbi = sorted(s for s in usati if r.titoli[s].tipo == DA_CHIARIRE)
    if dubbi:
        f.problemi.append("Tipo di titolo da chiarire (azione o ETF?): " + ", ".join(dubbi) + ". Se è stato venduto, "
                          "non si sa in quale riquadro va.")
    senza = sorted(s for s in usati if not r.titoli[s].isin)
    f.controlli.append(Controllo(
        "Titoli", "no" if dubbi else "avviso" if senza else "ok",
        "Tipo da chiarire: " + ", ".join(dubbi) + "." if dubbi else
        f"Il tipo c'è per tutti; mancano ISIN e Paese di {len(senza)} titoli su {len(usati)}." if senza else
        "Tipo, ISIN e Paese ci sono per tutti."))


def _mancano(f: Fascicolo) -> None:
    r, anno, out = f.registro, f.anno, f.mancano
    if r.broker != "Alpaca":
        prima = "di tutto l'anno"
        if r.operazioni:
            g = r.operazioni[0].giorno
            prima = "prima " + ("dell'" if g.day in (8, 11) else "del ") + f"{g:%d/%m/%Y}"
        out.append(f"Estratto conto eToro dall'apertura del conto (lo scarica {r.persona}): operazioni {prima}, versamenti "
                   "veri in euro, cambi applicati, dividendi e ritenute.")
        if len(f.vendite) == 1:
            cosa = "il guadagno indicato" if f.vendite[0].risultato > 0 else "la perdita indicata"
            quante = f"{cosa} riguarda una sola vendita ({f.vendite[0].symbol.split('.')[0]})"
        else:
            quante = (f"il risultato riguarda solo {len(f.vendite)} vendite" if f.vendite else
                      "le vendite non si possono calcolare" if f.bloccato else "non ci sono vendite da calcolare")
        out += [f"Senza l'estratto {quante} e la cassa non si può quadrare.",
                "Valore iniziale e giacenza media della liquidità.",
                "Società eToro del contratto (Cipro?) per il codice Stato."]
    else:
        if not f.chiuso:
            da = f.fine + timedelta(days=1)
            da_testo = str(da.day) if da.month == 12 else f"{da:%d/%m}"
            out.append(f"Le operazioni dal {da_testo} al 31/12/{anno} e i prezzi del 31/12/{anno}.")
        if f.medio is None or f.medio.provvisoria or not f.chiuso:
            out.append(f"Il cambio medio ufficiale di dicembre {anno} (esce a gennaio)"
                       + (f": qui c'è la {f.medio.fonte}." if f.medio and f.medio.provvisoria else
                          f": qui c'è quello di {MESI[f.fine.month - 1]}." if f.medio else "."))
        out += ["Modulo 1042-S di Alpaca, da confrontare con i dividendi e gli interessi registrati." if f.entrate or
                f.proventi_incompleti else "Modulo 1042-S di Alpaca, solo se nell'anno arrivano dividendi.",
                "Conferma che non ci sono altre perdite da anni precedenti o altri conti esteri."]
    out += [f"Il cambio medio ufficiale di {mese}: qui c'è la {fonte}." for mese, fonte in f.medie_provvisorie.items()]
    noti = {"Quantità"} if r.broker != "Alpaca" else {"Quantità", "Cassa"} | ({"Dividendi"} if r.movimenti is None else set())
    out += [f"{c.nome}: {c.testo[0].lower()}{c.testo[1:]}" for c in f.controlli if c.esito == "no" and c.nome in noti]
    out += f.problemi


def _togli(f: Fascicolo) -> None:
    """Lotti in dubbio: meglio nessuna riga che una riga sbagliata."""
    f.bloccato = f.rw_incompleto = True
    f.vendite, f.vendite_etf, f.aperti, f.rw, f.proventi = [], [], [], [], f.entrate


def calcola(r: Registro, cambi: Cambi, anno: int, oggi: date) -> Fascicolo:
    f = Fascicolo(r, anno, fine_dati(anno, oggi), oggi, cambi)
    for giorno, testo, tocca in r.anomalie:
        if giorno <= f.fine:
            f.problemi.append(testo)
            f.incerto |= tocca
    if r.simulate:
        f.avvisi.append(f"Operazioni simulate, senza denaro vero, lasciate fuori: {r.simulate}.")
    for giorno, _, _ in r.correzioni:
        f.avvisi.append(f"Il {giorno:%d/%m/%Y} la cassa è stata corretta a mano nel registro: la correzione figura come "
                        "versamento ma è tecnica, quindi qui non è contata.")
    ops = []
    for o in r.operazioni:
        if o.valuta not in ("EUR", "USD"):
            f.bloccato = True
            f.problemi.append(f"{o.symbol}: prezzo in {o.valuta}, valuta non gestita; l'operazione non è contata.")
        elif o.giorno <= f.fine:
            ops.append(o)
    f.operazioni = [o for o in ops if o.giorno.year == anno]
    try:
        f.medio = cambi.media(anno, f.fine.month, f.fine)
    except CambioMancante as e:
        f.problemi.append(f"Manca il cambio medio di {e}.")
    try:
        sole = _ripartisci(f)
    except CambioMancante as e:
        f.bloccato, sole = True, []
        f.problemi.append(f"Manca il cambio BCE del {e} per una commissione.")
        for o in r.operazioni:
            f.fee.setdefault(o.id, ZERO)
    pezzi, f.aperti, scoperte = _lotti(f, ops)
    if scoperte:
        f.bloccato = f.rw_incompleto = True
        f.problemi += scoperte
    _vendite(f, pezzi)
    _movimenti(f)
    for x in f.aperti:
        try:
            x.cambio = cambi.giorno(x.op.giorno)
            x.costo = cent(x.q * x.op.p / (1 if x.op.valuta == "EUR" else x.cambio) + x.fee / x.cambio)
        except CambioMancante as e:
            f.problemi.append(f"{x.symbol}: manca il cambio BCE del {e}.")
    _rw(f, pezzi)
    _cassa(f, sole)
    _quadra(f, sole)
    _controlla(f, pezzi, ops)
    if next(c.esito for c in f.controlli if c.nome == "Cassa") != "ok":
        f.cassa = None  # giacenza e valore iniziale verrebbero da movimenti incompleti
    if f.incerto:
        _togli(f)
    f.problemi = list(dict.fromkeys(f.problemi))
    f.avvisi = list(dict.fromkeys(f.avvisi))
    _mancano(f)
    return f

