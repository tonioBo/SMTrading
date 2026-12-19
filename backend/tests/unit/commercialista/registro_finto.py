"""Un registro inventato per le prove del fascicolo: nessun dato vero."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D

from smtrading.commercialista import titoli
from smtrading.commercialista.cambi import Cambi
from smtrading.commercialista.dati import Commissione, Movimento, Operazione, Registro

OGGI = date(2026, 4, 1)


def cambi(fino=date(2026, 12, 31), valore="1.25"):
    g, out = date(2025, 12, 1), {}
    while g <= fino:
        if g.weekday() < 5:
            out[g] = D(valore)
        g += timedelta(days=1)
    return Cambi(out, ufficiali={(2026, 12): (D("1.25"), "ufficiale finto"), (2025, 12): (D("1.25"), "ufficiale finto"),
                                 (2026, 3): (D("1.25"), "ufficiale finto")})


def op(giorno, symbol, lato, q, p, v="USD", fee="0", ora=15):
    ts = datetime(giorno.year, giorno.month, giorno.day, ora, tzinfo=UTC)
    return Operazione(id=f"{symbol}-{giorno}-{lato}-{ora}", ts=ts, giorno=giorno, symbol=symbol, lato=lato, q=D(q), p=D(p),
                      valuta=v, fee=D(fee))


TITOLI = {
    "AAA": titoli.Titolo("AAA", "Azienda Alfa Inc.", titoli.AZIONE),
    "BBB": titoli.Titolo("BBB", "Azienda Beta Inc.", titoli.AZIONE),
    "FUE": titoli.Titolo("FUE", "Fondo Prova UCITS ETF", titoli.ETF_UCITS, "IE0000000000", "040", "Irlanda"),
    "FUS": titoli.Titolo("FUS", "Fondo Prova Trust", titoli.ETF_USA),
}


def registro(ops, **k):
    """Un conto Alpaca inventato che quadra, salvo i campi dati a mano."""
    vers = k.pop("versamenti", [(date(2026, 3, 1), D(1000))])
    div = k.pop("movimenti", [])
    fee = k.pop("commissioni", [])
    cassa = sum((v for _, v in vers or []), D(0)) + sum((m.importo for m in div or []), D(0)) - sum((c.importo for c in fee), D(0))
    quantita = {}
    for o in ops:
        segno = 1 if o.lato == "buy" else -1
        cassa -= round(segno * o.q * o.p, 2) + o.fee
        quantita[o.symbol] = quantita.get(o.symbol, D(0)) + segno * o.q
    letto = max([datetime(2026, 4, 1, 12, tzinfo=UTC), *(o.ts + timedelta(hours=1) for o in ops)])
    base = {
        "id": "conto", "broker": "Alpaca", "persona": "Prova", "operazioni": ops, "commissioni": fee, "versamenti": vers, "movimenti": div,
        "titoli": {o.symbol: TITOLI[o.symbol] for o in ops},
        "prezzi": {s: {date(2026, 3, 31): D(20), date(2025, 12, 31): D(15), date(2026, 12, 31): D(30)} for s in TITOLI},
        "cassa_broker": cassa, "letto_il": letto,
        "quantita_broker": {s: q for s, q in quantita.items() if q},
        "quantita_il": letto, "correzioni": [], "anomalie": []}
    return Registro(**(base | k))


__all__ = ["Commissione", "Movimento"]
