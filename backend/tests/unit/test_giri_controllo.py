"""E19 «giri semplici», the pure parts: the controlled routines' schedule and first fire of the day,
the Paperclip allowlist (only POST run of the seven routines), the control's verdict."""

from datetime import UTC, date, datetime

import httpx
import pytest

from smtrading.giri import routines
from smtrading.giri.controllo import Facts, decide
from smtrading.giri.routines import PORTFOLIO_MANAGER, RISK_MANAGER
from smtrading.paperclip.routine_run import WRITE_REFUSED, RoutineRunTransport

RM_ID = "6a677712-b5a8-463e-a7f1-a51575b22db1"


def test_seven_routines_with_the_paperclip_schedules():
    assert len(routines.CONTROLLED) == 7 == len(routines.ROUTINE_IDS)
    assert {c.role for c in routines.CONTROLLED} == {RISK_MANAGER, PORTFOLIO_MANAGER}
    rm = [c for c in routines.CONTROLLED if c.role == RISK_MANAGER]
    assert [c.routine_id for c in rm] == [RM_ID]


def test_day_fires_and_first_of_day():
    day = date(2026, 12, 16)  # a Wednesday
    rm = routines.day_fires(RISK_MANAGER, day)
    pm = routines.day_fires(PORTFOLIO_MANAGER, day)
    assert len(rm) == 9 and len(pm) == 15
    assert rm[0][0] == datetime(2026, 12, 16, 8, 0, tzinfo=UTC)  # 09:00 Rome
    assert pm[0][0] == datetime(2026, 12, 16, 8, 5, tzinfo=UTC) and "mattino" in pm[0][1].title
    assert routines.first_of_day(rm[0][1], rm[0][0]) and not routines.first_of_day(rm[1][1], rm[1][0])
    assert routines.first_of_day(pm[0][1], pm[0][0]) and not routines.first_of_day(pm[1][1], pm[1][0])
    assert routines.day_fires(RISK_MANAGER, date(2026, 12, 19)) == []  # Saturday


class _Echo(httpx.AsyncBaseTransport):
    def __init__(self):
        self.seen = []

    async def handle_async_request(self, request):
        self.seen.append((request.method, request.url.path))
        return httpx.Response(200, json={})


@pytest.mark.parametrize("method,path,ok", [
    ("GET", f"/api/routines/{RM_ID}", True),
    ("POST", f"/api/routines/{RM_ID}/run", True),
    ("POST", "/api/routines/146237a8-55b1-4770-9ebf-5a6bb4d5e8c0/run", False),  # not controlled
    ("PATCH", "/api/routine-triggers/x", False),
    ("POST", f"/api/routines/{RM_ID}/triggers", False),
    ("POST", "/api/companies/c/issues", False),
    ("DELETE", f"/api/routines/{RM_ID}", False),
    ("POST", f"/api/routines/{RM_ID}%2Frun/run", False),
])
async def test_only_the_run_of_a_controlled_routine_passes(method, path, ok):
    inner = _Echo()
    async with httpx.AsyncClient(base_url="http://pc", transport=RoutineRunTransport(
            routines.ROUTINE_IDS, inner)) as c:
        if ok:
            assert (await c.request(method, path)).status_code == 200
            assert inner.seen == [(method, path)]
        else:
            with pytest.raises(RuntimeError, match=WRITE_REFUSED):
                await c.request(method, path)
            assert inner.seen == []


def test_quiet_facts_skip_with_the_reasons():
    for role in (RISK_MANAGER, PORTFOLIO_MANAGER):
        v = decide(role, Facts())
        assert not v.go and v.perche == "niente"
        assert all(r.code == "niente" for r in v.reasons) and len(v.reasons) >= 5


@pytest.mark.parametrize("role,facts,code", [
    (RISK_MANAGER, Facts(kill_switch=True), "kill_switch"),
    (RISK_MANAGER, Facts(halts=["REA (manuale)"]), "halt"),
    (RISK_MANAGER, Facts(daily_loss=["REA 11/15 €"]), "perdita_giornaliera"),
    (RISK_MANAGER, Facts(margin=["REA: warning"]), "margine"),
    (RISK_MANAGER, Facts(no_stop=["REA AAPL"]), "senza_stop"),
    (RISK_MANAGER, Facts(broker_diff=["REA: AAPL"]), "broker"),
    (RISK_MANAGER, Facts(alerts=["price_alert AAPL"]), "allarmi"),
    (RISK_MANAGER, Facts(feed=["order.filled REA"]), "feed"),
    (RISK_MANAGER, Facts(stale=["REA AAPL"]), "quotazione_vecchia"),
    (PORTFOLIO_MANAGER, Facts(exits=["REA AAPL (STR-1)"]), "uscita"),
    (PORTFOLIO_MANAGER, Facts(entries=["REA MSFT (STR-1)"]), "ingresso"),
    (PORTFOLIO_MANAGER, Facts(news=["AAPL: titolo"]), "notizia"),
    (PORTFOLIO_MANAGER, Facts(pending_entries=["REA MSFT"]), "ingresso_in_attesa"),
    (PORTFOLIO_MANAGER, Facts(plan_closing=["REA AAPL"]), "chiusura_piano"),
    (PORTFOLIO_MANAGER, Facts(feed=["kill_switch"]), "feed"),
])
def test_any_fact_starts_the_run(role, facts, code):
    v = decide(role, facts)
    assert v.go and v.perche == "controllo" and code in [r.code for r in v.reasons]


def test_a_failed_section_starts_the_run_in_doubt():
    v = decide(PORTFOLIO_MANAGER, Facts(errors=["segnali"]))
    assert v.go and v.perche == "dubbio" and "segnali" in v.reasons[-1].text
    assert v.controlli["sezioni_fallite"] == ["segnali"]


def test_the_role_decides_what_counts():
    # an entry signal is the PM's business, a missing stop the RM's
    assert not decide(RISK_MANAGER, Facts(entries=["REA MSFT"])).go
    assert not decide(PORTFOLIO_MANAGER, Facts(no_stop=["REA AAPL"])).go
    # a halt, the kill switch, a limit that lasts: the RM's every run; the PM is woken by their
    # feed events (kill_switch, halt.set, halt.cleared, daily_loss), not at every run while they last
    for lasting in (Facts(kill_switch=True), Facts(halts=["REA"]), Facts(status=["REA: reduce_only"]),
                    Facts(daily_loss=["REA 11/15 €"]), Facts(margin=["REA: warning"])):
        assert decide(RISK_MANAGER, lasting).go
        assert not decide(PORTFOLIO_MANAGER, lasting).go


def test_long_lists_are_cut():
    v = decide(PORTFOLIO_MANAGER, Facts(entries=[f"S{i}" for i in range(25)]))
    assert "e altri 15" in v.reasons[0].text


def test_review_first_of_day_across_daylight_saving():
    """09:00 Rome is 07:00 UTC in summer time, 08:00 UTC in winter; the 22:15 last PM fire too."""
    summer = date(2027, 3, 29)  # the Monday after the switch to summer time (28/03)
    rm = routines.day_fires(RISK_MANAGER, summer)
    pm = routines.day_fires(PORTFOLIO_MANAGER, summer)
    assert len(rm) == 9 and len(pm) == 15
    assert rm[0][0] == datetime(2027, 3, 29, 7, 0, tzinfo=UTC) and routines.first_of_day(rm[0][1], rm[0][0])
    assert pm[0][0] == datetime(2027, 3, 29, 7, 5, tzinfo=UTC) and pm[-1][0] == datetime(2027, 3, 29, 20, 15, tzinfo=UTC)
    winter = date(2026, 10, 26)  # the Monday after the switch back (25/10)
    rm = routines.day_fires(RISK_MANAGER, winter)
    assert rm[0][0] == datetime(2026, 10, 26, 8, 0, tzinfo=UTC) and len(rm) == 9
    assert routines.day_fires(RISK_MANAGER, date(2027, 3, 28)) == []  # Sunday of the switch


@pytest.mark.parametrize("method,path", [
    ("POST", f"/api/routines/{RM_ID}/run/"),
    ("POST", f"/api/routines/{RM_ID}/run/../../146237a8-55b1-4770-9ebf-5a6bb4d5e8c0/run"),
    ("PUT", f"/api/routines/{RM_ID}/run"),
    ("PATCH", f"/api/routines/{RM_ID}/run"),
    ("HEAD", f"/api/routines/{RM_ID}/run"),
    ("OPTIONS", f"/api/routines/{RM_ID}/run"),
    ("POST", f"/x/api/routines/{RM_ID}/run"),
    ("POST", f"/api/routines/{RM_ID.upper()}/run"),
    ("POST", f"/api/routines/{RM_ID}%00/run"),
])
async def test_review_no_other_write_passes(method, path):
    inner = _Echo()
    async with httpx.AsyncClient(base_url="http://pc", transport=RoutineRunTransport(
            routines.ROUTINE_IDS, inner)) as c:
        with pytest.raises(RuntimeError, match=WRITE_REFUSED):
            await c.request(method, path)
    assert inner.seen == []


async def test_review_a_prefix_is_kept():
    """Paperclip behind a path prefix: only the prefixed run passes, the bare one does not."""
    inner = _Echo()
    async with httpx.AsyncClient(base_url="http://pc/pc", transport=RoutineRunTransport(
            routines.ROUTINE_IDS, inner, prefix="/pc")) as c:
        assert (await c.post(f"/api/routines/{RM_ID}/run")).status_code == 200
    async with httpx.AsyncClient(base_url="http://pc", transport=RoutineRunTransport(
            routines.ROUTINE_IDS, inner, prefix="/pc")) as c:
        with pytest.raises(RuntimeError, match=WRITE_REFUSED):
            await c.post(f"/api/routines/{RM_ID}/run")
