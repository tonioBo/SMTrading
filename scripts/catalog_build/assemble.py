"""Append the new rows to the catalog CSVs (sorted by symbol), with the sources and thresholds as comments."""
import json
import sys
from pathlib import Path

S = Path(sys.argv[1])
REPO = Path(sys.argv[2])
sys.path.insert(0, str(REPO / "backend" / "src"))
from smtrading.instruments.catalog import CATALOG_DIR, read_file, write_file  # noqa: E402

rows = json.load(open(S / "new_rows.json"))
cy = json.load(open(S / "verified.crypto_yahoo.json"))
crypto_new = []
dropped = []
for r in json.load(open(S / "crypto_rows.json")):
    if not r["cg"]:  # not among CoinGecko's first 750 coins: no name, no coin id
        dropped.append(r["symbol"])
        continue
    q = cy.get(r["symbol"])
    if q and q.get("regularMarketPrice"):
        p = q["regularMarketPrice"]
        yname = (q.get("longName") or q.get("shortName") or "").lower()
        same_name = (yname.split() or [""])[0][:4] == r["name"].lower().split()[0][:4] and r["symbol"] != "MEME-USD"
        if abs(p - r["last"]) / r["last"] > 0.05 or not same_name:
            dropped.append(r["symbol"])  # Yahoo's XXX-USD is another coin: left out
            continue
    ps = []
    if r["kraken"]:
        ps.append(f"kraken={r['kraken']}")
    if r["cg"]:
        ps.append(f"coingecko={r['cg']}:usd")
    crypto_new.append({"file": "crypto", "symbol": r["symbol"], "name": r["name"], "market": "CRYPTO",
                       "asset_class": "crypto", "currency": "USD", "lot_size": "0.00000001",
                       "tick_size": "0.00000001", "shortable": "false", "provider_symbols": ";".join(ps),
                       "sector": "Crypto", "industry": "", "indices": ""})
print("crypto added", len(crypto_new), "dropped", dropped)
rows += crypto_new

COMMENTS = {
    "us": [
        "# Rows up to 2026-11: S&P 500, Nasdaq-100 and the main US ETFs (scripts/verify_catalog.py, enrich_catalog.py).",
        "# 2026-12-02 enlargement («Catalogo più grande», owner decision of 02/12): every US stock and ETF Alpaca lists",
        "# as active and tradable on NYSE, NASDAQ, NYSE Arca, NYSE American or Cboe BZX (GET /v2/assets, no OTC), with a",
        "# last close of at least 5 USD and a median daily traded value of at least 10 million USD over the last 20",
        "# sessions (Alpaca daily bars, consolidated SIP volume), confirmed on Yahoo (v7 quote: equity or ETF in USD);",
        "# warrants, rights, units, preferred shares and notes left out. Market: NASDAQ, else NYSE (Arca, American and",
        "# Cboe follow the NYSE calendar). Sector and industry: GICS from the Wikipedia S&P 500/400/600 lists (fetched",
        "# 2026-12-02), else the Nasdaq stock screener; ETFs: «ETF» and the asset type from the name. Indices: SP500,",
        "# SP400, SP600 from the same lists (new rows only).",
    ],
    "eu": [
        "# Rows up to 2026-11: FTSE MIB, DAX 40, MDAX majors, CAC 40 and UCITS ETFs (scripts/verify_catalog.py).",
        "# 2026-12-02 enlargement («Catalogo più grande», owner decision of 02/12): the shares of the main regulated",
        "# markets from the exchanges' own lists, fetched 2026-12-02 - Deutsche Börse «All tradable instruments» of",
        "# Xetra (German ISINs), Euronext «stocks» download (Paris, Amsterdam, Brussels, Lisbon, Dublin, Milan, Oslo",
        "# Børs; growth and access segments left out), Nasdaq Nordic main markets (Stockholm, Copenhagen, Helsinki),",
        "# SIX equity issuers (primary listings in CHF), Wiener Börse prime market, Madrid: IBEX 35, IBEX Medium Cap",
        "# and Small Cap (Wikipedia) - each confirmed on Yahoo (v7 quote: equity, trading currency of the market) with",
        "# a 3-month average daily traded value of at least 1 million EUR (Yahoo volume x price, converted at Yahoo's",
        "# rates). ETFs and ETCs: Deutsche Börse ETF & ETP statistic of October 2026, Xetra order book turnover of at",
        "# least 20 million EUR in the month, in EUR, confirmed on Yahoo. London (.L, prices in pence) stays out.",
        "# Index codes (new rows only) from the Wikipedia constituent tables of 2026-12-02 and Xetra's SDAX group.",
    ],
    "crypto": [
        "# Rows up to 2026-11: the main coins by market value, no stablecoins (scripts/verify_catalog.py).",
        "# 2026-12-02 enlargement («Catalogo più grande», owner decision of 02/12): the coins traded both on Binance",
        "# (USDT pair, TRADING) and on Kraken (USD pair, online) - the first providers of bars and quotes here - with",
        "# a 24-hour volume of at least 1 million USD on the two together and the same price on both (within 5%);",
        "# stablecoins, wrapped and staked tokens and gold tokens left out. Names and coin ids from CoinGecko",
        "# (coins/markets: a coin outside its first 750 left out); a coin whose Yahoo XXX-USD is another coin (price or\n# name not matching) left out.",
    ],
}

for area in ("us", "eu", "crypto"):
    path = CATALOG_DIR / f"{area}.csv"
    comments, old, _ = read_file(path)
    have = {r["symbol"] for r in old}
    new = [r for r in rows if r["file"] == area and r["symbol"] not in have]
    merged = sorted(old + new, key=lambda r: r["symbol"])
    write_file(path, COMMENTS[area], merged)
    print(area, len(old), "+", len(new), "=", len(merged))
