"""The ranking of the daily summary: the names stay distinct (owner 13/12: REA and RIT both read
«Portafoglio Reale»)."""

from decimal import Decimal as D

from smtrading.telegram.summaries import NAME_WIDTH, RankRow, ranking_table, short_name


def test_real_accounts_read_apart():
    table = ranking_table([RankRow("Portafoglio Reale Europa", D("0.1"), D(0), 0, True),
                           RankRow("Portafoglio Reale USA", D("0.5"), D(-1), 2, True)])
    names = [line[:NAME_WIDTH].strip() for line in table.split("\n")[2:]]
    assert names == ["Reale Europa", "Reale USA"]


def test_short_name():
    assert short_name("Portafoglio Reale USA") == "Reale USA"
    assert short_name("portafoglio  prova") == "prova"
    assert short_name("Portafoglio") == "Portafoglio"  # nothing left: kept whole
    assert short_name("Un nome molto lungo che va troncato") == "Un nome molto lun…"
    assert len(short_name("x" * 40)) == NAME_WIDTH
