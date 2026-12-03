"""The TV «Mercati di oggi» from the Markets page's snapshots: open or closed (the last
close, said clearly), the followed titles by change, the sector tiles, the notes."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from smtrading.tv.display import FOLLOWED_MAX, SECTOR_TILES_MAX, markets_body

ROME = ZoneInfo("Europe/Rome")
NOW = datetime(2026, 11, 28, 12, tzinfo=UTC)  # a Saturday


def _item(code, market, is_open, ts="2026-11-27T21:00:00+00:00"):
    return {"code": code, "label": code, "group": "g", "market": market, "value": "100",
            "change_pct": "1.00", "unit": "", "decimals": 2, "is_open": is_open, "ts": ts,
            "spark": [[1, 2]]}


def _snap(members):
    return {"universe": "SP500", "label": "S&P 500", "as_of": "x", "covered": len(members),
            "total": 500, "sectors": [{"sector": "Tecnologia", "count": len(members),
                                       "avg_change_pct": "1.00", "up": 1, "down": 0,
                                       "members": members}]}


def test_closed_markets_show_the_last_close_and_say_so():
    ov = {"as_of": "x", "stale": False,
          "items": [_item("SPX", "NYSE", False), _item("BTC", "CRYPTO", True,
                                                       "2026-11-28T11:59:00+00:00")]}
    body = markets_body(ov, _snap([]), _snap([]), now=NOW, zone=ROME)
    assert body["open"] is False  # crypto, always open, does not count
    assert body["closed_note"] == "Mercati chiusi: valori dell'ultima chiusura del 27/11"
    assert body["last_close_at"] == "2026-11-27T21:00:00+00:00"
    assert "spark" not in body["indices"][0]


def test_open_markets():
    ov = {"as_of": "x", "items": [_item("SPX", "NYSE", True), _item("DAX", "XETRA", False)]}
    body = markets_body(ov, None, None, now=NOW, zone=ROME)
    assert body["open"] is True and body["closed_note"] is None and body["last_close_at"] is None
    assert body["sectors"] is None and body["followed"] == []
    assert body["notes"] == ["Titoli seguiti non disponibili in questo momento.",
                             "Mappa dei settori non disponibile in questo momento."]


def test_followed_titles_best_first_and_capped_and_tiles_without_members():
    members = [{"symbol": f"S{i:02d}", "name": "n", "last": "1", "currency": "USD",
                "change_pct": str(i - 15)} for i in range(30)]
    body = markets_body({"items": [], "error": "non disponibile"}, _snap(members),
                        _snap(members), now=NOW, zone=ROME)
    assert [f["symbol"] for f in body["followed"]][:2] == ["S29", "S28"]
    assert len(body["followed"]) == FOLLOWED_MAX and body["followed_more"] == 30 - FOLLOWED_MAX
    assert body["sectors"]["tiles"] == [{"sector": "Tecnologia", "count": 30,
                                         "avg_change_pct": "1.00", "up": 1, "down": 0}]
    assert body["stale"] is True and body["notes"] == ["Indici non disponibili in questo momento."]
    assert body["closed_note"] == "Mercati chiusi: valori dell'ultima chiusura"


def test_tiles_capped_to_the_screen_and_followed_counted_from_the_tiles():
    tiles = [{"sector": f"S{i}", "count": 100, "avg_change_pct": "0.5", "up": 1, "down": 1,
              "members": [{"symbol": f"X{i}-{j}", "name": "n", "last": "1", "currency": "USD",
                           "change_pct": str(j)} for j in range(60)]} for i in range(16)]
    snap = {"universe": "ALL", "label": "Tutto il catalogo", "as_of": "x", "covered": 1600,
            "total": 1600, "sectors": tiles}
    body = markets_body({"items": []}, snap, snap, now=NOW, zone=ROME)
    assert len(body["sectors"]["tiles"]) == SECTOR_TILES_MAX == 12
    # the snapshot lists 60 members a sector, the tiles count 100 each
    assert body["followed_more"] == 1600 - FOLLOWED_MAX
