"""The PM's entry signals already seen (owner 18/12/2026), the pure parts: which run saw a signal, when a seen
signal is new again (a place freed, the price moved more than one expected deviation), the verdict's texts."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D

import pytest

from smtrading.giri import segnali
from smtrading.giri.controllo import Facts, decide
from smtrading.giri.routines import PORTFOLIO_MANAGER, RISK_MANAGER
from smtrading.giri.settings import clean_giri, giri_controllati_dto, solo_nuovi_of
from smtrading.giri.vista import counts

PM = "c280b745-dfb9-4453-822f-f45444b37128"
KEY = "p1:STR-410:REGN"
AT = datetime(2026, 12, 17, 9, 5, tzinfo=UTC)  # 10:05 Rome


BUYING = {"stato": "active", "limiti": {"max_position_pct": "20"}}


def _seen(price="1000", occupied=("AMZN", "SPY"), buying=BUYING):
    return segnali.Seen("10:05", D(price) if price else None, None if occupied is None else frozenset(occupied),
                        AT, buying)


def _why(seen, price, occupied, dev, buying=BUYING, deposit=None):
    return segnali.why_new(seen, price, occupied, dev, buying, deposit)


def test_same_signal_same_places_same_price_is_not_new():
    assert _why(_seen(), D(1010), {"AMZN", "SPY"}, D("0.02")) is None
    # a place more taken since then: nothing was freed
    assert _why(_seen(), D(1010), {"AMZN", "SPY", "MCK"}, D("0.02")) is None


@pytest.mark.parametrize("seen,price,occupied,dev,why", [
    (None, "1000", {"AMZN", "SPY"}, "0.02", "mai visto"),
    (_seen(), "1000", {"SPY"}, "0.02", "posto liberato"),
    (_seen(), "1000", {"SPY", "MCK"}, "0.02", "posto liberato"),  # freed and taken by another symbol
    (_seen(), "1020.01", {"AMZN", "SPY"}, "0.02", "prezzo mosso"),
    (_seen(), "979.99", {"AMZN", "SPY"}, "0.02", "prezzo mosso"),
    (_seen(), None, {"AMZN", "SPY"}, "0.02", "dati mancanti"),
    (_seen(), "1000", {"AMZN", "SPY"}, None, "dati mancanti"),
    (_seen(), "1000", {"AMZN", "SPY"}, "0", "dati mancanti"),
    (_seen(), "1000", None, "0.02", "dati mancanti"),
    (_seen(price=None), "1000", {"AMZN", "SPY"}, "0.02", "dati mancanti"),
    (_seen(occupied=None), "1000", {"AMZN", "SPY"}, "0.02", "dati mancanti"),
])
def test_new_again(seen, price, occupied, dev, why):
    assert _why(seen, D(price) if price else None, occupied, D(dev) if dev else None) == why


def test_exactly_one_deviation_is_not_more_than_one():
    assert _why(_seen(), D(1020), {"AMZN", "SPY"}, D("0.02")) is None


def _row(fire, *, keys=(KEY,), price="1000", occupied=("AMZN",), routine=PM, extra=True):
    c = {"segnali_ingresso": list(keys)}
    if extra:
        c |= {"ingressi": {k: {"prezzo": price} for k in keys}, "posti_occupati": {"p1": list(occupied)}}
    return (routine, fire, c)


def _exec(fire, status="done", closed=True):
    return {"routine_id": PM, "created_at": (fire + timedelta(seconds=10)).isoformat(), "status": status,
            "closed_at": (fire + timedelta(minutes=1)).isoformat() if closed else None}


def _read(fire, pid=None, after=30):
    return (fire + timedelta(seconds=after), pid)


def test_the_latest_confirmed_run_that_listed_the_signal_saw_it():
    h = timedelta(hours=1)
    rows = [_row(AT, price="1000"), _row(AT + h, price="1005"), _row(AT + 2 * h, keys=())]
    execs = [_exec(AT), _exec(AT + h), _exec(AT + 2 * h)]
    reads = [_read(AT), _read(AT + h), _read(AT + 2 * h)]
    got = segnali.seen_in(rows, execs, reads)
    # gone at 12:05 and back: still the signal of 11:05
    assert got == {KEY: segnali.Seen("11:05", D(1005), frozenset({"AMZN"}), AT + h, None)}
    # 11:05 without a Paperclip execution, or with a cancelled one: the PM saw it at 10:05
    assert segnali.seen_in(rows, [_exec(AT)], reads)[KEY].at == "10:05"
    assert segnali.seen_in(rows, [_exec(AT), _exec(AT + h, "cancelled")], reads)[KEY].at == "10:05"
    # executions unknown: nothing is known to have been seen
    assert segnali.seen_in(rows, None, reads) == {}


def test_old_rows_and_malformed_rows_have_no_data_to_compare():
    s = segnali.seen_in([_row(AT, extra=False)], [_exec(AT)], [_read(AT)])[KEY]
    assert s.price is None and s.occupied is None
    bad = {"segnali_ingresso": [KEY], "ingressi": {KEY: {"prezzo": "NaN"}}, "posti_occupati": {"p1": "AMZN"}}
    s = segnali.seen_in([(PM, AT, bad)], [_exec(AT)], [_read(AT)])[KEY]
    assert s.price is None and s.occupied is None
    assert segnali.seen_in([(PM, AT, None)], [_exec(AT)], [_read(AT)]) == {}


def test_expected_deviation():
    today = date(2026, 12, 17)
    closes = [(today - timedelta(days=21 - i), D(100) if i % 2 else D(101)) for i in range(21)]
    dev = segnali.expected_deviation(closes, today)
    assert dev is not None and D("0.009") < dev < D("0.011")
    assert segnali.expected_deviation(closes[1:], today) is None  # too few
    assert segnali.expected_deviation(closes, today + timedelta(days=10)) is None  # old
    flat = [(d, D(100)) for d, _ in closes]
    assert segnali.expected_deviation(flat, today) is None
    split = closes[:10] + [(d, c / 2) for d, c in closes[10:]]  # a split left as a jump: not a deviation
    assert segnali.expected_deviation(split, today) is None


def test_verdict_seen_signal_skips_and_says_so():
    f = Facts(entry_keys=[KEY], entries_seen={"10:05": ["REA REGN (STR-410)"]})
    v = decide(PORTFOLIO_MANAGER, f)
    assert not v.go and v.perche == "niente"
    assert v.reasons[0].dto() == {"codice": "ingresso_gia_visto",
                                  "testo": "segnale già visto alle 10:05: REA REGN (STR-410)"}
    assert "nessun segnale d'ingresso o d'uscita" not in [r.text for r in v.reasons]
    assert v.controlli["segnali_ingresso"] == [KEY]
    assert v.controlli["segnali_gia_visti"] == {"10:05": ["REA REGN (STR-410)"]}


@pytest.mark.parametrize("more,code", [
    ({"exits": ["REA AMZN (STR-405)"]}, "uscita"), ({"feed": ["order.filled"]}, "feed"),
    ({"news": ["AAPL: x"]}, "notizia"), ({"pending_entries": ["REA MSFT"]}, "ingresso_in_attesa"),
    ({"alerts": ["price_alert"]}, "allarmi"), ({"plan_closing": ["REA AAPL"]}, "chiusura_piano"),
    ({"entries": ["REA MCK (STR-406)"]}, "ingresso"),
])
def test_verdict_seen_signal_and_another_reason_starts(more, code):
    v = decide(PORTFOLIO_MANAGER, Facts(entries_seen={"10:05": ["REA REGN (STR-410)"]}, **more))
    assert v.go and v.perche == "controllo" and [r.code for r in v.reasons] == [code]


def test_verdict_seen_signal_and_a_failed_section_starts():
    v = decide(PORTFOLIO_MANAGER, Facts(entries_seen={"10:05": ["X"]}, errors=["notizie"]))
    assert v.go and v.perche == "dubbio"


def test_risk_manager_register_unchanged():
    assert set(decide(RISK_MANAGER, Facts()).controlli) == {
        "segnali_ingresso", "notizie", "segnali_del", "sezioni_fallite"}


def test_setting_on_by_default_and_switchable():
    assert solo_nuovi_of({"on": True}) is True
    assert solo_nuovi_of({"on": True, "solo_segnali_nuovi": False}) is False
    assert solo_nuovi_of({"on": True, "solo_segnali_nuovi": "x"}) is False  # unreadable: more runs, not fewer
    stored = clean_giri({"on": None, "solo_segnali_nuovi": False}, {"on": True, "since": "s"})
    assert stored == {"on": True, "since": "s", "solo_segnali_nuovi": False}
    assert giri_controllati_dto(stored)["solo_segnali_nuovi"] is False
    with pytest.raises(Exception, match="solo_segnali_nuovi"):
        clean_giri({"solo_segnali_nuovi": 1}, {})


def test_export_counts_carry_no_new_code():
    row = {"fire_at": AT, "agente": "Portfolio Manager", "esito": "saltato", "perche": "niente",
           "motivi": [{"codice": "ingresso_gia_visto", "testo": "x"}]}
    assert counts([row], date(2026, 12, 17)) == [{
        "schema": 1, "giorno": "2026-12-17", "agente": "Portfolio Manager", "previsti": 1, "partiti": 0,
        "saltati": 1, "non_decisi": 0, "partiti_per_motivo": {}}]


@pytest.mark.parametrize("market,at,soon", [
    ("NYSE", "2026-12-17T20:05", True),  # 21:05 Rome, close 22:00
    ("NYSE", "2026-12-17T19:05", False),
    ("NYSE", "2026-12-24T17:05", True),  # early close 19:00 Rome
    ("NYSE", "2026-12-24T20:05", False),  # closed
    ("EURONEXT_PARIS", "2026-12-24T12:05", True),  # early close 14:05 Rome
    ("EURONEXT_PARIS", "2026-12-17T16:05", True),
    ("NYSE", "2027-03-16T19:05", True),  # summer time in New York only: close 21:00 Rome, 20:05 run
    ("OSLO", "2026-12-17T15:05", True),  # close 16:20
    ("XETRA", "2026-12-24T12:05", False),  # holiday
    ("CRYPTO", "2026-12-17T20:05", False),
])
def test_last_hour(market, at, soon):
    assert segnali.last_hour(market, datetime.fromisoformat(at).replace(tzinfo=UTC)) is soon


@pytest.mark.parametrize("execs,reads", [
    ([_exec(AT)], []),  # the PM called only get_snapshot (17/12, 10:05 and 19:05)
    ([_exec(AT)], [_read(AT, after=61)]),  # after the run closed: another task's call
    ([_exec(AT)], [_read(AT, after=-5)]),
    ([_exec(AT)], [_read(AT, pid="p2")]),  # another portfolio's signals only
    ([_exec(AT, "in_progress", closed=False)], [_read(AT)]),
    ([_exec(AT, "todo", closed=False)], [_read(AT)]),
    ([_exec(AT, "in_review")], [_read(AT)]),
    ([_exec(AT, "done", closed=False)], [_read(AT)]),
])
def test_seen_needs_a_done_run_and_a_proven_read(execs, reads):
    assert segnali.seen_in([_row(AT)], execs, reads) == {}


def test_a_read_of_the_signal_portfolio_is_enough():
    assert KEY in segnali.seen_in([_row(AT)], [_exec(AT)], [_read(AT, pid="p1")])


def test_an_unproven_run_leaves_the_earlier_proven_one():
    h = timedelta(hours=1)
    got = segnali.seen_in([_row(AT), _row(AT + h)], [_exec(AT), _exec(AT + h)], [_read(AT)])
    assert got[KEY].at == "10:05"


SAME = (D(1000), {"AMZN", "SPY"}, D("0.02"))


@pytest.mark.parametrize("then,now,deposit,why", [
    (BUYING, BUYING, None, None),
    (BUYING, BUYING, AT + timedelta(minutes=9), "versamento"),
    (BUYING, BUYING, AT - timedelta(minutes=9), None),  # before the run that saw it
    ({**BUYING, "stato": "reduce_only"}, BUYING, None, "di nuovo attivo"),
    (BUYING, {**BUYING, "stato": "reduce_only"}, None, None),  # nothing to buy: its own events tell it
    (BUYING, {**BUYING, "limiti": {"max_position_pct": "25"}}, None, "limiti cambiati"),
    (None, BUYING, None, "dati mancanti"),
    (BUYING, None, None, "dati mancanti"),
])
def test_what_makes_the_purchase_possible_makes_it_new(then, now, deposit, why):
    assert _why(_seen(buying=then), *SAME, now, deposit) == why
