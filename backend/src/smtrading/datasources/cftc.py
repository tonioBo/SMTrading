"""CFTC Commitments of Traders (`get_sentiment`), no key: weekly positions on a fixed list
of futures.

The CFTC Public Reporting Environment (Socrata), dataset `6dca-aqww` = the Legacy report,
futures only: one row per market and week (positions of Tuesday, published on Friday), with
`noncomm_positions_long_all`/`_short_all` (the large speculators), `comm_positions_…`
(the commercial hedgers), `open_interest_all` and the changes on the previous week. One
request for the whole list (the two newest weeks), cached `CACHE_TTL_S`.

Public US government data; the source is cited in the answer (`ATTRIBUTION`).
"""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from smtrading.datasources.base import DataSource, cache_json, register
from smtrading.storico import dati as storico_dati

URL = "https://publicreporting.cftc.gov/resource/6dca-aqww.json"
ATTRIBUTION = "Source: CFTC Commitments of Traders (Legacy report, futures only)."
CACHE_KEY = "ds:cftc:legacy"
CACHE_TTL_S = 6 * 3600
FIELDS = ("report_date_as_yyyy_mm_dd", "cftc_contract_market_code", "market_and_exchange_names",
          "open_interest_all", "change_in_open_interest_all", "noncomm_positions_long_all",
          "noncomm_positions_short_all", "change_in_noncomm_long_all",
          "change_in_noncomm_short_all", "comm_positions_long_all", "comm_positions_short_all")


@dataclass(frozen=True)
class Market:
    id: str
    code: str  # the CFTC contract market code
    name: str


MARKETS: tuple[Market, ...] = (
    Market("EUR", "099741", "Euro (futures CME)"),
    Market("JPY", "097741", "Yen giapponese (futures CME)"),
    Market("GBP", "096742", "Sterlina britannica (futures CME)"),
    Market("GOLD", "088691", "Oro (futures COMEX)"),
    Market("WTI", "067651", "Petrolio WTI (futures NYMEX)"),
    Market("SP500_EMINI", "13874A", "S&P 500 E-mini (futures CME)"),
    Market("UST10Y", "043602", "Titolo di Stato USA a 10 anni (futures CBOT)"),
)


def _n(row: dict, field: str) -> int:
    return int(Decimal(str(row[field])))


def market_item(m: Market, row: dict) -> dict:
    long_, short = _n(row, "noncomm_positions_long_all"), _n(row, "noncomm_positions_short_all")
    c_long, c_short = _n(row, "comm_positions_long_all"), _n(row, "comm_positions_short_all")
    oi = _n(row, "open_interest_all")
    net = long_ - short
    pct = (Decimal(net) * 100 / oi).quantize(Decimal("0.1"), ROUND_HALF_UP) if oi else None
    return {"id": m.id, "name": m.name,
            "exchange_name": str(row.get("market_and_exchange_names") or ""),
            "report_date": str(row["report_date_as_yyyy_mm_dd"])[:10],
            "open_interest": oi, "open_interest_change": _n(row, "change_in_open_interest_all"),
            "speculators": {"long": long_, "short": short, "net": net,
                            "net_change": (_n(row, "change_in_noncomm_long_all")
                                           - _n(row, "change_in_noncomm_short_all")),
                            "net_pct_open_interest": str(pct) if pct is not None else None},
            "commercials": {"long": c_long, "short": c_short, "net": c_long - c_short}}


def parse_rows(raw: Any) -> dict[str, dict]:
    """{contract code: newest row}; ValueError when the answer is not a list of rows."""
    if not isinstance(raw, list):
        raise ValueError("not a list")  # noqa: TRY004 - a bad answer, like a bad value
    newest: dict[str, dict] = {}
    for row in raw:
        if not isinstance(row, dict):
            continue
        code = row.get("cftc_contract_market_code")
        date = str(row.get("report_date_as_yyyy_mm_dd") or "")
        if code and date and (code not in newest
                              or date > newest[code]["report_date_as_yyyy_mm_dd"]):
            newest[code] = row
    return newest


@register
class Cftc(DataSource):
    name = "cftc"
    label = "CFTC"
    description = ("Posizioni settimanali sui futures (CFTC Commitments of Traders): cambi EUR, "
                   "JPY, GBP, oro, petrolio, S&P 500 e titolo USA a 10 anni")
    capabilities = frozenset({"posizioni sui futures"})
    default_rate_limit_per_min = 20
    attribution = ATTRIBUTION

    async def _rows(self) -> dict[str, dict]:
        codes = ",".join(f"'{m.code}'" for m in MARKETS)
        raw = await self._json(URL, params={
            "$select": ",".join(FIELDS),
            "$where": f"cftc_contract_market_code in({codes})",
            "$order": "report_date_as_yyyy_mm_dd DESC",
            "$limit": 2 * len(MARKETS)})
        try:
            rows = parse_rows(raw)
        except ValueError:
            raise self.unexpected("posizioni") from None
        if not rows:
            raise self.unexpected("nessuna posizione")
        return rows

    async def positions(self) -> dict:
        rows = await cache_json(self.redis, CACHE_KEY, CACHE_TTL_S, self._rows)
        markets = []
        for m in MARKETS:
            row = rows.get(m.code)
            if row is None:
                markets.append({"id": m.id, "name": m.name, "error": "non disponibile"})
                continue
            try:
                markets.append(market_item(m, row))
            except (KeyError, ArithmeticError, ValueError, TypeError):
                markets.append({"id": m.id, "name": m.name, "error": "non disponibile"})
        dates = [x["report_date"] for x in markets if "report_date" in x]
        storico_dati.keep_sentiment(lambda: storico_dati.cftc_rows({"markets": markets}))
        return {"report_date": max(dates) if dates else None, "markets": markets,
                "attribution": ATTRIBUTION}

    async def health_check(self) -> None:
        await self._rows()
