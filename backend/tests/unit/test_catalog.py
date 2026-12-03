import re
from decimal import Decimal

import pytest

from smtrading.instruments.catalog import CATALOG_DIR, load_catalog, parse_row, read_file
from smtrading.instruments.market_hours import EU_SUFFIXES, MARKETS
from smtrading.instruments.models import AssetClass
from smtrading.instruments.taxonomy import EQUITY_SECTORS, ETF_TYPES, INDICES, SECTORS

ROWS = load_catalog()
def test_catalog_size_and_unique_symbols():
    """The 2026-12 enlargement («Catalogo più grande»): every liquid US stock and ETF, the liquid shares of
    the main European markets and the Xetra ETFs, the coins on both Binance and Kraken."""
    assert len(ROWS) >= 4500
    assert len({r.symbol for r in ROWS}) == len(ROWS)
    assert len({r.symbol.upper() for r in ROWS}) == len(ROWS)
    by_class = {ac: sum(r.asset_class == ac for r in ROWS) for ac in AssetClass}
    assert 3000 <= by_class[AssetClass.us_equity] <= 4000
    assert 1200 <= by_class[AssetClass.eu_equity] <= 2000
    assert by_class[AssetClass.crypto] >= 100 and by_class[AssetClass.forex] >= 20
    by_market = {m: sum(r.market == m for r in ROWS) for m in MARKETS}
    assert by_market["NYSE"] + by_market["NASDAQ"] >= 3000
    assert by_market["MTA"] >= 100 and by_market["XETRA"] >= 500
    assert by_market["EURONEXT_PARIS"] >= 120 and by_market["SIX"] >= 100
    assert by_market["STOCKHOLM"] >= 150 and by_market["EURONEXT_AMSTERDAM"] >= 50
    assert all(by_market[m] >= 10 for m in MARKETS), by_market


@pytest.mark.parametrize("path", sorted(CATALOG_DIR.glob("*.csv")), ids=lambda p: p.name)
def test_catalog_files_sorted_by_symbol(path):
    comments, rows, _ = read_file(path)
    symbols = [r["symbol"] for r in rows]
    assert symbols == sorted(symbols)
    if path.stem != "forex":  # the source and the date of the enlarged files
        assert any("2026-12-02" in c for c in comments), path.name


def test_known_listings_of_the_enlargement():
    """A few rows mapped by hand-checkable rules: Yahoo suffix -> market and currency; share classes."""
    by = {r.symbol: r for r in ROWS}
    expected = {
        "ASML.AS": ("EURONEXT_AMSTERDAM", "EUR"), "SAP.DE": ("XETRA", "EUR"), "NESN.SW": ("SIX", "CHF"),
        "NOVO-B.CO": ("COPENHAGEN", "DKK"), "ERIC-B.ST": ("STOCKHOLM", "SEK"), "NOKIA.HE": ("HELSINKI", "EUR"),
        "EQNR.OL": ("OSLO", "NOK"), "ITX.MC": ("MADRID", "EUR"), "ABI.BR": ("EURONEXT_BRUSSELS", "EUR"),
        "EBS.VI": ("VIENNA", "EUR"), "GALP.LS": ("EURONEXT_LISBON", "EUR"), "KRZ.IR": ("EURONEXT_DUBLIN", "EUR"),
        "CROX": ("NASDAQ", "USD"), "IBIT": ("NASDAQ", "USD"), "LAZ": ("NYSE", "USD"),
    }
    for sym, (market, currency) in expected.items():
        assert (by[sym].market, by[sym].currency) == (market, currency), sym
    assert by["ASML.AS"].indices == ("AEX",) and by["NESN.SW"].indices == ("SMI",)
    assert by["CROX"].indices == ("SP400",) and by["VWCE.DE"].sector == "ETF"
    # London is quoted in pence: not in the catalog (hours only, plan 9)
    assert not any(r.symbol.endswith(".L") for r in ROWS)
    assert by["SUI-USD"].provider_symbols.get("yahoo") == "SUI20947-USD"  # older rows untouched


def test_catalog_covers_indices_and_etfs():
    symbols = {r.symbol for r in ROWS}
    sample = {
        "BRK-B", "BF-B", "JPM", "WMT", "NVDA", "COST",  # S&P 500 / Nasdaq-100
        "IVV", "VTV", "SCHD", "AGG", "BND", "TQQQ", "SQQQ", "GLD",  # US ETFs
        "SWDA.MI", "CSSPX.MI", "CW8.PA", "MEUD.PA",  # UCITS ETFs
        "BMPS.MI", "HEI.DE", "SY1.DE", "LHA.DE", "MC.PA", "ENX.PA",  # FTSE MIB/DAX/MDAX/CAC
        "BTC-USD", "HYPE-USD", "ONDO-USD",  # crypto
    }
    assert sample <= symbols, sorted(sample - symbols)


def test_catalog_provider_overrides():
    for row in ROWS:
        if row.asset_class == AssetClass.us_equity and "-" in row.symbol:  # share classes
            dotted = row.symbol.replace("-", ".")
            assert {row.provider_symbols.get(p) for p in ("alpaca", "finnhub", "twelvedata")} == {
                dotted}, row.symbol
        if row.asset_class == AssetClass.crypto:  # CoinGecko needs the coin id
            assert row.provider_symbols.get("coingecko", "").endswith(":usd"), row.symbol


def test_catalog_yahoo_ids_of_recent_coins():
    """Yahoo lists coins that share a ticker under `<TICKER><id>-USD`: without the override
    every Yahoo call answers «possibly delisted» (checked live 2026-11-21, prices matching
    Kraken: ASTER 0.489, CC 0.0764, HYPE 60.5, PEARL 1.87)."""
    by_symbol = {r.symbol: r for r in ROWS}
    expected = {"ASTER-USD": "ASTER36341-USD", "CC-USD": "CC37263-USD",
                "HYPE-USD": "HYPE32196-USD", "PEARL-USD": "PEARL41876-USD"}
    for symbol, yahoo in expected.items():
        assert by_symbol[symbol].provider_symbols.get("yahoo") == yahoo, symbol


@pytest.mark.parametrize("row", ROWS, ids=lambda r: r.symbol)
def test_catalog_row_is_consistent(row):
    assert row.market in MARKETS
    assert row.lot_size > 0 and row.tick_size > 0
    assert re.fullmatch(r"[A-Z0-9][A-Z0-9.\-]{0,63}", row.symbol)
    if row.asset_class == AssetClass.us_equity:
        assert row.market in ("NASDAQ", "NYSE") and row.currency == "USD"  # shortable as Alpaca says
        assert (row.tick_size, row.lot_size) == (Decimal("0.0001"), Decimal("0.000001"))
    elif row.asset_class == AssetClass.eu_equity:
        assert EU_SUFFIXES[row.symbol.rsplit(".", 1)[1]] == (row.market, row.currency)
        assert (row.tick_size, row.lot_size, row.shortable) == (Decimal("0.0001"), 1, True)
    elif row.asset_class == AssetClass.crypto:
        assert row.market == "CRYPTO" and row.symbol.endswith("-USD") and row.currency == "USD"
        assert row.tick_size == row.lot_size == Decimal("0.00000001") and not row.shortable
        assert not row.symbol.startswith(("USDT-", "USDC-", "DAI-"))  # no stablecoins
    else:
        assert row.market == "FX" and re.fullmatch(r"[A-Z]{6}", row.symbol)
        assert row.currency == row.symbol[3:] and row.lot_size == 1 and not row.shortable
        assert row.tick_size == (Decimal("0.001") if row.currency == "JPY" else Decimal("0.00001"))


def test_parse_row_rejects_bad_values():
    good = {
        "symbol": "AAPL", "name": "Apple", "market": "NASDAQ", "asset_class": "us_equity",
        "currency": "USD", "lot_size": "1", "tick_size": "0.01", "shortable": "true",
        "provider_symbols": "alpaca=AAPL;finnhub=AAPL",
    }
    assert parse_row(good, "t").provider_symbols == {"alpaca": "AAPL", "finnhub": "AAPL"}
    for field, bad in [("market", "LSE"), ("asset_class", "bond"), ("currency", "usd"),
                       ("lot_size", "0"), ("tick_size", "-1"), ("tick_size", "x"),
                       ("shortable", "yes"), ("symbol", "aapl"), ("name", ""),
                       ("provider_symbols", "alpaca"), ("sector", "Technology"),
                       ("indices", "SP500;XX"), ("indices", "DAX;DAX"),
                       ("industry", "x" * 129)]:
        with pytest.raises(ValueError):
            parse_row({**good, field: bad}, "t")


def test_load_catalog_rejects_duplicates(tmp_path):
    header = ("symbol,name,market,asset_class,currency,lot_size,tick_size,shortable,"
              "provider_symbols,sector,industry,indices")
    line = "AAPL,Apple,NASDAQ,us_equity,USD,1,0.01,true,,Tecnologia,,SP500;NDX"
    (tmp_path / "a.csv").write_text(f"{header}\n{line}\n")
    (tmp_path / "b.csv").write_text(f"{header}\n{line}\n")
    with pytest.raises(ValueError, match="duplicate"):
        load_catalog.__wrapped__(tmp_path)
    (tmp_path / "b.csv").write_text("symbol,name\nX,Y\n")
    with pytest.raises(ValueError, match="columns"):
        load_catalog.__wrapped__(tmp_path)


def test_parse_row_metadata():
    good = {
        "symbol": "AAPL", "name": "Apple", "market": "NASDAQ", "asset_class": "us_equity",
        "currency": "USD", "lot_size": "1", "tick_size": "0.01", "shortable": "true",
        "provider_symbols": "", "sector": "Tecnologia", "industry": "Consumer Electronics",
        "indices": "SP500;NDX",
    }
    row = parse_row(good, "t")
    assert (row.sector, row.industry, row.indices) == (
        "Tecnologia", "Consumer Electronics", ("SP500", "NDX"))
    assert row.values()["indices"] == ["SP500", "NDX"]
    bare = parse_row({**good, "sector": "", "industry": "", "indices": ""}, "t")
    assert (bare.sector, bare.industry, bare.indices) == (None, None, ())


def test_catalog_sectors_and_indices():
    """Every row up to 2026-11 has a sector; stocks a GICS-like one and an industry, ETFs an asset
    type; the index lists are complete (S&P 500 has 503 lines: share classes). The 2026-12 rows
    have them where a free source gives them (most European shares have no sector yet)."""
    missing = 0
    for r in ROWS:
        if r.sector is None:
            assert r.asset_class in (AssetClass.us_equity, AssetClass.eu_equity), r.symbol
            assert not r.industry, r.symbol
            missing += 1
            continue
        assert r.sector in SECTORS, r.symbol
        if r.asset_class == AssetClass.crypto:
            assert r.sector == "Crypto"
        elif r.asset_class == AssetClass.forex:
            assert r.sector == "Cambi"
        elif r.sector == "ETF":
            assert r.industry in ETF_TYPES, r.symbol
            assert not r.indices, r.symbol
        else:
            assert r.sector in EQUITY_SECTORS, r.symbol
    us_without = sum(r.sector is None for r in ROWS if r.asset_class == AssetClass.us_equity)
    assert us_without <= 50 and missing <= 700
    count = {c: sum(c in r.indices for r in ROWS) for c in INDICES}
    assert count["SP500"] >= 500 and count["NDX"] >= 100
    assert count["FTSEMIB"] == 40 and count["DAX"] == 40 and count["CAC40"] >= 39
    assert count["MDAX"] >= 40
    by = {r.symbol: r for r in ROWS}
    assert by["AAPL"].indices == ("SP500", "NDX") and by["AAPL"].sector == "Tecnologia"
    assert by["ISP.MI"].indices == ("FTSEMIB",) and by["ISP.MI"].sector == "Finanza"
    assert by["SAP.DE"].indices == ("DAX",) and by["MC.PA"].indices == ("CAC40",)
    assert by["TQQQ"].industry == "Leva e inverso" and by["GLD"].industry == "Materie prime"
    assert by["AGG"].industry == "Obbligazionario" and by["SWDA.MI"].industry == "Azionario"
