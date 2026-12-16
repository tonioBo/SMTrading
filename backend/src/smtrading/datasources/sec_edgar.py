"""SEC EDGAR, the official US filings API (`get_company_filings`), no key.

- ticker → CIK: `company_tickers.json` (cached 24 h);
- recent filings: `submissions/CIK##########.json`, `filings.recent` (column lists:
  form, filingDate, reportDate, accessionNumber, primaryDocument, items…), cached 30 min;
- key financial facts: `api/xbrl/companyfacts/CIK##########.json` (us-gaap concepts,
  facts with start/end/val/form/filed/fp), reduced to a few numbers and cached 12 h; a
  company without structured data answers 404 (no facts, not a failure).

Documents (uso 6, `smtrading.documenti`): `filing_files` lists a filing's folder (`index.json` of the EDGAR
archive) and `document_text` reads one document of the archive (at most MAX_DOC_BYTES, never a URL outside
ARCHIVES), not cached: each is read once, by the job that writes its card.

Terms (sec.gov «Accessing EDGAR data»): a User-Agent naming the client (the project's
generic name, `SMT_SEC_USER_AGENT`, never a person's data) and at most 10 requests a second:
`MIN_INTERVAL_S` between requests in each process, plus the connector's per-minute limit.
"""

import asyncio
import time
from datetime import date
from decimal import Decimal
from typing import Any, ClassVar

from smtrading.datasources.base import DataSource, cache_json, first_error, register
from smtrading.storico import dati as storico_dati

USER_AGENT = "SMTrading research bot (contact via project)"
TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
HEALTH_URL = ("https://data.sec.gov/api/xbrl/companyconcept/CIK0000320193/dei/"
              "EntityCommonStockSharesOutstanding.json")
ARCHIVES = "https://www.sec.gov/Archives/edgar/data"
MIN_INTERVAL_S = 0.12  # under 10 requests a second
TICKERS_KEY = "ds:sec_edgar:tickers"
TICKERS_TTL_S = 86400
FILINGS_TTL_S = 1800
FACTS_TTL_S = 12 * 3600
MAX_FILINGS_KEPT = 200
MAX_DOC_BYTES = 3_000_000  # a 10-K is 1-2 MB of HTML (inline XBRL included)

DEFAULT_FORMS = ("8-K", "10-Q", "10-K", "4", "20-F", "6-K")

FORM_TITLES = {
    "10-K": "Annual report", "10-Q": "Quarterly report", "8-K": "Current report",
    "4": "Insider transaction (Form 4)", "3": "Initial insider holdings (Form 3)",
    "5": "Annual insider transactions (Form 5)", "20-F": "Annual report (foreign issuer)",
    "40-F": "Annual report (Canadian issuer)", "6-K": "Current report (foreign issuer)",
    "DEF 14A": "Proxy statement", "S-1": "Registration statement",
    "144": "Notice of proposed sale (Rule 144)", "SC 13D": "Beneficial ownership over 5% (active)",
    "SC 13G": "Beneficial ownership over 5% (passive)",
}
ITEMS_8K = {
    "1.01": "Entry into a Material Definitive Agreement",
    "1.02": "Termination of a Material Definitive Agreement",
    "1.03": "Bankruptcy or Receivership",
    "1.05": "Material Cybersecurity Incidents",
    "2.01": "Completion of Acquisition or Disposition of Assets",
    "2.02": "Results of Operations and Financial Condition",
    "2.03": "Creation of a Direct Financial Obligation",
    "2.04": "Triggering Events That Accelerate a Financial Obligation",
    "2.05": "Costs Associated with Exit or Disposal Activities",
    "2.06": "Material Impairments",
    "3.01": "Notice of Delisting or Failure to Satisfy a Listing Rule",
    "3.02": "Unregistered Sales of Equity Securities",
    "3.03": "Material Modification to Rights of Security Holders",
    "4.01": "Changes in Registrant's Certifying Accountant",
    "4.02": "Non-Reliance on Previously Issued Financial Statements",
    "5.01": "Changes in Control of Registrant",
    "5.02": "Departure or Election of Directors or Officers",
    "5.03": "Amendments to Articles of Incorporation or Bylaws",
    "5.07": "Submission of Matters to a Vote of Security Holders",
    "7.01": "Regulation FD Disclosure",
    "8.01": "Other Events",
    "9.01": "Financial Statements and Exhibits",
}

# key facts: name -> us-gaap concepts, first preferred (the one with the latest period wins)
FLOW_FACTS = {
    "revenue": ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues",
                "SalesRevenueNet", "RevenueFromContractWithCustomerIncludingAssessedTax"),
    "net_income": ("NetIncomeLoss", "ProfitLoss"),
    "eps_diluted": ("EarningsPerShareDiluted",),
    "operating_cash_flow": ("NetCashProvidedByUsedInOperatingActivities",),
}
STOCK_FACTS = {
    "total_assets": ("Assets",),
    "total_liabilities": ("Liabilities",),
    "equity": ("StockholdersEquity",
               "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"),
    "cash": ("CashAndCashEquivalentsAtCarryingValue",),
    "long_term_debt": ("LongTermDebtNoncurrent", "LongTermDebt"),
}
REPORT_FORMS = {"10-K", "10-Q", "20-F", "40-F"}
QUARTER_DAYS = (80, 100)
YEAR_DAYS = (350, 380)
_UNIT_PREFERENCE = ("USD", "USD/shares", "shares")


def sec_symbol(symbol: str) -> str | None:
    """The EDGAR ticker of a US listing (BRK.B -> BRK-B); None for anything else (a
    market suffix, a crypto or forex pair)."""
    s = (symbol or "").strip().upper()
    if not s or any(c in s for c in "=:/^ ") or s.endswith("-USD"):
        return None
    head, dot, tail = s.partition(".")
    if dot:
        if len(tail) != 1:  # ENI.MI, SAP.DE: a market suffix, not a share class
            return None
        s = f"{head}-{tail}"
    return s if s.replace("-", "").isalnum() else None


def parse_tickers(raw: Any) -> dict[str, list]:
    """{TICKER: [cik, name]} from company_tickers.json."""
    out: dict[str, list] = {}
    rows = raw.values() if isinstance(raw, dict) else []
    for row in rows:
        try:
            out[str(row["ticker"]).upper()] = [int(row["cik_str"]), str(row["title"])]
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _title(form: str, items: list[str], description: str) -> str:
    base = FORM_TITLES.get(form) or FORM_TITLES.get(form.removesuffix("/A"))
    if base and form.endswith("/A"):
        base += " (amendment)"
    base = base or description or form
    named = [ITEMS_8K[i] for i in items if i in ITEMS_8K and i != "9.01"]
    return f"{base}: {'; '.join(named)}" if named else base


def parse_filings(raw: Any) -> list[dict]:
    """The recent filings, newest first: {form, filed, report_date, title, items, link}."""
    cik = int(raw["cik"])
    recent = raw["filings"]["recent"]
    n = len(recent["form"])
    col = lambda k: recent.get(k) or [""] * n
    forms, filed, report = col("form"), col("filingDate"), col("reportDate")
    accepted = col("acceptanceDateTime")
    accs, docs, items, descs = (col("accessionNumber"), col("primaryDocument"), col("items"),
                                col("primaryDocDescription"))
    out = []
    for i in range(min(n, MAX_FILINGS_KEPT)):
        acc = accs[i]
        folder = f"{ARCHIVES}/{cik}/{acc.replace('-', '')}"
        its = [x.strip() for x in (items[i] or "").split(",") if x.strip()]
        out.append({"form": forms[i], "filed": filed[i], "report_date": report[i] or None,
                    "title": _title(forms[i], its, (descs[i] or "").strip()), "items": its,
                    "link": f"{folder}/{docs[i]}" if docs[i] else f"{folder}/{acc}-index.htm",
                    "accepted": accepted[i] or None})
    return out


def pick_filings(rows: list[dict], forms: tuple[str, ...], limit: int) -> list[dict]:
    """The newest `limit` filings of `forms` (amendments included)."""
    wanted = {f.upper() for f in forms}
    return [r for r in rows if r["form"].upper().removesuffix("/A") in wanted][:limit]


def _days(f: dict) -> int | None:
    try:
        return (date.fromisoformat(f["end"]) - date.fromisoformat(f["start"])).days
    except (KeyError, TypeError, ValueError):
        return None


def _num(v: Any) -> str:
    d = Decimal(str(v))
    return str(d.quantize(Decimal(1))) if d == d.to_integral_value() else str(d.normalize())


def _units(concept: dict) -> tuple[str, list] | None:
    units = concept.get("units") or {}
    for u in (*_UNIT_PREFERENCE, *sorted(units)):
        if units.get(u):
            return u, units[u]
    return None


def _fact(f: dict, unit: str) -> dict:
    out = {"value": _num(f["val"]), "unit": unit, "end": f["end"], "form": f.get("form"),
           "filed": f.get("filed"), "fiscal_year": f.get("fy"), "fiscal_period": f.get("fp")}
    if f.get("start"):
        out = {"start": f["start"], **out}
    return out


def _latest(concepts: dict, names: tuple[str, ...], keep) -> dict | None:
    best, best_key = None, None
    for name in names:
        got = _units(concepts.get(name) or {})
        if got is None:
            continue
        unit, facts = got
        ok = [f for f in facts if isinstance(f, dict) and "val" in f and "end" in f
              and str(f.get("form", "")).removesuffix("/A") in REPORT_FORMS and keep(f)]
        if not ok:
            continue
        f = max(ok, key=lambda f: (f["end"], f.get("filed", "")))
        if best_key is None or f["end"] > best_key:
            best, best_key = _fact(f, unit), f["end"]
    return best


def _between(lo_hi: tuple[int, int]):
    lo, hi = lo_hi
    return lambda f: (d := _days(f)) is not None and lo <= d <= hi


def parse_facts(raw: Any) -> dict | None:
    """The key numbers of companyfacts (us-gaap): flows {quarter, year} (the latest 3-month
    and 12-month periods), balances and shares outstanding (the latest). None without
    us-gaap data (e.g. IFRS filers)."""
    facts = (raw or {}).get("facts") or {}
    gaap = facts.get("us-gaap")
    if not gaap:
        return None
    out: dict[str, Any] = {}
    for key, names in FLOW_FACTS.items():
        out[key] = {"quarter": _latest(gaap, names, _between(QUARTER_DAYS)),
                    "year": _latest(gaap, names, _between(YEAR_DAYS))}
    for key, names in STOCK_FACTS.items():
        out[key] = _latest(gaap, names, lambda f: "start" not in f)
    out["shares_outstanding"] = _latest(facts.get("dei") or {},
                                        ("EntityCommonStockSharesOutstanding",),
                                        lambda f: "start" not in f)
    return out


@register
class SecEdgar(DataSource):
    name = "sec_edgar"
    label = "SEC EDGAR"
    description = ("Documenti ufficiali delle società USA (8-K, 10-Q, 10-K, Form 4) e numeri "
                   "di bilancio principali")
    capabilities = frozenset({"documenti societari", "numeri di bilancio"})
    default_rate_limit_per_min = 300  # 5 a second on average; MIN_INTERVAL_S caps bursts

    _next_slot: ClassVar[float] = 0.0

    @classmethod
    def reset_process_state(cls) -> None:
        cls._next_slot = 0.0

    @classmethod
    def settings_config(cls, settings) -> dict:
        return {"user_agent": settings.sec_user_agent}

    def headers(self) -> dict[str, str]:
        return {"User-Agent": self.config.get("user_agent") or USER_AGENT,
                "Accept-Encoding": "gzip, deflate"}

    async def _pace(self) -> None:
        cls = type(self)
        now = time.monotonic()
        slot = max(now, cls._next_slot)
        cls._next_slot = slot + MIN_INTERVAL_S  # reserved before awaiting: no lock needed
        if slot > now:
            await asyncio.sleep(slot - now)

    async def _tickers(self) -> dict[str, list]:
        async def load():
            return parse_tickers(await self._json(TICKERS_URL))
        return await cache_json(self.redis, TICKERS_KEY, TICKERS_TTL_S, load)

    async def tickers(self) -> dict[str, list]:
        """{TICKER: [cik, name]}: SEC's list of companies (cached 24 h)."""
        return await self._tickers()

    async def lookup(self, symbol: str) -> tuple[str, int, str]:
        """(EDGAR ticker, CIK, name); LookupError when EDGAR does not know the symbol."""
        ticker = sec_symbol(symbol)
        if ticker is None:
            raise LookupError(symbol)
        hit = (await self._tickers()).get(ticker)
        if not hit:
            raise LookupError(symbol)
        return ticker, int(hit[0]), str(hit[1])

    async def filings(self, cik: int) -> list[dict]:
        async def load():
            raw = await self._json(SUBMISSIONS_URL.format(cik=cik))
            try:
                return parse_filings(raw)
            except (KeyError, TypeError, ValueError):
                raise self.unexpected("elenco dei documenti") from None
        return await cache_json(self.redis, f"ds:sec_edgar:filings:{cik}", FILINGS_TTL_S, load)

    async def facts(self, cik: int) -> dict | None:
        async def load():
            raw = await self._json(FACTS_URL.format(cik=cik), allow=(404,))
            try:
                return {"facts": parse_facts(raw) if raw is not None else None}
            except (KeyError, TypeError, ValueError, ArithmeticError):
                raise self.unexpected("numeri di bilancio") from None
        return (await cache_json(self.redis, f"ds:sec_edgar:facts:{cik}", FACTS_TTL_S,
                                 load))["facts"]

    async def filing_files(self, link: str) -> list[str]:
        """The file names of the filing whose primary document is `link` (its folder's `index.json`)."""
        if not link.startswith(ARCHIVES + "/"):
            raise ValueError("not an EDGAR archive link")
        raw = await self._json(link.rsplit("/", 1)[0] + "/index.json")
        try:
            return [str(i["name"]) for i in raw["directory"]["item"] if isinstance(i, dict) and i.get("name")]
        except (KeyError, TypeError):
            raise self.unexpected("cartella del documento") from None

    async def document_text(self, url: str) -> str:
        """One document of the EDGAR archive as text (HTML untouched), at most MAX_DOC_BYTES."""
        if not url.startswith(ARCHIVES + "/"):
            raise ValueError("not an EDGAR archive link")
        r = await self._get(url)
        return r.content[:MAX_DOC_BYTES].decode(r.encoding or "utf-8", errors="replace")

    async def company(self, symbol: str, forms: tuple[str, ...], limit: int) -> dict:
        ticker, cik, name = await self.lookup(symbol)
        # filings and facts together (`_pace` still spaces the two requests)
        results = await asyncio.gather(self.filings(cik), self.facts(cik),
                                       return_exceptions=True)
        first_error(results)
        rows, facts = results
        storico_dati.keep_events(lambda: storico_dati.filing_rows(ticker, rows))  # never raises
        return {"symbol": ticker, "cik": cik, "name": name,
                "filings": pick_filings(rows, forms, limit), "facts": facts}

    async def health_check(self) -> None:
        await self._json(HEALTH_URL)
