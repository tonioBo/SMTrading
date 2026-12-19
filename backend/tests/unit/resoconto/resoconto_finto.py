"""An invented month (November 2026) with the shape of `resoconto.dati.raccogli`: the tests' and the sample PDF's."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D

from smtrading.resoconto.dati import Mese, costi, migliori_peggiori

INIZIO, FINE = date(2026, 11, 1), date(2026, 11, 30)
START, END = datetime(2026, 10, 31, 23, tzinfo=UTC), datetime(2026, 11, 30, 23, tzinfo=UTC)
NOW = datetime(2026, 12, 1, 6, 30, tzinfo=UTC)


def conto(nome, inizio, fine, versati, **over):
    inizio, fine, versati = D(inizio), D(fine), D(versati)
    netto = fine - inizio - versati
    base = inizio + max(versati, D(0))
    return {"portfolio_id": nome, "name": nome, "base_currency": "EUR", "archived": False, "start_eur": inizio,
            "end_eur": fine, "change_eur": netto, "flows_eur": versati, "max_drawdown_pct": D("-2.1"), "sharpe": None,
            "return_pct": (netto / base * 100).quantize(D("0.0001")), "first_ts": START, "last_ts": END, **over}


def operazione(simbolo, giorno, netto, conto_="Portafoglio Reale USA", direzione="long"):
    chiusa = datetime(2026, 11, giorno, 15, tzinfo=UTC)
    return {"portfolio": conto_, "symbol": simbolo, "direction": direzione, "opened_at": chiusa - timedelta(days=4),
            "closed_at": chiusa, "qty": D("3.5"), "open_qty": D(0), "currency": "USD", "entry_price": D(100),
            "exit_price": D(101), "realized_pnl_eur": D(netto) + 1, "costs_eur": D(1), "net_pnl_eur": D(netto)}


def mese_finto(**over):
    conti = [conto("Portafoglio Reale USA", "5000", "5612.40", "500"),
             conto("Portafoglio Reale Europa", "3000", "2961.15", "0")]
    cambio = sum(c["change_eur"] for c in conti)  # +73.55
    giorni = [INIZIO + timedelta(days=i) for i in range(30)]
    su_e_giu = [0, 0, 3, 8, 5, -4, -22, -30, -41, -35, -28, -50, -61, -44, -30, -12, 4, 10, 2, 15, 22, 31, 18, 30, 44,
                52, 47, 60, 70, None]
    curva = []
    for g, v in zip(giorni, su_e_giu, strict=True):
        ch = cambio if v is None else D(v)
        curva.append({"day": g, "equity_eur": D(8500) + ch, "change_eur": ch,
                      "return_pct": (ch / 8500 * 100).quantize(D("0.0001"))})
    pct = curva[-1]["return_pct"]
    ops = [operazione("NVDA", 5, "48.20"), operazione("AAPL", 9, "-37.15"), operazione("MSFT", 12, "22.05"),
           operazione("ENI.MI", 13, "-12.40", "Portafoglio Reale Europa"), operazione("ISP.MI", 18, "9.90",
                                                                                     "Portafoglio Reale Europa"),
           operazione("TSLA", 20, "-5.60"), operazione("AMD", 24, "31.75")]

    def indice(sym, label, fine):
        return {"symbol": sym, "label": label, "change_pct": D(fine), "diff_pp": (pct - D(fine)).quantize(D("0.01")),
                "series": [{"day": g, "pct": (D(fine) * i / 29 + (D(i % 5) - 2) / 5).quantize(D("0.01"))
                            if i < 29 else D(fine)} for i, g in enumerate(giorni)]}

    data = {
        "title": "Resoconto di novembre 2026", "mese": Mese(INIZIO, FINE, False), "from": INIZIO, "to": FINE,
        "generated_at": NOW, "timezone": "Europe/Rome", "portfolios": conti,
        "total": {"start_eur": D(8000), "end_eur": D("8573.55"), "change_eur": cambio, "flows_eur": D(500),
                  "return_pct": pct, "max_drawdown_pct": D("-2.1"), "curve": curva},
        "benchmarks": [indice("SPY", "SPY", "2.10"), indice("QQQ", "QQQ", "-0.85"), indice("VWCE.DE", "VWCE", "1.32")],
        "operations": {"fills": 18, "fees_eur": D("7.00"), "trades_opened": 9, "trades_closed": 7,
                       "realized_pnl_eur": D("63.75"), "costs_eur": D("7.00"), "net_pnl_eur": D("56.75"),
                       "trades": ops, "trades_total": 7},
        "chiuse": migliori_peggiori(ops, START, END),
        "costi": costi({"cost_usd": D("61.30"), "billed_usd": D("4.10"), "runs": 412, "agents": [
            {"agent": "Portfolio Manager", "cost_usd": D("30.20"), "billed_usd": D("4.10"), "runs": 160},
            {"agent": "Risk Manager", "cost_usd": D("18.10"), "billed_usd": D(0), "runs": 140},
            {"agent": "Quant Researcher", "cost_usd": D("13.00"), "billed_usd": D(0), "runs": 112}]},
            cambio, D("0.86")),
        "posizioni": [
            {"symbol": "GOOGL", "portfolio_name": "Portafoglio Reale USA", "qty": D("2.25"), "value_eur": D("612.30"),
             "pnl_eur": D("18.44"), "pnl_pct": D("3.10"), "stop": {"price": D(150)}},
            {"symbol": "STLAM.MI", "portfolio_name": "Portafoglio Reale Europa", "qty": D(40),
             "value_eur": D("371.20"), "pnl_eur": D("-9.60"), "pnl_pct": D("-2.52"), "stop": None}],
        "guasti": {
            "rifiuti": [{"motivo": "aperture sospese", "n": 4}, {"motivo": "prezzo non aggiornato", "n": 2}],
            "rifiuti_totale": 6, "veti": 3,
            "blocchi": [{"dal": START + timedelta(days=6), "al": START + timedelta(days=7), "portafoglio": None,
                         "motivo": "Giornata di dati importanti: si aspetta l'uscita, poi si riapre. Così non si "
                                   "compra durante l'oscillazione più forte"}],
            "fermi": [{"at": START + timedelta(days=11), "testo": "Conto reale non raggiungibile: Alpaca"}],
            "buchi": [{"dal": START + timedelta(days=20), "al": START + timedelta(days=20, minutes=145),
                       "minuti": 145}]},
        "simulati": {"portfolios": [conto("Laboratorio", "10000", "10120", "0"),
                                    conto("Ricerca · Strategia con un nome molto lungo, soglia d'entrata da 30 a 37,5 "
                                          "e periodo da 3 a 5 giorni", "1000", "981.5", "0")],
                     "total": {"start_eur": D(11000), "end_eur": D("11101.50"), "change_eur": D("101.50"),
                               "flows_eur": D(0), "return_pct": D("0.9227")},
                     "operations": {"trades_closed": 12, "net_pnl_eur": D("88.10")}},
        "commento": {"testo": None, "fonte": None, "esito": None, "modello": None},
    }
    data.update(over)
    return data


def mese_vuoto():
    """No snapshots, no operations, no costs, no indices, no rate."""
    none = {"start_eur": None, "end_eur": None, "change_eur": None, "flows_eur": None, "return_pct": None}
    return mese_finto(
        portfolios=[conto("Portafoglio Reale USA", "1", "1", "0") | none], total={**none, "curve": []},
        benchmarks=[{"symbol": s, "label": s.removesuffix(".DE"), "change_pct": None, "diff_pp": None, "series": []}
                    for s in ("SPY", "QQQ", "VWCE.DE")],
        chiuse=migliori_peggiori([], START, END),
        costi=costi({"cost_usd": D(0), "billed_usd": D(0), "runs": 0, "agents": []}, None, None),
        posizioni=[], simulati=None,
        guasti={"rifiuti": [], "rifiuti_totale": 0, "veti": 0, "blocchi": [], "fermi": [], "buchi": []})
