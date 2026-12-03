"""GET /api/agents/tools-by-role: the tools each role sees (read only, from mcp.roles)."""

from test_admin_users import env  # noqa: F401  (env: the fixture)

from smtrading.agents.models import Agent
from smtrading.mcp.roles import ROLE_LABELS, ROLE_TOOLS


async def test_tools_by_role(env):  # noqa: F811
    async with env.sm() as s:
        s.add_all([Agent(name="Quant Researcher", token_prefix="tbr00001", token_hash="x"),
                   Agent(name="Bot di prova", token_prefix="tbr00002", token_hash="x")])
        await s.commit()
    email, _ = await env.add_user("viewer")  # read only: a viewer reads it too
    c = await env.client(email)
    r = await c.get("/api/agents/tools-by-role")
    assert r.status_code == 200, r.text
    body = r.json()
    assert [x["role"] for x in body["roles"]] == list(ROLE_LABELS)
    quant = next(x for x in body["roles"] if x["role"] == "quant_researcher")
    assert quant["agents"] == ["Quant Researcher"] and quant["label"] == "Quant Researcher"
    assert quant["tools"] == sorted(ROLE_TOOLS["quant_researcher"])
    assert "run_backtest_batch" in quant["tools"] and "place_order" in quant["hidden"]
    assert len(quant["tools"]) + len(quant["hidden"]) == body["total_tools"]
    assert body["full_catalog_agents"] == ["Bot di prova"]
