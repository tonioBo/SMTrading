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
    assert set(STATIC_NODES) == {"pc", "portal", "mcp", "rules", "ng", "eng", "db", "px", "sync", "sim", "tg",
                                 "tv", "twins", "wake", "sorv", "ds", "sp", "gabbia", "gpu", "prove", "ricerca",
                                 "regista"}
    columns = {k: n["column"] for k, n in STATIC_NODES.items()}
    assert columns == {"pc": 1, "portal": 1, "mcp": 2, "rules": 2, "twins": 2, "wake": 2, "sorv": 2, "prove": 2,
                       "ricerca": 2, "regista": 2,
                       "ng": 3, "eng": 3,
                       "db": 3,
                       "px": 3, "ds": 3, "sp": 3, "gabbia": 3, "gpu": 3,
                       "sync": 4, "sim": 4, "tg": 4, "tv": 4}
    kinds = {"agent", "core", "db", "data", "ng", "tg", "tv", "broker"}
    for n in STATIC_NODES.values():
        assert n["kind"] in kinds and n["label"] and n["description"]
    assert set(DESTS) - {"mcp"} <= set(STATIC_NODES)
    assert ONE_WAY_DESTS == {"tg"}  # the engine answers (an order id, a preview)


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
    """«Sveglia in giornata»: Prezzi (closed bars) → Sveglia → Paperclip (a task to the Portfolio
    Manager) or Telegram (no agent), drawn by the `wake:<id>` events of the intraday triggers (the
    link from the Database never lit: removed)."""
    from smtrading.flow.map import STATIC_LINKS, STATIC_NODES, link_key
    from smtrading.flow.summary import _tool
    for pair in (("px", "wake"), ("pc", "wake"), ("wake", "tg")):
        assert pair in STATIC_LINKS, pair
    assert ("db", "wake") not in STATIC_LINKS
    assert STATIC_NODES["wake"]["label"] == "Sveglia in giornata"
    assert link_key("wake", "pc") == "pc|wake"  # the task travels back to Paperclip
    assert _tool({"kind": "wake", "hops": ["segnale"]}) == "sveglia in giornata"


def test_the_laboratorio_cage_path():
    """«Gabbia del Laboratorio»: the data of a lab run or of a night come from the price history (Storico
    prezzi), the cage runs the code, the results (signals, the run's result) go to the Database."""
    from smtrading.flow.events import lab_night_route, lab_run_route
    from smtrading.flow.map import STATIC_LINKS, STATIC_NODES, link_key
    from smtrading.flow.summary import _tool
    node = STATIC_NODES["gabbia"]
    assert node["label"] == "Gabbia del Laboratorio" and node["kind"] == "core"
    for pair in (("sp", "gabbia"), ("gabbia", "db")):
        assert pair in STATIC_LINKS, pair
    assert link_key("db", "gabbia") == "gabbia|db"
    assert lab_night_route("ok", "LAB-3") == (["sp", "gabbia", "db"],
                                              ["dati della notte", "segnali LAB-3"], "ok")
    assert lab_night_route("errore", "LAB-3") == (["sp", "gabbia", "db"],
                                                  ["dati della notte", "codice in errore LAB-3"], "error")
    assert lab_night_route("gabbia_ferma", "LAB-3") == (["sp", "gabbia"], ["gabbia ferma LAB-3"], "error")
    assert lab_run_route("sviluppo", "LAB-4", False) == (["sp", "gabbia", "db"],
                                                         ["dati della prova", "prova LAB-4"], "ok")
    assert lab_run_route("holdout", "LAB-4", True) == (["sp", "gabbia", "db"],
                                                       ["dati della prova", "prova finale LAB-4"], "error")
    assert _tool({"kind": "lab", "hops": ["dati della notte"]}) == "gabbia del Laboratorio"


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
    from smtrading.flow.map import connector_hub
    for name, label in DATA_SOURCE_LABELS.items():
        if connector_hub(name) == "ds":  # the local model sits around its own node «Modello locale (GPU)»
            assert label in ds["description"], label
    assert ("mcp", "ds") in STATIC_LINKS and link_key("ds", "mcp") == "mcp|ds"
    # the MCP reads it; since 04/12 its answers are also kept in the history (storico.dati); since 12/12 the GPU's
    # jobs read filings, calls and social posts from it through the «Regista della scheda»
    assert [p for p in STATIC_LINKS if "ds" in p] == [("mcp", "ds"), ("ds", "sp"), ("ds", "regista")]
    assert "ds" in DESTS and "ds" not in ONE_WAY_DESTS


def test_the_price_history_node():
    """«Storico prezzi»: Prezzi writes to it, it sends to Sestante at night, the MCP reads it."""
    from smtrading.flow.map import STATIC_LINKS, link_key
    assert ("px", "sp") in STATIC_LINKS and ("sp", "ng") in STATIC_LINKS
    assert ("ds", "sp") in STATIC_LINKS  # the free data sources' answers kept (storico.dati)
    assert link_key("mcp", "sp") == "mcp|sp" and link_key("sp", "mcp") == "mcp|sp"
    assert STATIC_NODES["sp"]["label"] == "Storico prezzi"


def test_catalog_liquidity_check_on_the_map():
    """«Catalogo più grande»: the monthly liquidity check reads the providers and switches thin instruments off."""
    from smtrading.flow.map import STATIC_LINKS, STATIC_NODES
    assert ("px", "db") in STATIC_LINKS and "catalogo" in STATIC_NODES["db"]["description"]


def test_every_neurograph_tool_has_an_italian_label():
    from smtrading.admin.routes_neurograph_lab import TOOL_LABEL_IT, neurograph_tool_names

    assert set(neurograph_tool_names()) == set(TOOL_LABEL_IT)
    assert all(TOOL_LABEL_IT.values())


def test_the_audit_fixes_on_the_map():
    """The 02/12 audit of the river: every new node and link is real and the old fake ones are gone."""
    from smtrading.flow.map import (
        STATIC_LINKS,
        STATIC_NODES,
        STREAMING_PROVIDERS,
        TOOL_DEST,
        link_key,
    )

    assert TOOL_DEST["check_tradable"] == "db" and TOOL_DEST["get_market_status"] == "mcp"
    for t in ("get_market_link", "get_short_check", "get_trend_status"):
        assert TOOL_DEST[t] == "ng"
    for pair in (("sorv", "tg"), ("sync", "tg"), ("rules", "tg"), ("portal", "tg"), ("sorv", "pc"),
                 ("pc", "db"), ("sorv", "eng"), ("portal", "eng"), ("portal", "db"), ("portal", "tv"),
                 ("px", "ng"), ("px", "sp")):
        assert pair in STATIC_LINKS, pair
    assert link_key("sp", "px") == "px|sp"  # bars read back from the price history
    assert set(STREAMING_PROVIDERS) == {"alpaca", "binance", "finnhub", "kraken", "twelvedata"}
    assert "Yahoo" not in STATIC_NODES["px"]["description"]
    assert "get_short_check" in STATIC_NODES["ng"]["description"]


def test_system_messages_come_from_their_node():
    from smtrading.flow.map import STATIC_NODES
    from smtrading.telegram.outbox import ORIGINS, is_system, system_origin

    assert all(o in STATIC_NODES for o in ORIGINS)
    assert system_origin("system:sync") == "sync" and system_origin("system") == "sorv"
    assert system_origin("system:nowhere") == "sorv"
    assert is_system("system") and is_system("system:eng") and not is_system("agent:x")


def test_portal_actions_route():
    from smtrading.flow.events import portal_route

    assert portal_route("admin:order.place") == ("eng", "ordine dal portale")
    assert portal_route("admin:portfolio.archive")[0] == "db"
    assert portal_route("admin:something.new") == ("db", "impostazione dal portale")


def test_per_minute_totals_become_events():
    from datetime import UTC, datetime

    from smtrading.flow.events import _pulse_event, _storico_writes, storico_label
    from smtrading.flow.pulses import Pulse

    end = datetime(2026, 12, 2, 21, 1, tzinfo=UTC)
    conn = _pulse_event(Pulse(100, end, "conn", ("yahoo", "quote"), "ok", 42))
    assert conn["path"] == ["conn:yahoo", "px"] and conn["count"] == 42 and conn["kind"] == "conn"
    assert conn["connector"] == "yahoo" and conn["hops"] == ["prezzi"] and conn["ts"] == end
    back = _pulse_event(Pulse(100, end, "storico_r", ("1m",), "ok", 3))
    assert back["path"] == ["sp", "px"] and back["count"] == 3
    assert _pulse_event(Pulse(100, end, "ng_send", ("barre1m",), "error", 1))["path"] == ["px", "ng"]
    assert _pulse_event(Pulse(100, end, "ng_send", ("portafoglio",), "ok", 1))["path"] == ["db", "ng"]
    assert _pulse_event(Pulse(100, end, "pc_task", ("protection",), "ok", 1))["path"] == ["sorv", "pc"]
    assert _pulse_event(Pulse(100, end, "pc_read", ("costs",), "ok", 1))["path"] == ["pc", "db"]
    assert _pulse_event(Pulse(100, end, "tv_read", ("markets",), "ok", 9))["path"] == ["px", "tv"]
    assert _pulse_event(Pulse(100, end, "tv_read", ("orders",), "ok", 9))["path"] == ["db", "tv"]
    posta = _pulse_event(Pulse(100, end, "ng_posta", ("posta",), "error", 1))  # «Posta di Sestante»
    assert posta["path"] == ["portal", "ng"] and posta["hops"] == ["lettura della posta"] and posta["outcome"] == "error"
    from smtrading.flow.map import STATIC_LINKS, link_key
    assert ("portal", "ng") in STATIC_LINKS and link_key("ng", "portal") == "portal|ng"
    assert _pulse_event(Pulse(100, end, "unknown", ("x",), "ok", 1)) is None
    writes = _storico_writes([Pulse(100, end, "storico_w", ("flush",), "ok", 20),
                              Pulse(100, end, "storico_w", ("prezzi",), "ok", 33000),
                              Pulse(100, end, "storico_w", ("candele",), "ok", 168),
                              Pulse(100, end, "storico_w", ("flush",), "error", 1)])
    ok = next(e for e in writes if e["outcome"] == "ok")
    assert ok["path"] == ["px", "sp"] and ok["count"] == 20
    assert ok["hops"] == ["storico: 33000 prezzi, 168 candele"]
    assert next(e for e in writes if e["outcome"] == "error")["count"] == 1
    assert storico_label(0, 5) == "storico: 5 candele"


def test_twins_bars_and_liquidity_check_travel_their_links():
    """04/12 audit: Prezzi → Gemelli and Prezzi → Database were drawn but nothing ever travelled them."""
    from datetime import UTC, datetime

    from smtrading.flow import pulses
    from smtrading.flow.events import _pulse_event
    from smtrading.flow.pulses import Pulse

    end = datetime(2026, 12, 4, 22, 1, tzinfo=UTC)
    twins = _pulse_event(Pulse(100, end, pulses.TWIN_BARS, (), "ok", 12))
    assert twins["path"] == ["px", "twins"] and twins["count"] == 12
    liquidity = _pulse_event(Pulse(100, end, pulses.LIQUIDITY, (), "ok", 600))
    assert liquidity["path"] == ["px", "db"] and liquidity["count"] == 600
    trials = _pulse_event(Pulse(100, end, pulses.LAB_TRIAL_BARS, (), "ok", 3))  # owner 12/12: Prezzi → Prove
    assert trials["path"] == ["px", "prove"] and trials["count"] == 3


# the static links whose events are built from data, not from a literal path in flow/events.py
_DYNAMIC_LINKS = {
    frozenset(("mcp", d)) for d in ("px", "ng", "db", "tg", "ds", "sp")  # an MCP call: the tool's destination
} | {
    frozenset(p) for p in (
        # Telegram messages: drawn from the node that sends them (telegram.outbox.ORIGINS)
        ("eng", "tg"), ("sorv", "tg"), ("sync", "tg"), ("rules", "tg"), ("portal", "tg"), ("twins", "tg"),
        ("gpu", "tg"),  # the news sentinel of the local model (origin `gpu`)
        ("ricerca", "tg"),  # the «Ricerca notturna»'s morning report (origin `ricerca`)
        ("gabbia", "tg"),  # the Laboratorio's nights (`system:lab`, drawn from its cage)
        ("sorv", "eng"),  # a system order: ["sorv", *path]
        ("portal", "eng"), ("portal", "db"),  # a portal action (PORTAL_ROUTES)
        ("px", "ng"),  # NG_SEND_ROUTE
        ("db", "tv"), ("px", "tv"),  # TV_READ: the screen decides the source
        ("ds", "sp"),  # STORICO_D: the origin decides the source
    )
}


def test_every_static_link_has_an_event_that_travels_it():
    """A link drawn on the river that nothing ever travels is a dead edge: each one is in a literal path of
    flow/events.py or in the short list of paths built from data above."""
    import re
    from itertools import pairwise
    from pathlib import Path

    from smtrading.flow import events
    from smtrading.flow.map import STATIC_LINKS

    src = Path(events.__file__).read_text(encoding="utf-8")
    literal = set()
    for m in re.finditer(r'\[((?:"[a-z_]+",\s*)+"[a-z_]+")\]', src):
        keys = re.findall(r'"([a-z_]+)"', m.group(1))
        literal |= {frozenset(p) for p in pairwise(keys)}
    dead = [link for link in STATIC_LINKS if frozenset(link) not in literal | _DYNAMIC_LINKS]
    assert not dead, f"links with no event: {dead}"


def test_the_price_history_tells_the_lab_snapshot():
    """The lab's nightly snapshot (lab.snapshot) writes into the history the lab reads: the node says so."""
    from smtrading.flow.map import STATIC_NODES
    assert "istantanea notturna per il Laboratorio" in STATIC_NODES["sp"]["description"]


def test_gpu_node_links_and_origin():
    """«Modello locale (GPU)»: reads the news from the history and writes the classifications back (sp|gpu, the
    write travelling backwards), sends the news sentinel's alerts to Telegram (origin `gpu`), its connector around
    it; the lab reads the classifications from the history (sp → gabbia)."""
    from smtrading.flow.map import CONNECTOR_HUBS, STATIC_LINKS, connector_hub, link_key
    from smtrading.telegram.outbox import ORIGINS

    gpu = STATIC_NODES["gpu"]
    assert gpu["label"] == "Modello locale (GPU)" and gpu["column"] == 3
    assert ("sp", "gpu") in STATIC_LINKS and ("gpu", "tg") in STATIC_LINKS and ("sp", "gabbia") in STATIC_LINKS
    assert link_key("gpu", "sp") == "sp|gpu"
    assert "gpu" in ORIGINS and "gpu" in CONNECTOR_HUBS and connector_hub("local_llm") == "gpu"
    assert link_key("conn:local_llm", "gpu") == "conn:local_llm|gpu"


def test_news_llm_pulse_event():
    from datetime import UTC, datetime

    from smtrading.flow.events import _pulse_event
    from smtrading.flow.pulses import NEWS_LLM, Pulse

    end = datetime(2026, 12, 8, 21, 1, tzinfo=UTC)
    e = _pulse_event(Pulse(100, end, NEWS_LLM, ("nuove",), "ok", 12))
    assert e["path"] == ["gpu", "sp"] and e["hops"] == ["classificate: 12 notizie"] and e["count"] == 12
    e = _pulse_event(Pulse(100, end, NEWS_LLM, ("recupero",), "ok", 15))
    assert e["hops"] == ["recupero: 15 notizie classificate"]
    e = _pulse_event(Pulse(100, end, NEWS_LLM, ("nuove",), "error", 1))
    assert e["hops"] == ["modello locale non raggiungibile"] and e["outcome"] == "error"


def test_the_lab_trials_path_nightly_signals_to_the_simulated_broker():
    """Owner 12/12: the Laboratorio's trials run by the rules: the cage's nightly signals (Gabbia → Database) and the
    bars (Prezzi) → Prove del Laboratorio → Motore ordini → Simulato, drawn by the `prova:<id>` events; no agent."""
    from smtrading.flow.map import AGENT_DESCRIPTIONS, STATIC_LINKS, STATIC_NODES, link_key
    from smtrading.flow.summary import _tool
    for pair in (("gabbia", "db"), ("db", "prove"), ("px", "prove"), ("prove", "eng"), ("eng", "sim")):
        assert pair in STATIC_LINKS, pair
    assert link_key("eng", "prove") == "prove|eng"
    assert not any("prove" in (a, b) and (a.startswith("agent") or b in ("pc", "mcp")) for a, b in STATIC_LINKS)
    assert "portafoglio nascosto" in STATIC_NODES["prove"]["description"]
    assert "ordini del Laboratorio" not in AGENT_DESCRIPTIONS["sperimentatore"]
    assert _tool({"kind": "lab_prova", "hops": ["segnali notturni"]}) == "prova del Laboratorio"
