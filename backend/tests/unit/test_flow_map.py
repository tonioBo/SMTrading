"""Guards of the «Fiume dei flussi» map (spec «Sempre aggiornata»): a new MCP tool, MCP
resource or broker kind without a destination / label fails here."""

from smtrading.flow.map import (
    BROKER_LABELS,
    DESTS,
    ONE_WAY_DESTS,
    RESOURCE_DEST,
    STATIC_NODES,
    TOOL_DEST,
    destination,
)
from smtrading.mcp.server import build_mcp


async def test_every_mcp_tool_has_a_destination():
    names = {t.name for t in await build_mcp().list_tools()}
    assert names <= set(TOOL_DEST), sorted(names - set(TOOL_DEST))
    assert set(TOOL_DEST) <= names, sorted(set(TOOL_DEST) - names)  # no stale entry
    assert set(TOOL_DEST.values()) <= {"eng", "px", "ng", "db", "tg", "ds", "sp", "mcp"}
    assert TOOL_DEST["get_price_history"] == "sp" and TOOL_DEST["get_ticks"] == "sp"
    assert TOOL_DEST["get_forecast"] == "ng" and TOOL_DEST["place_order"] == "eng" and TOOL_DEST["get_bars"] == "px"
    assert TOOL_DEST["send_telegram"] == "tg"
    for tool in ("get_economic_calendar", "get_company_filings", "get_macro", "get_sentiment",
                 "get_news_world", "get_predictions"):
        assert TOOL_DEST[tool] == "ds", tool  # the free data sources: «Fonti dati»


async def test_every_mcp_resource_has_a_destination():
    mcp = build_mcp()
    uris = [str(r.uri) for r in await mcp.list_resources()]
    uris += [t.uri_template for t in await mcp.list_resource_templates()]
    schemes = {u.split("://", 1)[0] for u in uris}
    assert schemes <= set(RESOURCE_DEST), sorted(schemes - set(RESOURCE_DEST))
    assert destination("resource:portfolio://abc") == "db"
    assert destination("resource:markets://hours") == "px"


def test_destination_of_an_unknown_method_is_the_mcp():
    assert destination("no_such_tool") == "mcp"
    assert destination("get_quote") == "px"


def test_every_broker_kind_has_a_label():
    from smtrading.admin.routes_brokers import KINDS
    from smtrading.brokers.live import LIVE_KINDS
    assert set(KINDS) | set(LIVE_KINDS) <= set(BROKER_LABELS)
    assert BROKER_LABELS["alpaca_paper"] == "Alpaca (prova)"
    assert BROKER_LABELS["t212_live"] == "Trading 212 reale"


def test_static_nodes():
    assert set(STATIC_NODES) == {"pc", "mcp", "rules", "ng", "eng", "db", "px", "sync", "sim", "tg",
                                 "tv", "twins", "wake", "ds", "sp"}
    columns = {k: n["column"] for k, n in STATIC_NODES.items()}
    assert columns == {"pc": 1, "mcp": 2, "rules": 2, "twins": 2, "wake": 2, "ng": 3, "eng": 3,
                       "db": 3,
                       "px": 3, "ds": 3, "sp": 3,
                       "sync": 4, "sim": 4, "tg": 4, "tv": 4}
    kinds = {"agent", "core", "db", "data", "ng", "tg", "tv", "broker"}
    for n in STATIC_NODES.values():
        assert n["kind"] in kinds and n["label"] and n["description"]
    assert set(DESTS) - {"mcp"} <= set(STATIC_NODES)
    assert ONE_WAY_DESTS == {"eng", "tg"}


def test_the_nightly_export_link_database_to_neurograph():
    from smtrading.flow.map import STATIC_LINKS, link_key
    assert ("db", "ng") in STATIC_LINKS
    assert link_key("db", "ng") == "db|ng" and link_key("ng", "db") == "db|ng"
    assert link_key("mcp", "ng") == "mcp|ng"  # get_forecast keeps its own link


def test_the_twins_path_approved_strategies_to_the_simulated_broker():
    """«Gemelli senza agenti»: Database (approved strategies) and Prezzi (daily bars) →
    Gemelli → Motore ordini → Simulato, drawn by the `twin:<id>` events."""
    from smtrading.flow.events import TWIN_SOURCE
    from smtrading.flow.map import STATIC_LINKS, link_key
    from smtrading.flow.summary import _tool
    from smtrading.twins.core import SOURCE
    for pair in (("db", "twins"), ("px", "twins"), ("twins", "eng"), ("eng", "sim")):
        assert pair in STATIC_LINKS, pair
    assert link_key("eng", "twins") == "twins|eng"
    assert TWIN_SOURCE == SOURCE
    assert _tool({"kind": "twin", "hops": ["strategie approvate"]}) == "gemello senza agenti"


def test_the_twins_evening_recap_link_to_telegram():
    """The twins' evening recap on Telegram (smtrading.twins.recap): Gemelli → Telegram."""
    from smtrading.flow.events import TELEGRAM_CATEGORY_IT, TWINS_CATEGORY
    from smtrading.flow.map import STATIC_LINKS, link_key
    from smtrading.twins.recap import CATEGORY
    assert ("twins", "tg") in STATIC_LINKS and link_key("tg", "twins") == "twins|tg"
    assert TWINS_CATEGORY == CATEGORY and TELEGRAM_CATEGORY_IT[CATEGORY]


def test_the_day_wake_path_signals_to_the_portfolio_manager():
    """«Sveglia in giornata»: Database (approved strategies) and Prezzi (closed bars) →
    Sveglia → Paperclip (a task to the Portfolio Manager) or Telegram (no agent), drawn
    by the `wake:<id>` events of the intraday triggers."""
    from smtrading.flow.map import STATIC_LINKS, STATIC_NODES, link_key
    from smtrading.flow.summary import _tool
    for pair in (("db", "wake"), ("px", "wake"), ("pc", "wake"), ("wake", "tg")):
        assert pair in STATIC_LINKS, pair
    assert STATIC_NODES["wake"]["label"] == "Sveglia in giornata"
    assert link_key("wake", "pc") == "pc|wake"  # the task travels back to Paperclip
    assert _tool({"kind": "wake", "hops": ["segnale"]}) == "sveglia in giornata"


def test_the_tv_link_database_to_the_tv_screen():
    from smtrading.flow.events import tv_label
    from smtrading.flow.map import STATIC_LINKS, STATIC_NODES, link_key
    assert ("db", "tv") in STATIC_LINKS and STATIC_NODES["tv"]["label"] == "Schermo TV"
    assert link_key("tv", "db") == "db|tv"
    assert tv_label("send", "campaign", False) == "schermata Campagna e portafogli"
    assert tv_label("display", "flow", True) == "rotazione"
    assert tv_label("power_off", None, False) == "spegnimento"
    assert ("px", "tv") in STATIC_LINKS and link_key("tv", "px") == "px|tv"  # «Mercati di oggi»
    from smtrading.flow.events import TV_SCREEN_IT
    from smtrading.tv.service import SCREENS
    assert TV_SCREEN_IT == SCREENS


def test_data_sources_node_is_real():
    """«Fonti dati»: one node for the free data sources, named after every registered
    source (a new source without a name fails here), reached from the MCP only."""
    from smtrading.datasources import DATA_SOURCES
    from smtrading.flow.map import DATA_SOURCE_LABELS, STATIC_LINKS, link_key

    assert set(DATA_SOURCE_LABELS) == set(DATA_SOURCES)
    from smtrading.connectors.service import DATA_SOURCE_CONNECTORS
    assert set(DATA_SOURCE_CONNECTORS) == set(DATA_SOURCES)  # every source has its row
    assert DATA_SOURCE_LABELS["sec_edgar"] == "SEC EDGAR" and DATA_SOURCE_LABELS["ecb"] == "BCE"
    assert DATA_SOURCE_LABELS["feargreed"] == "alternative.me" and DATA_SOURCE_LABELS["cboe"] == "Cboe"
    assert {"FINRA", "Eurostat", "CFTC", "GDELT"} <= set(DATA_SOURCE_LABELS.values())
    ds = STATIC_NODES["ds"]
    assert ds["label"] == "Fonti dati" and ds["kind"] == "data"
    for label in DATA_SOURCE_LABELS.values():
        assert label in ds["description"], label
    assert ("mcp", "ds") in STATIC_LINKS and link_key("ds", "mcp") == "mcp|ds"
    assert [p for p in STATIC_LINKS if "ds" in p] == [("mcp", "ds")]
    assert "ds" in DESTS and "ds" not in ONE_WAY_DESTS


def test_the_price_history_node():
    """«Storico prezzi»: Prezzi writes to it, it sends to Neurograph at night, the MCP reads it."""
    from smtrading.flow.map import STATIC_LINKS, link_key
    assert ("px", "sp") in STATIC_LINKS and ("sp", "ng") in STATIC_LINKS
    assert link_key("mcp", "sp") == "mcp|sp" and link_key("sp", "mcp") == "mcp|sp"
    assert STATIC_NODES["sp"]["label"] == "Storico prezzi"


def test_catalog_liquidity_check_on_the_map():
    """«Catalogo più grande»: the monthly liquidity check reads the providers and switches thin instruments off."""
    from smtrading.flow.map import STATIC_LINKS, STATIC_NODES
    assert ("px", "db") in STATIC_LINKS and "catalogo" in STATIC_NODES["db"]["description"]
