"""«Catalogo più grande» (02/12/2026): how the 2026-12 rows of the catalog CSVs were built. Not part of the test
suite (network, the worker container). Each step reads and writes files in one work directory DIR:

1. download, once, into DIR/wiki and DIR/src (the sources named in the CSV comments): the Wikipedia constituent
   pages (S&P 500/400/600, AEX, IBEX 35 and its Medium/Small Cap, SMI, OMX 30/25/25, OBX, BEL 20, PSI, ISEQ 20,
   FTSE MIB, FTSE Italia Mid Cap, DAX, CAC 40), Deutsche Börse's t7-xetr-allTradableInstruments.csv and the
   monthly ETF-ETP-Statistic.xlsx, Euronext's stocks download (euronext.csv), Nasdaq Nordic's main market share
   screener (nordic_STO/CPH/HEL.json), SIX's equity_issuers.csv, Nasdaq's US stock screener
   (nasdaq_screener.json);
2. `python -I parse_sources.py DIR` -> DIR/candidates.json (data only: parsed, nothing executed);
3. copy candidates.json and verify_in_worker.py into the worker container (/tmp/cat) and run
   `python /tmp/cat/verify.py us`, then `yahoo`, then `crypto` (read-only calls within the shared rate limits and
   quotas: Alpaca assets and SIP daily bars, Yahoo v7 quotes through PortalYahoo, Binance / Kraken / CoinGecko);
   copy the verified*.json files back into DIR;
4. `python -I build_rows.py DIR REPO`, `python -I build_crypto.py DIR REPO` (then `crypto_yahoo` in the worker
   with DIR/crypto_syms.json), `python -I assemble.py DIR REPO`: the new rows appended to the CSVs, sorted, with
   the comment lines. Rows already in the catalog are never changed.

This step: parse the downloaded lists into candidates.json (host side, untrusted input: run with -I)."""
import csv
import json
import re
import sys
from io import StringIO
from pathlib import Path

import openpyxl
import pandas as pd

S = Path(sys.argv[1])
W, SRC = S / "wiki", S / "src"


def tables(name):
    return pd.read_html(StringIO((W / name).read_text()))


def col(t, *names):
    for c in t.columns:
        if str(c).strip().lower() in [n.lower() for n in names]:
            return c
    raise KeyError(names)


out: dict = {"us_index": {}, "us_gics": {}, "eu": {}, "eu_index": {}, "eu_sector": {}, "etf": []}


def us_list(fname, code):
    t = tables(fname)[0]
    for _, r in t.iterrows():
        sym = str(r[col(t, "Symbol")]).strip().replace(".", "-")
        out["us_index"].setdefault(sym, []).append(code)
        out["us_gics"][sym] = [str(r[col(t, "GICS Sector")]), str(r[col(t, "GICS Sub-Industry")]),
                               str(r[col(t, "Security")])]


us_list("en_List_of_S%26P_500_companies.html", "SP500")
us_list("en_List_of_S%26P_400_companies.html", "SP400")
us_list("en_List_of_S%26P_600_companies.html", "SP600")


def tag(ysym, code, sector=None):
    lst = out["eu_index"].setdefault(ysym, [])
    if code not in lst:
        lst.append(code)
    if sector and ysym not in out["eu_sector"]:
        out["eu_sector"][ysym] = sector


def clean_ticker(raw: str) -> str:
    raw = str(raw).strip()
    raw = re.sub(r"\[.*?\]", "", raw)
    if ":" in raw:
        raw = raw.split(":", 1)[1]
    return raw.replace("\xa0", " ").strip()


def index_table(fname, idx, code, suffix, tcol, scol=None):
    t = tables(fname)[idx]
    for _, r in t.iterrows():
        tk = clean_ticker(r[col(t, *tcol)])
        if not tk or tk == "nan":
            continue
        tk = tk.replace(" ", "-")
        ysym = tk if "." in tk else f"{tk}{suffix}"
        tag(ysym.upper(), code, str(r[col(t, scol)]) if scol else None)


index_table("en_AEX_index.html", 3, "AEX", ".AS", ("Ticker",), "ICB Sector")
index_table("en_IBEX_35.html", 2, "IBEX35", ".MC", ("Ticker",), "Sector")
index_table("en_Swiss_Market_Index.html", 2, "SMI", ".SW", ("Ticker",), "Sector")
index_table("en_OMX_Stockholm_30.html", 1, "OMXS30", ".ST", ("Ticker",), "GICS sector")
index_table("en_OMX_Copenhagen_25.html", 0, "OMXC25", ".CO", ("Ticker symbol",), "ICB Sector")
index_table("en_OMX_Helsinki_25.html", 1, "OMXH25", ".HE", ("Ticker",), "GICS sector")
index_table("en_OBX_Index.html", 0, "OBX", ".OL", ("Ticker symbol",))
index_table("en_BEL_20.html", 2, "BEL20", ".BR", ("Ticker symbol",), "ICB Sector")
index_table("en_PSI-20.html", 2, "PSI", ".LS", ("Ticker",))
index_table("en_ISEQ_20.html", 0, "ISEQ20", ".IR", ("MNEM code",))
index_table("it_FTSE_Italia_Mid_Cap.html", 0, "FTSEMID", ".MI", ("Codice",))
# existing codes, for the new rows only (the catalog rows keep theirs)
index_table("en_FTSE_MIB.html", 2, "FTSEMIB", ".MI", ("Ticker",), "ICB Sector")
index_table("en_DAX.html", 4, "DAX", ".DE", ("Ticker",))
index_table("en_CAC_40.html", 4, "CAC40", ".PA", ("Ticker",), "Sector")

# ---- full exchange lists -> candidates {ysym: {...}}


def cand(ysym, name, market, currency, isin, src):
    ysym = ysym.upper()
    if ysym not in out["eu"]:
        out["eu"][ysym] = {"ysym": ysym, "name": name, "market": market, "currency": currency, "isin": isin,
                           "src": src}


# Xetra: German primary listings (common stock)
x = pd.read_csv(SRC / "xetra_all.csv", sep=";", skiprows=2, dtype=str)
x = x[x["Mnemonic"].notna()]
cs = x[(x["Instrument Type"] == "CS") & (x["ISIN"].str[:2] == "DE")]
for _, r in cs.iterrows():
    cand(f"{r['Mnemonic'].strip()}.DE", r["Instrument"].strip(), "XETRA", "EUR", r["ISIN"], "xetra")
for _, r in x[x["Instrument Type"] == "CS"].iterrows():
    g = str(r["Product Assignment Group Description"])
    if g == "SDAX":
        tag(f"{r['Mnemonic'].strip()}.DE".upper(), "SDAX")

# Euronext regulated markets (the first listed venue is the primary one)
EN = {"Euronext Paris": (".PA", "EURONEXT_PARIS"), "Euronext Amsterdam": (".AS", "EURONEXT_AMSTERDAM"),
      "Euronext Brussels": (".BR", "EURONEXT_BRUSSELS"), "Euronext Lisbon": (".LS", "EURONEXT_LISBON"),
      "Euronext Dublin": (".IR", "EURONEXT_DUBLIN"), "Euronext Milan": (".MI", "MTA"),
      "Oslo Børs": (".OL", "OSLO")}
lines = (SRC / "euronext.csv").read_text(encoding="utf-8-sig").splitlines()
rd = csv.reader(lines[4:], delimiter=";")
for r in rd:
    if len(r) < 5:
        continue
    name, isin, sym, market, ccy = r[0], r[1], r[2], r[3], r[4]
    primary = market.split(",")[0].strip()
    if primary not in EN:
        continue
    want = "NOK" if primary == "Oslo Børs" else "EUR"
    if ccy != want:
        continue
    suf, mk = EN[primary]
    cand(f"{sym.strip()}{suf}", name.strip(), mk, ccy, isin, "euronext")

# Nasdaq Nordic main markets
NORD = {"STO": (".ST", "STOCKHOLM", "SEK"), "CPH": (".CO", "COPENHAGEN", "DKK"), "HEL": (".HE", "HELSINKI", "EUR")}
for m, (suf, mk, ccy) in NORD.items():
    for r in json.loads((SRC / f"nordic_{m}.json").read_text())["data"]["instrumentListing"]["rows"]:
        if r.get("assetClass") != "SHARES" or r.get("currency") != ccy:
            continue
        tk = r["symbol"].strip().replace(" ", "-")
        cand(f"{tk}{suf}", r["fullName"].strip(), mk, ccy, r.get("isin"), "nasdaq_nordic")
        if r.get("sector"):
            out["eu_sector"].setdefault(f"{tk}{suf}".upper(), r["sector"])

# SIX primary listings in CHF
for r in csv.DictReader((SRC / "six.csv").read_text(encoding="latin-1").splitlines(), delimiter=";"):
    if r.get("Primary listing") != "TRUE" or r.get("Traded Currency") != "CHF":
        continue
    cand(f"{r['Symbol'].strip()}.SW", r["Company"].strip(), "SIX", "CHF", r["ISIN"], "six")

# Madrid: IBEX 35, Medium Cap, Small Cap (Wikipedia)
for fname, idx in (("2/es_IBEX_Medium_Cap.html", 1), ("2/es_IBEX_Small_Cap.html", 1)):
    t = tables(fname)[idx]
    for _, r in t.iterrows():
        tk = clean_ticker(r[col(t, "Ticker")])
        cand(f"{tk}.MC", str(r[col(t, "Empresa")]), "MADRID", "EUR", str(r[col(t, "ISIN")]), "wikipedia_es")
t = tables("en_IBEX_35.html")[2]
for _, r in t.iterrows():
    tk = clean_ticker(r[col(t, "Ticker")])
    cand(tk if "." in tk else f"{tk}.MC", str(r[col(t, "Company")]), "MADRID", "EUR", None, "wikipedia_en")

# Vienna prime market: Wiener Börse tickers (the exchange's page lists names and ISINs only)
VIENNA = ["AGR", "AMAG", "ANDR", "ATS", "ACAG", "BG", "CAI", "DOC", "EBS", "EVN", "FACC", "FQT", "KTCG", "LNZ",
          "MMK", "OMV", "PAL", "POS", "POST", "PYT", "RBI", "ROS", "SBO", "SEM", "STR", "TKA", "UQA", "VER", "VIG",
          "VOE", "WIE", "ZAG"]
for tk in VIENNA:
    cand(f"{tk}.VI", tk, "VIENNA", "EUR", None, "wiener_boerse")

# Xetra ETF / ETC statistic: October 2026 order book turnover
wb = openpyxl.load_workbook(SRC / "etf_stat_202610.xlsx", read_only=True)
for sheet, kind in (("Exchange Traded Funds", "ETF"), ("Exchange Traded Commodities", "ETC")):
    ws = wb[sheet]
    for row in ws.iter_rows(values_only=True):
        if not isinstance(row[1], int):
            continue
        name, isin, tk = row[2], row[3], row[4]
        if kind == "ETF":
            ccy, turnover, aum = row[9], row[10], row[12]
        else:
            ccy, turnover, aum = row[6], row[7], row[9]
        if not tk or ccy != "EUR" or not isinstance(turnover, (int, float)):
            continue
        out["etf"].append({"ysym": f"{str(tk).strip()}.DE".upper(), "name": str(name).strip(), "isin": isin,
                           "kind": kind, "turnover_meur": float(turnover), "aum_meur": aum})

json.dump(out, open(S / "candidates.json", "w"), ensure_ascii=False, indent=0)
from collections import Counter
print("us_index", len(out["us_index"]), "eu", len(out["eu"]), Counter(v["market"] for v in out["eu"].values()))
print("eu_index", Counter(c for v in out["eu_index"].values() for c in v))
print("etf", len(out["etf"]), sum(1 for e in out["etf"] if e["turnover_meur"] >= 20))
missing = [s for s in out["eu_index"] if s not in out["eu"]]
print("index members not in exchange lists:", len(missing), missing[:80])
