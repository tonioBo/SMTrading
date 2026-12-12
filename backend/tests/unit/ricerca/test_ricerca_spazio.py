"""The search space: messa a punto around the approved strategies, the new combinations, the refine pass and the
Italian descriptions."""

import uuid
from decimal import Decimal
from types import SimpleNamespace

from smtrading.backtest import research, strategies
from smtrading.ricerca import spazio

D = Decimal


def approved(ref="STR-1", type_="rsi_reversion", params=None, symbols=("AAPL", "MSFT"), tf="1d"):
    return SimpleNamespace(ref=ref, name="RSI rimbalzo", type=type_,
                           params=params if params is not None else {"period": 14, "buy_below": 30,
                                                                     "sell_above": 70},
                           timeframe=tf, symbols=list(symbols),
                           portfolios=[SimpleNamespace(id=uuid.UUID(int=1))])


def test_messa_a_punto_grid_around_parent():
    fams = spazio.famiglie_messa_a_punto([approved()])
    assert len(fams) == 1
    f = fams[0]
    assert f.tipo == "messa_a_punto" and f.strategia == "rsi_reversion" and f.genitore_ref == "STR-1"
    assert f.chiave == "mp|rsi_reversion|AAPL,MSFT"
    assert f.simboli == ("AAPL", "MSFT")
    assert 14 in f.griglia["period"] and D(30) in f.griglia["buy_below"]
    assert f.griglia["sma_filter"] == [0, 200]
    combos, _, _ = research.expand_grid(f.strategia, f.base, f.griglia)
    assert len(combos) > 50
    assert f.genitore_params == strategies.validate_params("rsi_reversion", approved().params)


def test_messa_a_punto_skips_what_it_cannot_tune():
    skipped = [approved(type_="buy_and_hold", params={}), approved(type_="lab", params={}),
               approved(tf="1h"), approved(symbols=()), approved(type_="ignoto")]
    assert spazio.famiglie_messa_a_punto(skipped) == []
    # two strategies of the same type on the same symbols: one family
    assert len(spazio.famiglie_messa_a_punto([approved(), approved(ref="STR-2")])) == 1


def test_new_families_cover_pieces():
    p = spazio.Paniere(chiave="p:1", portafoglio_id=str(uuid.UUID(int=1)), nome="Alpaca", valuta="USD",
                       simboli=("AAPL", "MSFT", "SPY"))
    fams = spazio.famiglie_nuove([p])
    assert len(fams) == 6 * 5 * 3
    keys = {f.chiave for f in fams}
    assert "nuova|rsi|media|trend|p:1" in keys
    for f in fams:
        combos, _, _ = research.expand_grid("combinata", f.base, f.griglia)
        assert combos, f.chiave
        assert len(combos) <= 400
        assert f.valuta == "USD" and f.simboli == p.simboli


def test_refine_midpoints():
    grid = {"period": [5, 10, 20], "buy_below": [D(20), D(30)], "fixed": [1]}
    best = {"period": 10, "buy_below": D(30), "fixed": 1}
    out = spazio.raffina(grid, best)
    assert out["period"] == [8, 10, 15]
    assert out["buy_below"] == [D(25), D(30)]
    assert "fixed" not in out
    assert spazio.raffina({"a": [1, 2]}, {"a": 1}) == {}  # nothing between 1 and 2


def test_differenze_italian():
    text = spazio.differenze("rsi_reversion", {"period": 14, "buy_below": D(30), "sma_filter": 0},
                             {"period": 14, "buy_below": D(25), "sma_filter": 200})
    assert text == "soglia d'entrata da 30 a 25, filtro trend SMA da nessuno a 200"
    assert spazio.differenze("rsi_reversion", {"period": 14}, {"period": 14}) == "stessi parametri"


def test_nome_candidata():
    f = spazio.famiglie_messa_a_punto([approved()])[0]
    assert spazio.nome_candidata(f, {**f.genitore_params, "buy_below": D(25)}).startswith("RSI rimbalzo · ")


def test_long_keys_are_bounded():
    from smtrading.ricerca.spazio import chiave_limitata
    long = "mp|rsi_reversion|" + ",".join(f"SYM{i:03d}.MI" for i in range(40))
    k = chiave_limitata(long)
    assert len(k) <= 200 and k != chiave_limitata(long + "X") and chiave_limitata("corta") == "corta"
