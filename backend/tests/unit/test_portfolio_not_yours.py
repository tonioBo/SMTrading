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
