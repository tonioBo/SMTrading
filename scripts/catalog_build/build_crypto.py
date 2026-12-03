"""Host side: Binance + Kraken + CoinGecko answers -> crypto candidates (crypto_syms.json for the Yahoo check) and,
with the Yahoo answers, the new crypto rows."""
import csv
import json
import sys
from pathlib import Path

S = Path(sys.argv[1])
REPO = Path(sys.argv[2])
CAT = REPO / "backend/src/smtrading/instruments/catalog"
with (CAT / "crypto.csv").open(encoding="utf-8") as fh:
    existing = {r["symbol"] for r in csv.DictReader(line for line in fh if not line.startswith("#"))}

c = json.load(open(S / "verified.crypto.json"))
MIN_USD = 1_000_000  # 24h volume on Binance (USDT) + Kraken (USD)
STABLE = {"USDC", "USDT", "FDUSD", "TUSD", "USDP", "DAI", "EUR", "EURI", "AEUR", "USDE", "USD1", "PYUSD", "RLUSD",
          "XUSD", "BFUSD", "USDS", "GBP", "TRY", "BRL", "EURC", "USDG", "PAXG", "XAUT", "WBTC", "WBETH", "BETH",
          "STETH", "WSTETH", "CBBTC", "USTC", "UST", "BUSD", "USDQ", "EURQ", "EUROP", "USDR", "LSETH", "MSOL",
          "JITOSOL", "TBTC", "BNSOL", "AUSD", "USDD", "FRAX", "GHO", "CRVUSD", "SUSDE", "SUSDS"}

binance = {s["base"]: s for s in c["binance_info"] if s["status"] == "TRADING"}
b24 = c["binance_24h"]
kraken = {}
for key, p in c["kraken_pairs"].items():
    ws = p.get("wsname") or ""
    if not ws.endswith("/USD") or (p.get("status") not in (None, "online")):
        continue
    base = ws.split("/")[0]
    base = "BTC" if base == "XBT" else ("DOGE" if base == "XDG" else base)
    t = c["kraken_ticker"].get(key)
    if t:
        kraken[base] = {"altname": p["altname"], "last": float(t["last"]), "usd": float(t["vol"]) * float(t["vwap"])}
cg_by_sym: dict[str, list] = {}
for coin in c["coingecko"]:
    cg_by_sym.setdefault(coin["symbol"].upper(), []).append(coin)

rows, report = [], {}
for base in sorted(set(binance) & set(kraken)):
    if base in STABLE or not base.isalnum() or not 2 <= len(base) <= 15:
        continue
    sym = f"{base}-USD"
    t = b24.get(binance[base]["symbol"])
    if not t:
        continue
    usd = float(t["qv"]) + kraken[base]["usd"]
    last_b, last_k = float(t["last"]), kraken[base]["last"]
    if last_b <= 0 or last_k <= 0 or abs(last_b - last_k) / last_k > 0.05:
        report.setdefault("price_mismatch", []).append(sym)  # not the same coin on the two exchanges
        continue
    if usd < MIN_USD:
        report["illiquid"] = report.get("illiquid", 0) + 1
        continue
    if sym in existing:
        report["existing"] = report.get("existing", 0) + 1
        continue
    match = [g for g in cg_by_sym.get(base, []) if g["price"] and abs(g["price"] - last_k) / last_k < 0.05]
    match.sort(key=lambda g: g["rank"] or 10**9)
    default_kraken = f"{'XBT' if base == 'BTC' else base}USD"
    rows.append({"symbol": sym, "base": base, "last": last_k, "usd": usd,
                 "name": match[0]["name"] if match else base, "cg": match[0]["id"] if match else None,
                 "kraken": kraken[base]["altname"] if kraken[base]["altname"] != default_kraken else None})

json.dump(rows, open(S / "crypto_rows.json", "w"), ensure_ascii=False)
json.dump([r["symbol"] for r in rows], open(S / "crypto_syms.json", "w"))
print("candidates", len(rows), {k: (v if isinstance(v, int) else len(v)) for k, v in report.items()})
print([r["symbol"] for r in rows])
print("no coingecko:", [r["symbol"] for r in rows if not r["cg"]])
