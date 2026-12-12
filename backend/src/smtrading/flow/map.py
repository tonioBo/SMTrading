"""The node map of the «Fiume dei flussi»: nodes, links, where each MCP tool goes.

Columns, left to right: 0 agents · 1 orchestration (Paperclip) and the portal · 2 MCP door, automatic
rules, the twins without agents, the «Ricerca notturna», the day wake, «Sorveglianza» (the monitoring jobs) and the
«Regista della scheda» (the GPU's queue) · 3 engine and data (Sestante, Motore ordini, Database, Prezzi,
Fonti dati) · 4 outputs
(BrokerSync, Simulato, Telegram, Schermo TV) · 5 brokers. Agent nodes are the `agents` rows, broker
nodes the `broker_links` kinds that exist (one per kind). `kind` is the colour family.

Destinations of an MCP call: "eng" (Motore ordini), "px" (Prezzi), "ng" (Sestante), "sp" (Storico prezzi),
"db" (Database), "tg" (Telegram), "ds" (Fonti dati: the free public sources read by the
read-only tools, `smtrading.datasources`), "mcp" (the call ends at the MCP). Calls to "tg" are
one way (a message); the others answer (`… → MCP → Paperclip`), the engine too (an order id, a preview).
Database → Sestante: the nightly files (decisions, orders, fills, portfolio); Prezzi → Sestante: the
minute bars of the Nasdaq-100 and the market data collection (not MCP calls). Portale → Schermo TV: a
screen sent to a user's smart TV (`smtrading.tv`); Database / Prezzi → Schermo TV: what the TV reads
for its screens (Prezzi: the indices, followed titles and sector map of «Mercati di oggi», a universe of
more than 600 titles: the changes at the last close, from the daily rows in the Database,
`routes_explore.LIVE_SNAPSHOT_MAX`). Portale → Motore / Database / Telegram: a person's
action in the portal (the `admin:*` audit rows, a test message); Portale → Sestante: the «Posta di Sestante»,
the mailbox and the guide read from Sestante (`smtrading.neurograph.posta`) and the «Prova collegamento» of its
address (`smtrading.neurograph.indirizzo`), per minute totals. Sorveglianza → Telegram: the
monitoring jobs' messages (each system message is drawn from the node that sends it:
`telegram.outbox.ORIGINS`); Sorveglianza → Paperclip: a task opened for an agent (goal alerts,
protections); Sorveglianza → Motore: the system's own orders (day close, plan close); Paperclip →
Database: what the Paperclip reader keeps (costs, runs, routines). Database → Gemelli
→ Motore ordini (→ Simulato) is the path of the twins (`smtrading.twins`): the CEO's
approved strategies read from the database, the closed daily bars from Prezzi, the
next-session orders through the engine, filled by the simulated broker. Gemelli → Telegram: their
evening recap, once per trading day after the last close (`smtrading.twins.recap`).
Agent ↔ agent: the exchanges between agents in Paperclip (a task opened for another agent,
a comment to it, a handoff; `smtrading.flow.exchanges`), one link per pair that talked
lately, drawn as an arc on the agents' column. Prezzi → Sveglia in giornata → Paperclip (or Telegram) is the day wake
(`smtrading.intraday.wake`): at each closed bar the approved day strategies of a portfolio
in day mode are checked, and a trigger opens a task for its Portfolio Manager (drawn on the
link Paperclip–Sveglia, travelled backwards like an MCP answer) or, without an agent, a
Telegram message. Prezzi → Storico prezzi: the prices and bars kept in the database (`smtrading.storico`, per
minute totals of the writes), travelled backwards when the router answers bars from it; Storico prezzi →
Sestante: its nightly «storico» files; MCP → Storico prezzi: get_price_history and get_ticks. Since 04/12 the same
node keeps the news and the free data sources' answers (`smtrading.storico.dati`): Prezzi → Storico for the news of
the router's providers and the earnings dates, Fonti dati → Storico for the macro series, sentiment, prediction
quotes, GDELT's news and the calendars (per minute totals, `pulses.STORICO_D`); MCP → Storico: get_news_history,
get_macro_history, get_sentiment_history, get_events_history. Storico prezzi → Modello locale (GPU) (08/12): the local
model on the home PC reads the news every 15 minutes and writes its classifications back (per minute totals,
`pulses.NEWS_LLM`, drawn backwards), its alerts go to Telegram; its connector `local_llm` sits around it.
Since 12/12 the «Regista della scheda» (`smtrading.newsllm.regista`) stands in front of it: every request to the GPU
takes a turn there (`pulses.GPU_TURNO`, one per job), drawn from the job's input (Storico prezzi: the news; Fonti dati:
filings, calls, social posts; Prezzi: the earnings calendar; Database: the podcast's facts) through the Regista to
the card and on to its output (Database: the cards of documents, earnings, calls, social mood and the digests;
Storico prezzi: the translations of the European sources; Telegram: the messages of origin `gpu`). «Ricerca
notturna» (`smtrading.ricerca`, 12/12), beside the twins: the night reads the daily bars from Storico prezzi and the
fee schedule from the Database, writes its candidates back (the link travelled backwards); its hidden test
portfolios run through the twins' engine (Prezzi → Ricerca, the closed bars; Ricerca → Motore ordini → Simulato);
its morning report goes to Telegram (origin `ricerca`). The Laboratorio's own messages come from its cage
(`system:lab` → `gabbia`).

High-volume flows (a connector's call, the price history's writes and reads, the TV's reads, the
Sestante sends that keep no row, the Paperclip tasks and reads) are counted per minute in Redis
(`flow.pulses`): one event per minute and kind, with its `count`.

Connectors (01/12): every enabled connector is a small node of its own around its hub, a
market-data provider around «Prezzi», a free data source around «Fonti dati»
(`conn:<name>`, `hub`), linked to it; a pulse travels the link when that connector really
served calls in that minute (`marketdata.served`). The worker's data-source warm-up
(`datasources.warm`, before the agents' routines) reads the same connectors: its reads are
pulses on those links like a tool's, with no MCP call and no node of its own.

The lens (v2): every MCP tool and resource belongs to one family (`TOOL_FAMILY`,
`RESOURCE_FAMILY`), every market-data provider of the router has a display name
(`PRICE_SOURCE_LABELS`); guards in `tests/unit/test_flow_families.py`.
"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import smtrading.marketdata.providers  # noqa: F401  (registration)
from smtrading.agents.models import Agent
from smtrading.brokers.models import BrokerLink
from smtrading.connectors.models import Connector
from smtrading.datasources import DATA_SOURCES
from smtrading.instruments.market_hours import local_date, session_on
from smtrading.marketdata.registry import PROVIDERS
from smtrading.newsllm.regista import ALTRO, LAVORI

DESTS = ("eng", "px", "ng", "db", "tg", "ds", "sp", "mcp")
ONE_WAY_DESTS = frozenset({"tg"})  # the engine answers (an order id, a preview)

_ENG, _PX, _NG, _DB, _TG, _DS, _SP = "eng", "px", "ng", "db", "tg", "ds", "sp"
_GPU = "gpu"  # the local model on the home PC's GPU (smtrading.newsllm)

# MCP tool name -> destination node (guard: tests/unit/test_flow_map.py)
TOOL_DEST: dict[str, str] = {
    # tools_portfolio: portfolio reads from the database
    "list_portfolios": _DB, "get_portfolio": _DB, "get_positions": _DB,
    "get_transactions": _DB, "get_performance": _DB, "get_risk_limits": _DB,
    # tools_orders: the order engine (risk checks, cash, orders); plain reads of the
    # orders table answer from the database
    "check_tradable": _DB,  # the broker tradability kept by BrokerSync (brokers.tradability)
    "preview_order": _ENG, "place_order": _ENG,
    "place_bracket_order": _ENG, "place_oco_order": _ENG, "modify_order": _ENG,
    "cancel_order": _ENG, "cancel_all_orders": _ENG, "close_position": _ENG,
    "close_all_positions": _ENG,
    "get_order": _DB, "list_orders": _DB,
    # tools_market: market data, news, instruments
    "search_instruments": _PX, "get_instrument": _PX, "get_quote": _PX, "get_bars": _PX,
    "get_market_status": "mcp",  # computed by the MCP from the market calendar
    "get_indicators": _PX, "get_fx_rate": _PX, "get_news": _PX,
    "get_fundamentals": _PX, "get_earnings_calendar": _PX, "get_dividends": _PX,
    "screen": _PX,
    # tools_signals: the «Segnali» computation (market data, cached)
    "get_active_signals": _PX,
    # tools_alerts / tools_watch: watchlists and alerts kept in the database
    "get_triggered_alerts": _DB, "list_watchlists": _DB, "create_watchlist": _DB,
    "add_to_watchlist": _DB, "remove_from_watchlist": _DB, "delete_watchlist": _DB,
    "create_alert": _DB, "list_alerts": _DB, "delete_alert": _DB,
    # tools_backtest / tools_research
    "run_backtest": _DB, "get_backtest": _DB, "list_backtests": _DB,
    "run_walk_forward": _DB, "run_param_sweep": _DB, "run_portfolio_backtest": _DB,
    "run_backtest_batch": _DB,
    "get_research": _DB, "list_research": _DB,
    # tools_lab: lab strategies and their runs, in the database (the cage is the worker's)
    "run_lab_backtest": _DB, "run_lab_holdout": _DB, "get_lab_status": _DB, "get_lab_code": _DB,
    "get_research_candidates": _DB, "add_research_family": _DB,
    # tools_activity / tools_halt / tools_goals / tools_docs
    "log_decision": _DB, "get_decisions": _DB, "get_activity_feed": _DB,
    "set_trading_halt": _DB, "get_trading_halt": _DB, "get_goals": _DB,
    "get_instructions_appendix": _DB,
    # tools_telegram / tools_forecast / tools_bracket / tools_regime / tools_market_link / tools_short / tools_trend
    "send_telegram": _TG,
    "get_forecast": _NG, "get_bracket_odds": _NG, "get_regime": _NG, "get_market_link": _NG,
    "get_short_check": _NG, "get_trend_status": _NG, "get_portfolio_risk": _NG,
    # tools_decision_costs (the database) / tools_target_cost (the broker fee presets and a quote)
    "get_decision_costs": _DB, "get_target_cost_check": _PX,
    # tools_earnings_brief: the local model's «prima dei conti» cards, stored in the database
    "get_earnings_brief": _DB,
    # tools_storico: the price history kept in SMTrading's own database
    "get_price_history": _SP, "get_ticks": _SP,
    # tools_storico_dati: the news and data SMTrading kept (the same history node)
    "get_news_europa": _SP,
    "get_news_history": _SP, "get_macro_history": _SP, "get_sentiment_history": _SP, "get_events_history": _SP,
    # tools_umore: the social mood the local model read (SMTrading's database)
    "get_social_mood": _DB,
    # tools_digest: the local model's digests kept by SMTrading (uso 4)
    "get_digest": _DB,
    # tools_documenti: the cards the local model wrote (uso 6), in the database
    "get_document_cards": _DB,
    # tools_datasources: the free public data sources (read only)
    "get_economic_calendar": _DS, "get_company_filings": _DS, "get_macro": _DS,
    "get_sentiment": _DS, "get_news_world": _DS, "get_predictions": _DS,
    # tools_conference_call (uso n. 8): the calls' cards and requests, in SMTrading's own database
    "get_call_summary": _DB, "request_call_summary": _DB,
}

# the option tools (tools_options): listed only with the options switch on, so kept apart
# from TOOL_DEST/TOOL_FAMILY (the switched-off catalog, counted on the page)
OPTION_TOOL_DEST: dict[str, str] = {
    "get_option_expirations": _PX, "get_option_chain": _PX,
    "preview_option_order": _ENG, "place_option_order": _ENG,
}

# MCP resources (audited as `resource:<uri>`): URI scheme -> destination
RESOURCE_DEST: dict[str, str] = {"portfolio": _DB, "fees": _DB, "markets": _PX}

# the lens (spec v2 §5): the families an MCP node opens into, in their order on the page
FAMILIES: tuple[dict[str, str], ...] = (
    {"key": "orders", "label": "ordini"},
    {"key": "market", "label": "dati di mercato"},
    {"key": "risk", "label": "rischio e previsioni"},
    {"key": "research", "label": "ricerca"},
    {"key": "decisions", "label": "decisioni e attività"},
    {"key": "messages", "label": "messaggi"},
)
_ORD, _MKT, _RSK, _RES, _DEC, _MSG = (f["key"] for f in FAMILIES)

# MCP tool name -> family (guard: tests/unit/test_flow_families.py)
TOOL_FAMILY: dict[str, str] = {
    # portfolios and orders
    "list_portfolios": _ORD, "get_portfolio": _ORD, "get_positions": _ORD,
    "get_transactions": _ORD, "get_performance": _ORD,
    "check_tradable": _ORD, "preview_order": _ORD, "place_order": _ORD,
    "place_bracket_order": _ORD, "place_oco_order": _ORD, "modify_order": _ORD,
    "cancel_order": _ORD, "cancel_all_orders": _ORD, "close_position": _ORD,
    "close_all_positions": _ORD, "get_order": _ORD, "list_orders": _ORD,
    # market data, news, instruments, watchlists and alerts
    "search_instruments": _MKT, "get_instrument": _MKT, "get_quote": _MKT, "get_bars": _MKT,
    "get_market_status": _MKT, "get_indicators": _MKT, "get_fx_rate": _MKT, "get_news": _MKT,
    "get_fundamentals": _MKT, "get_earnings_calendar": _MKT, "get_earnings_brief": _MKT, "get_dividends": _MKT,
    "screen": _MKT, "get_price_history": _MKT, "get_ticks": _MKT, "get_news_history": _MKT, "get_news_europa": _MKT,
    "get_macro_history": _MKT, "get_sentiment_history": _MKT, "get_events_history": _MKT, "get_economic_calendar": _MKT, "get_company_filings": _MKT,
    "get_digest": _MKT,
    "get_document_cards": _MKT,
    "get_macro": _MKT, "get_sentiment": _MKT, "get_news_world": _MKT,
    "get_predictions": _MKT, "get_social_mood": _MKT, "get_call_summary": _MKT, "request_call_summary": _MKT,
    "get_active_signals": _MKT, "get_triggered_alerts": _MKT, "list_watchlists": _MKT,
    "create_watchlist": _MKT, "add_to_watchlist": _MKT, "remove_from_watchlist": _MKT,
    "delete_watchlist": _MKT, "create_alert": _MKT, "list_alerts": _MKT, "delete_alert": _MKT,
    # risk limits, the trading halt, Sestante's risk range
    "get_risk_limits": _RSK, "set_trading_halt": _RSK, "get_trading_halt": _RSK,
    "get_forecast": _RSK, "get_bracket_odds": _RSK, "get_regime": _RSK, "get_market_link": _RSK,
    "get_short_check": _RSK, "get_trend_status": _RSK, "get_target_cost_check": _RSK,
    "get_portfolio_risk": _RSK,
    # backtests and research
    "run_backtest": _RES, "get_backtest": _RES, "list_backtests": _RES,
    "run_walk_forward": _RES, "run_param_sweep": _RES, "run_portfolio_backtest": _RES,
    "run_backtest_batch": _RES,
    "get_research": _RES, "list_research": _RES,
    "run_lab_backtest": _RES, "run_lab_holdout": _RES, "get_lab_status": _RES, "get_lab_code": _RES,
    "get_research_candidates": _RES, "add_research_family": _RES,
    # decisions, activity, goals, the instructions appendix
    "log_decision": _DEC, "get_decisions": _DEC, "get_activity_feed": _DEC,
    "get_goals": _DEC, "get_instructions_appendix": _DEC, "get_decision_costs": _DEC,
    # messages
    "send_telegram": _MSG,
}

# MCP resources: URI scheme -> family
RESOURCE_FAMILY: dict[str, str] = {"portfolio": _ORD, "fees": _ORD, "markets": _MKT}

# the market-data router's providers (`marketdata.registry.PROVIDERS`) -> display name
# (guard: tests/unit/test_flow_families.py)
PRICE_SOURCE_LABELS: dict[str, str] = {
    "alpaca": "Alpaca", "kraken": "Kraken", "yahoo": "Yahoo", "etoro": "eToro",
    "binance": "Binance", "finnhub": "Finnhub", "twelvedata": "Twelve Data",
    "coingecko": "CoinGecko", "revolutx": "Revolut X", "frankfurter": "Frankfurter (cambi)",
    "rssnews": "Notizie RSS", "alpaca_options": "Alpaca opzioni",
}

# the free data sources (`smtrading.datasources.DATA_SOURCES`) -> display name, all behind
# the «Fonti dati» node (guard: tests/unit/test_flow_map.py)
DATA_SOURCE_LABELS: dict[str, str] = {
    "forexfactory": "ForexFactory", "sec_edgar": "SEC EDGAR", "fred": "FRED", "ecb": "BCE",
    "eurostat": "Eurostat", "feargreed": "alternative.me", "finra": "FINRA", "cftc": "CFTC",
    "cboe": "Cboe", "gdelt": "GDELT", "kalshi": "Kalshi", "polymarket": "Polymarket",
    "local_llm": "Modello locale", "social_bluesky": "Bluesky (social)", "social_reddit": "Reddit (social)",
}

# the providers with a real-time stream (a `stream` of their own): the «Prezzi» node's description
STREAMING_PROVIDERS = tuple(sorted((n for n, cls in PROVIDERS.items() if "stream" in vars(cls)),
                                   key=lambda n: PRICE_SOURCE_LABELS.get(n, n).casefold()))

# the connectors' own nodes: `conn:<name>` around their hub
CONNECTOR_PREFIX = "conn:"
CONNECTOR_HUBS = frozenset({_PX, _DS, _GPU})
# the connectors with a hub of their own (not «Prezzi» nor «Fonti dati»)
OWN_HUB: dict[str, str] = {"local_llm": _GPU}
# what a market-data provider gives (marketdata.types.Capability), in plain Italian
CAPABILITY_IT: dict[str, str] = {
    "quote": "prezzi", "bars": "barre", "stream": "prezzi in diretta", "news": "notizie",
    "fundamentals": "fondamentali", "calendar": "calendario", "fx": "cambi",
    "search": "ricerca titoli", "screener": "filtro titoli",
}
# what a call gave, on the pulse (`marketdata.served`: a capability, or a data source's read)
SERVED_IT: dict[str, str] = {**CAPABILITY_IT, "stream": "flusso", "read": "lettura",
                          "spark": "andamenti", "chart": "grafico"}  # the portal's Yahoo calls
_CAPABILITY_ORDER = tuple(CAPABILITY_IT)

BROKER_LABELS: dict[str, str] = {
    "alpaca_paper": "Alpaca (prova)",
    "alpaca_live": "Alpaca reale",
    "etoro_demo": "eToro (demo)",
    "etoro_live": "eToro reale",
    "t212_demo": "Trading 212 (demo)",
    "t212_live": "Trading 212 reale",
}

STATIC_NODES: dict[str, dict] = {
    "pc": {"label": "Paperclip", "kind": "agent", "column": 1,
           "description": "Orchestratore: sveglia gli agenti, task e sessioni"},
    "portal": {"label": "Portale", "kind": "core", "column": 1,
               "description": "Le azioni delle persone nel portale: ordini, impostazioni, "
                              "portafogli, comandi alla TV, messaggi di prova; legge la posta e la "
                              "guida del Sestante"},
    "sorv": {"label": "Sorveglianza", "kind": "core", "column": 2,
             "description": "I controlli automatici di SMTrading: sentinella, allarmi, "
                            "avvisi sugli obiettivi e sulle protezioni, riepiloghi, backup, "
                            "controllo di Paperclip e degli invii al Sestante; scrivono su "
                            "Telegram e aprono compiti agli agenti"},
    "mcp": {"label": "MCP SMTrading", "kind": "core", "column": 2,
            "description": f"La porta degli agenti: {len(TOOL_DEST)} strumenti, "
                           "ogni chiamata registrata"},
    "rules": {"label": "Regole automatiche", "kind": "core", "column": 2,
              "description": "Scalping: entra ed esce da solo in meno di 1 s"},
    "twins": {"label": "Gemelli senza agenti", "kind": "core", "column": 2,
              "description": "Ogni giorno di borsa, dopo la chiusura, applicano da soli le "
                             "strategie approvate dal CEO ai portafogli gemelli, sul "
                             "broker simulato; la sera mandano il riepilogo su Telegram"},
    "ricerca": {"label": "Ricerca notturna", "kind": "core", "column": 2,
                "description": "Ogni notte prova da sola migliaia di varianti delle strategie (contenitore "
                               "«ricerca», sulle candele giornaliere dello storico e con le commissioni dei "
                               "portafogli) e scrive le candidate nel database; le candidate migliori girano "
                               "sui portafogli di prova nascosti come i gemelli (ordini dal motore, broker "
                               "simulato); al mattino il rapporto della notte su Telegram"},
    # owner 12/12 (smtrading.lab.prove): the Laboratorio's trials, run by the rules, no agent
    "prove": {"label": "Prove del Laboratorio", "kind": "core", "column": 2,
              "description": "Ogni strategia sperimentale ha un portafoglio nascosto di 4.000 €: ogni giorno "
                             "di borsa, dopo la notte, SMTrading ne esegue da solo i segnali notturni sul "
                             "broker simulato, con le regole delle prove sullo storico; nessun agente vi opera"},
    "wake": {"label": "Sveglia in giornata", "kind": "core", "column": 2,
             "description": "A ogni barra chiusa dei portafogli in giornata ricalcola i "
                            "segnali delle strategie approvate; allo scatto apre un compito "
                            "al Portfolio Manager (senza agente: un messaggio Telegram)"},
    "regista": {"label": "Regista della scheda", "kind": "core", "column": 2,
                "description": "La coda unica davanti alla scheda grafica del PC di casa: ogni richiesta al "
                               "modello locale aspetta qui il suo turno, così il modello si cambia solo quando "
                               "conviene. Prima le notizie gravi, poi le altre; in fondo i lavori che possono "
                               "aspettare. Lavori: " + ", ".join(dict.fromkeys(
                                   lav.etichetta for k, lav in LAVORI.items() if k != ALTRO))
                               + "; il banco di prova dei modelli tiene la scheda tutta per sé"},
    "ng": {"label": "Sestante", "kind": "ng", "column": 3,
           "description": "Sulla VPN. Gli strumenti di rischio degli agenti ("
                          + ", ".join(sorted(n for n, d in TOOL_DEST.items() if d == _NG))
                          + ") e i file che SMTrading gli manda: di notte decisioni, ordini, "
                          "esecuzioni e portafoglio, le barre al minuto del Nasdaq-100, lo "
                          "storico dei prezzi (se acceso) e la raccolta dei dati di mercato "
                          "(se accesa). Il portale legge da qui la posta fra le sessioni Claude e "
                          "la guida degli strumenti"},
    "eng": {"label": "Motore ordini", "kind": "core", "column": 3,
            "description": "Controlli di rischio, prenotazione cassa, ordini e protezioni"},
    "db": {"label": "Database", "kind": "db", "column": 3,
           "description": "Portafogli, ordini, decisioni, registro attività e il catalogo degli "
                          "strumenti (circa 4.900, controllato una volta al mese sulla liquidità)"},
    "sp": {"label": "Storico prezzi", "kind": "db", "column": 3,
           "description": "I prezzi ricevuti e le candele al minuto e giornaliere, conservati nel database: "
                          "il router legge da qui le candele chiuse, gli agenti lo storico (get_price_history, "
                          "get_ticks); di notte il recupero del passato (giornaliere di tutto il catalogo, "
                          "a gruppi dove il fornitore lo permette; il minuto solo per i simboli seguiti) e, "
                          "se acceso, l'invio al Sestante. Dal 04/12 anche notizie, dati macro e tassi, "
                          "sentiment, mercati di previsione e calendari letti dalle fonti (get_news_history, "
                          "get_macro_history, get_sentiment_history, get_events_history). Dal 09/12 l'istantanea "
                          "notturna per il Laboratorio: i fondamentali delle azioni USA ed europee e, se "
                          "accesa, le risposte di Sestante per i 300 titoli USA più scambiati. Le candele e i "
                          "prezzi ricevuti restano fuori dal backup notturno: ne fa una copia a parte il "
                          "backup, una volta al mese"},
    "gabbia": {"label": "Gabbia del Laboratorio", "kind": "core", "column": 3,
               "description": "Il contenitore chiuso, senza rete, dove gira il codice delle strategie "
                              "dello Sperimentatore: legge i dati dallo storico dei prezzi, esegue le "
                              "prove sullo storico e, ogni sera dopo la chiusura, i segnali delle "
                              "strategie del Laboratorio; risultati e segnali vanno nel database, da cui le "
                              "prove del Laboratorio li eseguono"},
    "px": {"label": "Prezzi", "kind": "data", "column": 3,
           "description": "Il router dei dati di mercato: flussi in tempo reale ("
                          + ", ".join(PRICE_SOURCE_LABELS.get(n, n) for n in STREAMING_PROVIDERS)
                          + ") e richieste ai fornitori; ogni fornitore è un satellite"},
    "ds": {"label": "Fonti dati", "kind": "data", "column": 3,
           "description": "Fonti pubbliche gratuite, in sola lettura e in cache: calendario "
                          "economico (ForexFactory), documenti delle società USA (SEC EDGAR), "
                          "dati economici USA (FRED), dell'area euro (BCE) e dei paesi europei "
                          "(Eurostat), sentiment delle cripto (alternative.me), vendite allo "
                          "scoperto USA (FINRA), posizioni sui futures (CFTC), storico del VIX "
                          "(Cboe), notizie mondiali con tono (GDELT), mercati di previsione "
                          "(Kalshi, Polymarket), post pubblici dei social per l'umore dei titoli "
                          "(Bluesky (social), Reddit (social); spenti finché Matteo non li accende)"},
    "gpu": {"label": "Modello locale (GPU)", "kind": "core", "column": 3,
            "description": "Un modello linguistico sulla scheda grafica del PC di casa (llama-swap), acceso solo "
                           "quando lavora: ogni 15 minuti legge le notizie nuove dello storico e le classifica "
                           "(tipo, direzione, importanza, gravità); una notizia grave su un titolo dei conti reali "
                           "va su Telegram; di notte, se acceso, classifica le notizie passate. Le classificazioni "
                           "restano nello storico e il Laboratorio le legge (notizie_classificate). Si accende e "
                           "si spegne dalla pagina «Elaborazioni GPU». Ogni richiesta passa dal Regista della scheda. "
                           "Gli altri lavori sulla scheda: traduce le notizie delle fonti europee, legge i documenti "
                           "delle società, le conference call e i post dei social (umore), prepara la scheda «prima dei "
                           "conti», i riassunti per gli agenti e il podcast; le schede vanno nel database, i messaggi "
                           "su Telegram"},
    "sync": {"label": "BrokerSync", "kind": "core", "column": 4,
             "description": "Invia ai broker, legge esecuzioni, riconcilia; controlla i movimenti di soldi "
                            "sui conti reali (avviso su Telegram) e, a ogni lettura del conto eToro, tiene il "
                            "«prezzo eToro» delle posizioni, usato solo per mostrarne il valore nel portale"},
    "sim": {"label": "Simulato", "kind": "broker", "column": 4,
            "description": "Esecuzioni simulate dal motore"},
    "tg": {"label": "Telegram", "kind": "tg", "column": 4,
           "description": "Avvisi, riepiloghi, domande al titolare"},
    "tv": {"label": "Schermo TV", "kind": "tv", "column": 4,
           "description": "Le schermate di SMTrading sulle smart TV degli utenti, aperte "
                          "con il link di visualizzazione"},
}

# what each known agent role does (by agent name, case and spaces ignored)
AGENT_DESCRIPTIONS: dict[str, str] = {
    "ceo": "Approva strategie e allocazioni, guida il piano verso l'obiettivo",
    "portfolio manager": "Decide entrate e uscite, invia gli ordini",
    "risk manager": "Controlla limiti, stop e rischio di ogni ordine",
    "quant researcher": "Cerca e prova strategie sullo storico",
    "market analyst": "Analizza mercati, indicatori e livelli",
    "execution supervisor": "Verifica esecuzioni, stop e obiettivi attivi",
    "news analyst": "Legge le notizie, mette in pausa prima degli eventi",
    "performance auditor": "Confronta risultati reali e backtest",
    "notifier": "Manda i messaggi su Telegram",
    "sperimentatore": "Scrive e prova strategie in codice; le prove nel Laboratorio le conduce SMTrading",
}
AGENT_DEFAULT_DESCRIPTION = "Agente"


# the links between static nodes, in their forward direction (plus agent -> pc and
# sync -> broker for each agent and broker node)
STATIC_LINKS: tuple[tuple[str, str], ...] = (
    ("pc", "mcp"),
    *(("mcp", d) for d in DESTS if d != "mcp"),
    ("eng", "sync"), ("eng", "sim"), ("px", "rules"), ("rules", "eng"),
    # system messages on Telegram, by the node that sends them (telegram.outbox.ORIGINS)
    ("eng", "tg"), ("sorv", "tg"), ("sync", "tg"), ("rules", "tg"), ("portal", "tg"),
    ("sorv", "pc"),  # a task SMTrading opens for an agent (goal alerts, protections)
    ("pc", "db"),  # what the Paperclip reader keeps: costs, runs, routines
    ("sorv", "eng"),  # the system's own orders: the day close and the plan close
    # the portal's actions: orders, settings, a screen sent to a TV
    ("portal", "eng"), ("portal", "db"), ("portal", "tv"),
    # the «Posta di Sestante» on the «Sestante» page: the mailbox and the guide read from Sestante (smtrading.neurograph.posta)
    ("portal", "ng"),
    ("db", "ng"),  # the nightly files: decisions, orders, fills, portfolio (smtrading.neurograph)
    ("px", "ng"),  # the minute bars of the Nasdaq-100 and the market data collection (raccolta)
    ("db", "tv"),  # the TV screens read from the database (campaign, orders, health, the river)
    ("px", "tv"),  # the TV «Mercati di oggi»: indices, followed titles, sector map
    # the twins without agents (smtrading.twins): approved strategies and daily bars in,
    # next-session orders out to the engine (then Motore → Simulato)
    ("db", "twins"), ("px", "twins"), ("twins", "eng"),
    ("twins", "tg"),  # their evening recap on Telegram (smtrading.twins.recap)
    # the day wake (smtrading.intraday.wake): strategies and closed bars in, a task to the
    # Portfolio Manager (travelling pc|wake backwards) or a Telegram message out
    ("px", "wake"), ("pc", "wake"), ("wake", "tg"),
    # the price history (smtrading.storico): every price and bar the router receives is written to it, and the
    # router reads the closed bars back; at night its «storico» files go to Sestante (when on)
    ("px", "sp"), ("sp", "ng"),
    # the kept data (smtrading.storico.dati): what the free data sources answered (macro, sentiment, predictions,
    # GDELT's news, the calendars) written to the same history
    ("ds", "sp"),
    # the catalog's monthly liquidity check (smtrading.instruments.liquidity): providers' volumes in, thin
    # instruments switched off in the catalog
    ("px", "db"),
    # the Laboratorio's cage (smtrading.lab): the data of a run or of a night read from the price history,
    # the code run in the cage, the signals and the run's result written to the database
    ("sp", "gabbia"), ("gabbia", "db"),
    # the Laboratorio's trials (smtrading.lab.prove_job, owner 12/12): the nightly signals from the database and the
    # closed bars in, next-open orders of the hidden trial portfolios out to the engine (then Motore → Simulato)
    ("db", "prove"), ("px", "prove"), ("prove", "eng"),
    # the local model on the home PC's GPU (smtrading.newsllm): the news read from the history, the classifications
    # written back to it (the link travelled backwards; the lab reads them through sp → gabbia), the news sentinel's
    # alerts on Telegram (origin `gpu`)
    ("sp", "gpu"), ("gpu", "tg"),
    # the «Regista della scheda» (smtrading.newsllm.regista): every GPU job's input reaches the queue, its turn the card,
    # its result the Database (cards, digests) or the history (sp|gpu, backwards); the Laboratorio's messages
    ("sp", "regista"), ("ds", "regista"), ("px", "regista"), ("db", "regista"), ("regista", "gpu"), ("gpu", "db"),
    ("gabbia", "tg"),
    # «Ricerca notturna» (smtrading.ricerca): daily bars and fee schedule in (its results written back on db|ricerca),
    # the closed bars of its test portfolios, their orders through the engine (→ Simulato), the morning report
    ("sp", "ricerca"), ("db", "ricerca"), ("px", "ricerca"), ("ricerca", "eng"), ("ricerca", "tg"),
)


def agent_pair(a: str, b: str) -> list[str]:
    """The agent ↔ agent link of two agents (an exchange in Paperclip: a task, a comment,
    a handoff), in its forward direction: the smaller key first."""
    return sorted([a, b])


def _forward(a: str, b: str) -> bool:
    if a.startswith("agent:") and b.startswith("agent:"):
        return a < b
    return ((a.startswith("agent:") and b == "pc") or (a == "sync" and b.startswith("broker:"))
            or (a.startswith(CONNECTOR_PREFIX) and b in CONNECTOR_HUBS)
            or (a, b) in STATIC_LINKS)


def link_key(a: str, b: str) -> str:
    """The key "a|b" of the link a hop travels, in the link's forward direction (a return
    hop MCP -> Paperclip travels the link "pc|mcp")."""
    return f"{b}|{a}" if not _forward(a, b) and _forward(b, a) else f"{a}|{b}"


def agent_key(agent_id) -> str:
    return f"agent:{agent_id}"


def broker_key(kind: str) -> str:
    return f"broker:{kind}"


def broker_label(kind: str) -> str:
    return BROKER_LABELS.get(kind, kind)


def connector_key(name: str) -> str:
    return f"{CONNECTOR_PREFIX}{name}"


def connector_hub(name: str) -> str:
    """The hub a connector serves: its own (OWN_HUB: the local model's «Modello locale (GPU)»), «Fonti dati» for a
    free data source, else «Prezzi»."""
    if name in OWN_HUB:
        return OWN_HUB[name]
    return _DS if name in DATA_SOURCE_LABELS or name in DATA_SOURCES else _PX


def connector_label(name: str) -> str:
    return DATA_SOURCE_LABELS.get(name) or price_source_label(name)


def connector_description(name: str) -> str:
    """What a connector gives, in plain Italian (a data source: its own description)."""
    src = DATA_SOURCES.get(name)
    if src is not None:
        return src.description or "Fonte di dati pubblica"
    cls = PROVIDERS.get(name)
    caps = {str(c) for c in getattr(cls, "capabilities", ())}
    gives = [CAPABILITY_IT[c] for c in _CAPABILITY_ORDER if c in caps]
    return "Dà " + ", ".join(gives) if gives else "Fonte di dati di mercato"


def served_label(what: str) -> str:
    return SERVED_IT.get(what, what)


OPTION_TOOL_FAMILY: dict[str, str] = {
    "get_option_expirations": _MKT, "get_option_chain": _MKT,
    "preview_option_order": _ORD, "place_option_order": _ORD,
}


def destination(method: str) -> str:
    """Where an audited MCP method goes: a tool by TOOL_DEST, a resource by its URI scheme,
    anything unknown ends at the MCP."""
    if method.startswith("resource:"):
        return RESOURCE_DEST.get(method.removeprefix("resource:").split("://", 1)[0], "mcp")
    return TOOL_DEST.get(method) or OPTION_TOOL_DEST.get(method, "mcp")


def family(method: str) -> str | None:
    """The lens family of an audited MCP method (None: unknown)."""
    if method.startswith("resource:"):
        return RESOURCE_FAMILY.get(method.removeprefix("resource:").split("://", 1)[0])
    return TOOL_FAMILY.get(method) or OPTION_TOOL_FAMILY.get(method)


def price_source_label(name: str) -> str:
    return PRICE_SOURCE_LABELS.get(name, name)


def families() -> list[dict]:
    """[{key, label, tools: [tool, ...]}] in page order, tools in catalog order."""
    return [{**f, "tools": [t for t, k in TOOL_FAMILY.items() if k == f["key"]]}
            for f in FAMILIES]


US_MARKET = "NYSE"
_SESSION_LOOKBACK_DAYS = 15


def last_session(now: datetime) -> dict | None:
    """{from, to} (UTC) of the last completed regular US equities session before `now`
    (NYSE calendar, holidays and early closes applied): the replay preset «ultima seduta
    USA»."""
    day = local_date(US_MARKET, now)
    for _ in range(_SESSION_LOOKBACK_DAYS):
        try:
            s = session_on(US_MARKET, day)
        except ValueError:  # outside the calendar's range: no preset, never a failed map
            return None
        if s is not None and s[1] <= now:
            return {"from": s[0], "to": s[1]}
        day -= timedelta(days=1)
    return None


def _agent_description(name: str) -> str:
    return AGENT_DESCRIPTIONS.get(" ".join(name.split()).casefold(), AGENT_DEFAULT_DESCRIPTION)


async def connector_nodes(session: AsyncSession) -> list[dict]:
    """One node per enabled connector SMTrading knows (a market-data provider or a free
    data source), around its hub, by hub then name: {key, label, kind "conn", column (the
    hub's), hub, description}."""
    names = (await session.scalars(select(Connector.name).where(Connector.enabled.is_(True)))).all()
    known = [n for n in names if n in PROVIDERS or n in DATA_SOURCES]
    known.sort(key=lambda n: (connector_hub(n), connector_label(n).casefold()))
    return [{"key": connector_key(n), "label": connector_label(n), "kind": "conn",
             "column": STATIC_NODES[connector_hub(n)]["column"], "hub": connector_hub(n),
             "description": connector_description(n)} for n in known]


async def flow_map(session: AsyncSession, *,
                   agent_links: list[list[str]] | None = None) -> dict:
    """{nodes: [{key, label, kind, column, description}], links: [[a, b], ...], families:
    [{key, label, tools}], price_sources: [{key, label}]}: every node (the connectors'
    with their `hub`) and every pair that
    an event can produce (forward direction), the lens families and the price sources,
    last_session: {from, to} | null (the «ultima seduta USA» preset).

    `agent_links`: the agent ↔ agent pairs that exchanged in Paperclip lately
    (`flow.exchanges`, read by the route): only the pairs that really talked, both agents
    with a node."""
    agents = (await session.execute(select(Agent.id, Agent.name).order_by(Agent.name))).all()
    kinds = sorted((await session.scalars(select(BrokerLink.kind).distinct())).all())

    nodes = [{"key": agent_key(a.id), "label": a.name, "kind": "agent", "column": 0,
              "description": _agent_description(a.name)} for a in agents]
    nodes += [{"key": k, **n} for k, n in STATIC_NODES.items()]
    nodes += [{"key": broker_key(k), "label": broker_label(k), "kind": "broker", "column": 5,
               "description": f"Collegamento broker: {broker_label(k)}"} for k in kinds]

    links = [[agent_key(a.id), "pc"] for a in agents]
    links += [list(p) for p in STATIC_LINKS]
    links += [["sync", broker_key(k)] for k in kinds]
    keys = {n["key"] for n in nodes}
    pairs = {tuple(agent_pair(a, b)) for a, b in agent_links or ()
             if a != b and a in keys and b in keys}
    links += [list(p) for p in sorted(pairs)]
    conns = await connector_nodes(session)
    nodes += conns
    links += [[n["key"], n["hub"]] for n in conns]
    return {"nodes": nodes, "links": links, "families": families(),
            "last_session": last_session(datetime.now(UTC)),
            "price_sources": [{"key": k, "label": v} for k, v in PRICE_SOURCE_LABELS.items()]}
