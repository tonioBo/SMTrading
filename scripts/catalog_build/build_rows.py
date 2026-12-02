"""Host side: verified provider answers -> new catalog rows (JSON), with the counts. Data files are read as data."""
import csv
import json
import re
import sys
from collections import Counter
from pathlib import Path

S = Path(sys.argv[1])
REPO = Path(sys.argv[2])
sys.path.insert(0, str(REPO / "backend" / "src"))
sys.path.insert(0, str(REPO / "scripts"))
from enrich_catalog import etf_type as _etf_type  # noqa: E402

_NOT_LEVERAGE = re.compile(r"\b(ultra[- ]short|short[- ](term|duration|maturity|dated))\b", re.IGNORECASE)


def etf_type(name: str, category) -> str:
    """enrich_catalog.etf_type, without reading «Short-Term» / «Ultra-Short» (bond durations) as leverage."""
    return _etf_type(_NOT_LEVERAGE.sub("", name), category)

from smtrading.instruments.taxonomy import italian_sector as _italian  # noqa: E402


def italian_sector(name):
    """taxonomy.italian_sector plus Nasdaq's own sector names."""
    extra = {"finance": "Finanza", "basic materials": "Materiali", "telecommunications": "Servizi di comunicazione"}
    return _italian(name) or extra.get(str(name or "").strip().lower())

CAT = REPO / "backend/src/smtrading/instruments/catalog"
existing = set()
for f in CAT.glob("*.csv"):
    with f.open(encoding="utf-8") as fh:
        rows = [line for line in fh if not line.startswith("#")]
    existing |= {r["symbol"] for r in csv.DictReader(rows)}

cand = json.load(open(S / "candidates.json"))
NASDAQ = {}
for r in json.load(open(S / "src" / "nasdaq_screener.json"))["data"]["rows"]:
    NASDAQ[r["symbol"].strip().replace("/", "-").replace(".", "-").upper()] = (r.get("sector"), r.get("industry"))
us = json.load(open(S / "verified.us.json"))
y = json.load(open(S / "verified.yahoo.json"))
Y = y["yahoo"]
fx = y["fx"]  # EURUSD=X etc: units of the quote currency per EUR
EUR_PER = {"EUR": 1.0, "USD": 1 / fx["EURUSD=X"], "CHF": 1 / fx["EURCHF=X"], "SEK": 1 / fx["EURSEK=X"],
           "DKK": 1 / fx["EURDKK=X"], "NOK": 1 / fx["EURNOK=X"]}

US_MIN_PRICE, US_MIN_MDV = 5.0, 10_000_000  # USD, median of the last 20 sessions (consolidated volume)
EU_MIN_ADV_EUR = 1_000_000  # Yahoo 3-month average daily volume x price, in EUR
ETF_MIN_TURNOVER_MEUR = 20.0  # Xetra order book turnover in October 2026 (about EUR 1M a day)
NEW_INDEX_CODES = {"SP500", "SP400", "SP600", "DAX", "MDAX", "SDAX", "CAC40", "FTSEMIB", "FTSEMID", "AEX",
                   "IBEX35", "SMI", "OMXS30", "OMXC25", "OMXH25", "OBX", "BEL20", "PSI", "ISEQ20"}

_BAD_NAME = re.compile(r"\b(warrants?|rights?|units?|preferred|depositary shares? represent|notes due|"
                       r"subordinated|debentures?|% |perpetual)\b", re.IGNORECASE)
_CLASS = re.compile(r"^[A-Z]{1,5}\.[A-Z]$")
out: list[dict] = []
report: Counter = Counter()


def name_of(q: dict, fallback: str) -> str:
    n = (q.get("longName") or q.get("shortName") or fallback or "").strip()
    return n[:256]


# ------------------------------------------------------------------- US
stats = us["us_stats"]
for a in us["alpaca"]:
    sym = a["symbol"]
    st = stats.get(sym)
    if not st or st["n"] < 10 or st["last"] < US_MIN_PRICE or st["mdv"] < US_MIN_MDV:
        report["us_illiquid"] += 1
        continue
    if "." in sym and not _CLASS.match(sym):
        report["us_other_class"] += 1
        continue
    if "/" in sym or _BAD_NAME.search(a.get("name") or ""):
        report["us_not_share"] += 1
        continue
    canon = sym.replace(".", "-")
    if canon in existing:
        report["us_existing"] += 1
        continue
    q = Y.get(canon)
    if not q or q.get("quoteType") not in ("EQUITY", "ETF") or not q.get("regularMarketPrice"):
        report["us_yahoo_unverified"] += 1
        continue
    if q.get("currency") != "USD":
        report["us_yahoo_currency"] += 1
        continue
    name = name_of(q, a.get("name"))
    overrides = f"alpaca={sym};finnhub={sym};twelvedata={sym}" if "." in sym else ""
    sector = industry = None
    gics = cand["us_gics"].get(canon)
    if q["quoteType"] == "ETF":
        sector, industry = "ETF", etf_type(name, None)
    elif gics:
        sector, industry = italian_sector(gics[0]), gics[1]
    elif canon in NASDAQ and italian_sector(NASDAQ[canon][0]):
        sector, industry = italian_sector(NASDAQ[canon][0]), (NASDAQ[canon][1] or "")[:128]
    idx = [c for c in cand["us_index"].get(canon, []) if c in NEW_INDEX_CODES]
    out.append({"file": "us", "symbol": canon, "name": name, "market": "NASDAQ" if a["exchange"] == "NASDAQ" else "NYSE",
                "asset_class": "us_equity", "currency": "USD", "lot_size": "0.000001", "tick_size": "0.0001",
                "shortable": "true" if a.get("shortable") else "false", "provider_symbols": overrides,
                "sector": sector or "", "industry": industry or "", "indices": ";".join(idx),
                "_liq": round(st["mdv"])})
    report["us_added"] += 1

# ------------------------------------------------------------------- EU shares
for ysym, c in cand["eu"].items():
    if ysym in existing:
        report["eu_existing"] += 1
        continue
    q = Y.get(ysym)
    if not q or not q.get("regularMarketPrice"):
        report["eu_yahoo_missing"] += 1
        continue
    if q.get("quoteType") != "EQUITY":
        report["eu_not_equity"] += 1
        continue
    if q.get("currency") != c["currency"]:
        report["eu_currency_" + str(q.get("currency"))] += 1
        continue
    adv = (q.get("averageDailyVolume3Month") or 0) * q["regularMarketPrice"] * EUR_PER[c["currency"]]
    if adv < EU_MIN_ADV_EUR:
        report["eu_illiquid"] += 1
        continue
    name = name_of(q, c["name"])
    sec = cand["eu_sector"].get(ysym)
    sector = italian_sector(sec) if sec else None
    idx = [x for x in cand["eu_index"].get(ysym, []) if x in NEW_INDEX_CODES]
    out.append({"file": "eu", "symbol": ysym, "name": name, "market": c["market"], "asset_class": "eu_equity",
                "currency": c["currency"], "lot_size": "1", "tick_size": "0.0001", "shortable": "true",
                "provider_symbols": "", "sector": sector or "", "industry": "", "indices": ";".join(idx),
                "_liq": round(adv)})
    report["eu_added_" + c["market"]] += 1

# ------------------------------------------------------------------- EU ETFs (Xetra)
seen = set()
for e in sorted(cand["etf"], key=lambda e: -e["turnover_meur"]):
    ysym = e["ysym"]
    if ysym in seen:
        continue
    seen.add(ysym)
    if e["turnover_meur"] < ETF_MIN_TURNOVER_MEUR:
        report["etf_illiquid"] += 1
        continue
    if ysym in existing:
        report["etf_existing"] += 1
        continue
    q = Y.get(ysym)
    if not q or not q.get("regularMarketPrice") or q.get("currency") != "EUR":
        report["etf_yahoo_unverified"] += 1
        continue
    name = name_of(q, e["name"])
    industry = "Materie prime" if e["kind"] == "ETC" else etf_type(name, None)
    out.append({"file": "eu", "symbol": ysym, "name": name, "market": "XETRA", "asset_class": "eu_equity",
                "currency": "EUR", "lot_size": "1", "tick_size": "0.0001", "shortable": "true",
                "provider_symbols": "", "sector": "ETF", "industry": industry, "indices": "",
                "_liq": round(e["turnover_meur"] * 1e6)})
    report["etf_added"] += 1

json.dump(out, open(S / "new_rows.json", "w"), ensure_ascii=False)
for k, v in sorted(report.items()):
    print(f"{k:32} {v}")
print("total new", len(out), Counter(r["file"] for r in out))
