"""The FORBIDDEN answer for a portfolio_id that is none of the agent's portfolios (RM
14-17/12: the long id retyped with its middle changed, the same wrong id tried again).
The answer lists the agent's own portfolios (full id and name) and nothing else."""

import uuid

from smtrading.agents.service import portfolio_not_yours
from smtrading.common.errors import ErrorCode

REAL = uuid.UUID("3360e91e-ca71-4c8f-9208-37704aa0fb34")
MANGLED = uuid.UUID("3360e91e-441c-4ca8-8d0b-37704aa0fb34")
OTHER = uuid.UUID("37a697f0-ffd2-4aa7-8376-b9322ca6e66d")

MINE = [
    {"portfolio_id": str(REAL), "name": "Portafoglio Reale USA", "code": "REA",
     "permission": "read"},
    {"portfolio_id": str(OTHER), "name": "Prova", "code": None, "permission": "trade"},
]


def test_lists_the_agents_portfolios_with_full_id_and_name():
    e = portfolio_not_yours(MANGLED, "read", MINE)
    assert e.code == ErrorCode.FORBIDDEN
    assert str(MANGLED) in e.message
    assert "does not exist or is not one of your portfolios" in e.message
    assert f"{REAL} = Portafoglio Reale USA" in e.message
    assert f"{OTHER} = Prova" in e.message
    assert "copy" in e.message  # copy the id, do not retype it
    assert e.details == {"portfolio_id": str(MANGLED), "needed": "read",
                         "your_portfolios": MINE}


def test_the_trade_need_is_kept_in_the_details():
    e = portfolio_not_yours(MANGLED, "trade", MINE)
    assert e.details["needed"] == "trade"


def test_no_portfolio_at_all():
    e = portfolio_not_yours(MANGLED, "read", [])
    assert e.code == ErrorCode.FORBIDDEN
    assert "you have no portfolios" in e.message
    assert e.details["your_portfolios"] == []


def test_a_long_list_is_cut_and_says_how_many_more():
    """Review 17/12: the details stay small for an agent with many portfolios."""
    from smtrading.agents.service import MAX_LISTED_PORTFOLIOS

    many = [{"portfolio_id": str(uuid.UUID(int=i)), "name": f"P{i:03d}", "code": None,
             "permission": "read"} for i in range(MAX_LISTED_PORTFOLIOS + 7)]
    e = portfolio_not_yours(MANGLED, "read", many)
    assert e.details["your_portfolios"] == many[:MAX_LISTED_PORTFOLIOS]
    assert e.details["more"] == 7
    assert f"P{MAX_LISTED_PORTFOLIOS - 1:03d}" in e.message
    assert f"P{MAX_LISTED_PORTFOLIOS:03d}" not in e.message
    assert "7 more" in e.message and "list_portfolios" in e.message
    assert "more" not in portfolio_not_yours(MANGLED, "read", MINE).details


async def test_the_list_failing_still_answers_forbidden(monkeypatch):
    """Review 17/12: the extra query for the list cannot turn the refusal into an
    internal error: FORBIDDEN as before the change, without the list."""
    from smtrading.agents import service
    from smtrading.common.errors import SMTError

    async def none(*_a):
        return None

    async def boom(*_a):
        raise RuntimeError("db down")

    monkeypatch.setattr(service, "get_permission", none)
    monkeypatch.setattr(service, "agent_portfolio_choices", boom)
    try:
        await service.require_permission(object(), uuid.uuid4(), MANGLED, "trade")
    except SMTError as e:
        assert e.code == ErrorCode.FORBIDDEN
        assert e.message == "agent has no trade permission on this portfolio"
        assert e.details == {"portfolio_id": str(MANGLED), "needed": "trade"}
    else:
        raise AssertionError("not refused")
