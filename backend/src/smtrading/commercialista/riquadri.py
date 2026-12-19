"""Dal `Fascicolo` ai riquadri da copiare e alla tabella di quadratura: gli stessi per pagina, PDF ed Excel."""

import re
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

from smtrading.commercialista.cambi import MESI
from smtrading.commercialista.motore import Fascicolo, cent, euro
from smtrading.commercialista.regole import modello
from smtrading.commercialista.titoli import ETF_USA

VUOTO, MANCA = "vuoto", "manca"
# codice Stato del broker: istruzioni 730/2026, «Elenco Paesi e Territori esteri»
STATO_BROKER = {"Alpaca": "069", "eToro": "101"}
PROMEMORIA = "Promemoria, non consulenza: ogni importo va controllato da chi presenta la dichiarazione."
_SECONDO = re.compile(r"\((\w+): ([\d.,]+) \$\)")


def it(x, n: int = 2) -> str:
    t = f"{Decimal(x):,.{n}f}".replace(",", "_").replace(".", ",").replace("_", ".")
    return t.replace("-", "−")


def corto(x: Decimal) -> str:
    """105 e non 105,00; 105,50 resta."""
    return it(x, 0 if x == x.to_integral_value() else 2)


def qta(x: Decimal) -> str:
    return f"{x.normalize():f}".replace(".", ",")


@dataclass(frozen=True)
class Riquadro:
    modello: str  # «730» o «Redditi PF»
    rigo: str
    colonna: str
    cosa: str
    valore: str | int
    nota: str = ""


def _capitale(f: Fascicolo) -> list[tuple[str, str | None, Decimal]]:
    """(lettera, Stato, lordo in euro): un rigo M31 / RM31 ciascuno; Stato None se il rigo non si può scrivere."""
    somme: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    for p in f.proventi:
        if p.lettera != "4":
            somme[p.lettera, (p.stato or "") if p.certo else ""] += p.lordo_eur
    return [(a, b or None, v) for (a, b), v in sorted(somme.items())]


def _capitale_manca(f: Fascicolo) -> bool:
    """Un provento non contato, o una vendita non calcolata che potrebbe essere di un ETF."""
    return f.proventi_incompleti or f.bloccato or f.registro.movimenti is None and f.registro.broker == "Alpaca"


def _solo_titoli(f: Fascicolo) -> bool:
    """eToro: l'IVAFE è quella dei titoli, la liquidità sta solo nell'estratto conto."""
    return f.cassa is None and f.registro.broker != "Alpaca"


def ivafe_totale(f: Fascicolo) -> Decimal | None:
    if f.rw_incompleto or f.giacenza_eur is None and not _solo_titoli(f):
        return None
    return f.ivafe + cent(f.ivafe_conto)


def imposta_capitale(f: Fascicolo) -> int | None:
    if _capitale_manca(f) or any(dove is None for _, dove, _ in _capitale(f)):
        return None
    return sum(euro(euro(v) * Decimal("0.26")) for _, _, v in _capitale(f))


def riquadri(f: Fascicolo) -> list[Riquadro]:
    out: list[Riquadro] = []
    m, persona, etoro = modello(f.anno), f.registro.persona, f.registro.broker != "Alpaca"
    stato = STATO_BROKER[f.registro.broker]
    diff, guadagno = f.differenza, f.differenza > 0
    perdita = -diff if diff < 0 else 0
    blocco = f.bloccato
    capitale = _capitale(f)
    altri = sum((p.lordo_eur for p in f.proventi if p.lettera == "4"), Decimal(0))
    c = f.cassa
    manca_capitale = _capitale_manca(f)
    liquidita = (f"{euro(c.iniziale / c.cambio_iniziale.valore)} e {euro(f.giacenza_eur)}"
                 if c and c.cambio_iniziale and f.giacenza_eur is not None else MANCA)

    def o_manca(x):
        return MANCA if blocco else x if f.vendite else VUOTO

    def rw(x):
        return MANCA if f.rw_incompleto else x if f.rw else VUOTO

    for mod, r in m.righi.items():
        pf, t = mod == "Redditi PF", r["quadro"]

        def metti(rigo, colonna, cosa, valore, nota="", mod=mod):
            out.append(Riquadro(mod, rigo, colonna, cosa, valore, nota))

        metti(r["azioni"], "1", "Totale incassato dalle vendite", o_manca(euro(f.incasso)), "somma delle vendite in euro")
        metti(r["azioni"], "2", "Totale dei costi", o_manca(euro(f.costo)), "costo LIFO più commissioni")
        metti(r["perdite_prima"], "1", "Perdite degli anni prima", VUOTO, "nessuna nei nostri dati; chiedere a " + persona
              if not f.registro.operazioni or f.registro.operazioni[0].giorno.year >= f.anno else
              f"vedi il fascicolo {f.anno - 1} e chiedere a {persona}")
        if pf:
            metti("RT52", "2" if guadagno else "1", "Guadagno" if guadagno else "Perdita", o_manca(abs(diff) or VUOTO),
                  "RT11 col. 1 meno col. 2")
            metti("RT72", "1", "Imponibile", o_manca(diff if guadagno else VUOTO))
            metti("RT73 e RT74", "1", "Imposta 26%", o_manca(f.imposta if guadagno else VUOTO), f"F24 codice {m.f24['azioni']}")
            metti("RT102", "5", f"Perdita {f.anno} da riportare", o_manca(perdita or VUOTO), "si usa nei 4 anni dopo")
        else:
            metti("730-3 rigo 150", "2", f"Perdita {f.anno} da riportare", o_manca(perdita or VUOTO),
                  "la calcola chi presta assistenza: non si scrive nel quadro T")
        if not capitale:
            metti(r["capitale"], "1–4", "Dividendi e guadagni da ETF UCITS", MANCA if etoro or manca_capitale else VUOTO,
                  "da prendere dall'estratto conto eToro" if etoro else "vedi che cosa manca" if manca_capitale else "nessuno registrato")
        nomi = {"B": "Guadagni e proventi da ETF UCITS", "G": "Interessi", "H": "Dividendi esteri"}
        for n, (lettera, dove, lordo) in enumerate(capitale, 1):
            rigo = r["capitale"] + (f" ({n})" if n > 1 else "")
            manca = manca_capitale or dove is None
            metti(rigo, "1–4", nomi[lettera], MANCA if manca else f"{lettera} / {dove} / {euro(lordo)} / 26",
                  f"lettera {lettera}; mancano lo Stato o il tipo del titolo" if dove is None else "vedi che cosa manca" if manca else
                  "lettera, Stato, lordo, aliquota" + ("; non ci sono quelli dell'estratto conto" if etoro else ""))
            if pf:
                metti(rigo, "8", "Imposta 26%", MANCA if manca else euro(euro(lordo) * Decimal("0.26")), f"F24 codice {m.f24['capitale']}")
        if altri or manca_capitale and any(t.tipo == ETF_USA for t in f.registro.titoli.values()):
            metti(r["altri"], "1 e 2", "Proventi da ETF non UCITS", MANCA if manca_capitale else f"4 / {euro(altri)}",
                  "entrano nell'IRPEF ordinaria; da confermare")
        w = r["estero"]
        metti(w + "1", "1 / 3 / 4 / 5 / 6", "Titoli: codici",
              f"1 / {m.codice_deposito} / {stato} / 100 / 1" if f.rw or f.rw_incompleto else VUOTO,
              "proprietà, conto deposito titoli, Stato, quota %, valore di mercato")
        metti(w + "1", "7", "Titoli: valore iniziale", rw(euro(f.rw_iniziale)), "somma dei lotti (vedi dettaglio)")
        metti(w + "1", "8", "Titoli: valore finale", rw(euro(f.rw_finale)), "somma dei lotti (vedi dettaglio)")
        metti(w + "1", "10", "Titoli: giorni", rw(euro(f.rw_giorni)), "media pesata" + ("" if f.chiuso else "; a fine anno cambierà"))
        quadri = (["3"] if f.vendite or blocco else []) + (["2"] if any(x[0] != "G" for x in capitale) else []) + (["1"] if altri else [])
        metti(w + "1", "14", "Titoli: quadri compilati", 
              MANCA if manca_capitale else VUOTO if not f.rw else quadri[0] if len(quadri) == 1 else "4" if quadri else "5",
              "ETF USA: codice da chiedere al commercialista, il 730 scrive 1 per il rigo D4" if altri else "nessun reddito quest'anno" if not quadri else "più quadri insieme" if len(quadri) > 1 else
              f"solo quadro {t}; con i dividendi diventa 4" if quadri == ["3"] else "un solo quadro")
        if pf:
            metti(w + "1", "29 e 30", "IVAFE titoli 0,20%", rw(euro(f.ivafe)), f"calcolo esatto: {it(f.ivafe)} €")
        if c is None and not etoro:
            no = "la cassa non torna o mancano i versamenti"
            metti(w + "2", "1 / 3 / 4 / 5 / 6", "Liquidità: codici", f"1 / 1 / {stato} / 100 / 2", "conto, Stato, quota %, valore nominale")
            metti(w + "2", "7 e 8", "Liquidità: iniziale e media", MANCA, no)
            metti(w + "2", "14 e 16", "Liquidità: quadri e solo monitoraggio", MANCA, no)
            if pf:
                metti("RW6", "1 e 5", "IVAFE totale", MANCA, no)
            continue
        metti(w + "2", "1 / 3 / 4 / 5 / 6", "Liquidità: codici", f"1 / 1 / {stato} / 100 / 2", "conto, Stato, quota %, valore nominale")
        if c is None:
            metti(w + "2", "7 e 8", "Liquidità: iniziale e media", MANCA, "serve l'estratto conto eToro")
        else:
            metti(w + "2", "7 e 8", "Liquidità: iniziale e media", liquidita,
                  "manca il cambio medio" if liquidita == MANCA else "giacenza media da 5.000 € in su: IVAFE fissa" if f.ivafe_conto else "giacenza media sotto 5.000 €: niente IVAFE")
        frutti = "2" if any(x[0] == "G" for x in capitale) else "5"
        if f.ivafe_conto:
            metti(w + "2", "10 e 14", "Liquidità: giorni e quadri", f"{c.giorni} e {frutti}", "")
            if pf:
                metti(w + "2", "29 e 30", "IVAFE liquidità", euro(f.ivafe_conto), "34,20 € per l'anno intero")
        elif frutti == "5":
            metti(w + "2", "14 e 16", "Liquidità: senza frutti, solo monitoraggio", "5 e casella barrata", "")
        else:
            metti(w + "2", "14 e 16", "Liquidità: con interessi, solo monitoraggio", "2 e casella barrata", "")
        if pf:
            metti("RW6", "1 e 5", "IVAFE totale", VUOTO if not f.rw and not f.rw_incompleto and not f.ivafe_conto else
                  MANCA if ivafe_totale(f) is None else euro(f.ivafe) + euro(f.ivafe_conto),
                  f"F24 codice {m.f24['ivafe']}; fino a 12 € non si versa" + ("; solo i titoli, la liquidità manca" if _solo_titoli(f) else ""))
    return out


def _elenco(voci: list[str]) -> str:
    return " e ".join([", ".join(voci[:-1]), voci[-1]] if len(voci) > 1 else voci)


def quadratura(f: Fascicolo) -> list[tuple[str, str, str]]:
    """(voce, importo, nota): la cassa dall'apertura del conto all'ultima lettura del broker."""
    r, q = f.registro, f.quadratura
    letta = (it(r.cassa_broker) + " $" if r.cassa_broker is not None else MANCA,
             f"lettura del {r.letto_il:%d/%m}" if r.letto_il else "nessuna lettura")
    if q.versamenti is None:
        etoro = r.broker != "Alpaca"
        voci: dict[str, list[Decimal]] = defaultdict(list)
        for o in r.operazioni:
            voci[o.symbol] += ([o.fee] if o.fee else []) + [c.importo for c in r.commissioni if c.operazione == o.id]
        secondo = next((x for _, _, nota in r.correzioni if (x := _SECONDO.search(nota))), None)
        venduti = list(dict.fromkeys(o.symbol.split(".")[0] for o in r.operazioni if o.lato == "sell"))
        return [
            ("Versamenti", MANCA, f"{secondo[2]} $ in tutto secondo {secondo[1]}: da provare con l'estratto" if secondo
             else "servono dall'estratto conto"),
            *((f"{nome} in {'dollari' if v == 'USD' else 'euro'}", f"{it(somme.get(v, 0), 3)} {'$' if v == 'USD' else '€'}", nota)
              for v in sorted(q.acquisti_per) for nome, somme, nota in (
                  ("Acquisti", q.acquisti_per, "eToro li ha pagati in dollari al suo cambio" if etoro and v == "EUR" else ""),
                  ("Vendite", q.vendite_per, ", ".join(venduti)))),
            ("Commissioni", it(q.commissioni) + " $", ", ".join(
                f"{s.split('.')[0]} {' + '.join(corto(x) for x in v)}" for s, v in voci.items() if v)),
            ("Cassa del broker", *letta),
            ("Esito", "NON QUADRATO", "mancano i dollari davvero versati e spesi" if etoro else "mancano i versamenti di questo portafoglio"),
        ]
    importi = {c.importo for c in r.commissioni}
    tipi = _elenco(list(dict.fromkeys(c.tipo for c in r.commissioni if c.tipo)))
    nota_fee = (f"{tipi or 'addebitate a parte'}, {len(r.commissioni)} voci"
                + (f" da {it(next(iter(importi)))} $" if len(importi) == 1 else "")) if r.commissioni else "nessuna"
    return [
        ("Versamenti", it(q.versamenti) + " $", "; ".join(f"{g:%d/%m}: {corto(v)} $" for g, v in r.versamenti)),
        ("+ Vendite", it(q.vendite, 4) + " $", ""), ("− Acquisti", it(q.acquisti, 4) + " $", ""),
        ("− Commissioni", it(q.commissioni) + " $", nota_fee),
        ("+ Dividendi", it(q.proventi) + " $", "dividendi e interessi, tolta la ritenuta estera" if r.movimenti else
         f"nessuno registrato dal broker fino al {f.oggi:%d/%m}"),
        ("= Cassa calcolata", it(q.calcolata, 4) + " $", ""), ("Cassa del broker", *letta),
        ("Differenza", it(q.scarto, 4) + " $" if q.scarto is not None else MANCA,
         "arrotondamenti al centesimo delle singole operazioni" if next(c for c in f.controlli if c.nome == "Cassa").esito == "ok"
         else "NON QUADRATO: manca qualcosa"),
    ]


def titolo_dati(f: Fascicolo) -> str:
    if f.parziale:
        return f"PARZIALE – dati al {f.fine:%d/%m/%Y}"
    return f"Fascicolo con dati al {f.fine:%d/%m/%Y}"


def testo_modelli(f: Fascicolo) -> str:
    m = modello(f.anno)
    if not m.da_ricontrollare:
        return f"I righi sono quelli dei modelli {m.anno_modello} (redditi {m.anno})."
    return (f"I righi sono quelli dei modelli {m.anno_modello} (redditi {m.anno}): vanno ricontrollati sui modelli "
            f"{f.anno + 1} quando escono.")


def voci_brevi(f: Fascicolo) -> list[tuple[str, str, str]]:
    """Le righe di «In breve»."""
    n = len(f.vendite)
    guadagno = f.differenza > 0
    entrate, imposta, ivafe = f.entrate, imposta_capitale(f), ivafe_totale(f)
    etf = sum((v.risultato for v in f.vendite_etf), Decimal(0))
    in_portafoglio = sum((x.finale for x in f.rw if x.nota == "in portafoglio"), Decimal(0))
    soldi = (lambda x: MANCA) if f.bloccato else (lambda x: it(x) + " €")
    out = [
        ("Vendite", soldi(f.incasso), "nessuna vendita" if not n else "una sola vendita" if n == 1 else f"{n} vendite"),
        ("Costi", soldi(f.costo), "con le commissioni"),
        ("Guadagno" if f.incasso > f.costo else "Perdita", soldi(f.incasso - f.costo),
         "le vendite non si possono calcolare: vedi che cosa manca" if f.bloccato else f"nei modelli, a euro interi: {abs(f.differenza)} €"),
        ("Imposta sui guadagni", MANCA if f.bloccato else f"{f.imposta} €",
         "26%, F24 codice " + modello(f.anno).f24["azioni"] if guadagno else "nessuna: c'è una perdita" if f.differenza < 0
         else "nessuna"),
    ]
    if f.vendite_etf:
        out.append(("Guadagni da ETF", it(etf) + " €", "a parte: non si compensano con le perdite"))
    if f.registro.movimenti is None or f.proventi_incompleti:
        out.append(("Dividendi", MANCA, "da prendere dall'estratto conto" if f.registro.movimenti is None else "vedi che cosa manca"))
    else:
        out.append(("Dividendi", it(sum((p.lordo_eur for p in entrate), Decimal(0))) + " €",
                    "lordi, con gli interessi" if entrate else "nessuno registrato"))
    if f.proventi or f.proventi_incompleti:
        out.append(("Imposta su dividendi ed ETF", MANCA if imposta is None else f"{imposta} €", "26%, F24 codice " + modello(f.anno).f24["capitale"]))
    return [*out, ("IVAFE", MANCA if ivafe is None else it(ivafe) + " €", "fino a 12 € non si versa"),
            ("Titoli in portafoglio", MANCA if f.rw_incompleto else it(in_portafoglio) + " €", f"prezzi del {f.fine:%d/%m/%Y}")]


def testo_liquidita(f: Fascicolo) -> str | None:
    c = f.cassa
    if c is None:
        return None
    t = (f"Liquidità: giacenza media {it(c.media)} $ dal {c.dal:%d/%m/%Y} al {f.fine:%d/%m/%Y} ({c.giorni} giorni), massimo "
         f"{it(c.massimo)} $. Valore iniziale {corto(c.iniziale)} $")
    if c.cambio_iniziale is None:
        return t + "."
    mese = 12 if c.dal.month == 1 and c.dal.day == 1 else c.dal.month
    tipo = "provvisorio" if c.cambio_iniziale.provvisoria else "ufficiale"
    return t + f" al cambio medio {tipo} di {MESI[mese - 1]} ({it(c.cambio_iniziale.valore, 4)})."
