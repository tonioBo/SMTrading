"""Regression guard: the MCP tool catalog changes only on purpose. The agents' sessions hold
the catalog they saw, so during a live campaign no tool may appear, vanish or change
description/schema by accident. Update FROZEN_FINGERPRINT only on purpose, with a release
that accepts the stale-catalog handling (see `smtrading.paperclip.sessions`).

30/11/2026: changed on purpose for the agents' day trading (owner decision of 28/11):
`day_trade` on preview_order, place_order and place_bracket_order, `day_trading` in
get_risk_limits.

01/12/2026: changed on purpose for the free data sources, phase 1 (owner decision of 30/11,
spec 2026-12-01-smtrading-nuove-fonti-dati-design): get_economic_calendar,
get_company_filings, get_macro (read only).

01/12/2026: changed on purpose for intraday strategy research: `close_at_session_end` on
run_backtest, run_walk_forward, run_param_sweep and run_portfolio_backtest (positions
closed before the session end, as SMTrading does live for intraday portfolios).

01/12/2026: changed on purpose for the free data sources, phases 2 and 3 (same spec):
get_sentiment and get_news_world (read only), get_macro's euro part with Eurostat.

02/12/2026: changed on purpose for the prediction markets (owner decision of 02/12):
get_predictions (read only, Kalshi and Polymarket).

02/12/2026: changed on purpose for the price history (owner decision of 02/12, spec
2026-12-02-smtrading-storico-prezzi-design): get_price_history and get_ticks (read only).

02/12/2026: changed on purpose for «Catalogo più grande» (owner decision of 02/12): the new European markets
(Amsterdam, Brussels, Lisbon, Dublin, Madrid, SIX, Stockholm, Copenhagen, Helsinki, Oslo, Vienna) in the
descriptions of search_instruments, get_instrument and get_market_status (no tool or schema changed).

03/12/2026: changed on purpose: get_sentiment and get_news_world given to the Market Analyst
(its briefing in §C24 needs them; the 03/12 morning briefing reported them missing).

Branch legame-mercato (asked by Luca on 01/12/2026, to be merged only with the owners' yes): get_market_link, from
Sestante (read only).

Branch legame-mercato, 02/12/2026 (asked by Luca, to be merged only with the owners' yes): get_short_check and
get_trend_status (from Sestante, read only), get_bracket_odds' optional cost_bp, get_decision_costs and
get_target_cost_check (read only, never blocking).

02/12/2026: changed on purpose for the agents' tools (owner decision of 02/12): the tools
per role are part of the fingerprint (`mcp.roles`), run_backtest_batch (Quant), list_orders
without portfolio_id and the "open" status, get_indicators' tolerant forms, 100 symbols and
risk-budget sizing in run_portfolio_backtest.

03/12/2026: merged together; Luca's five tools get their roles in `mcp.roles` (and get_predictions for MA, RM
and PM, as its instructions say).

03/12/2026: «Neurograph» is now «Sestante» in the tool descriptions (owner decision 02/12); names and schemas
unchanged.

03/12/2026: changed on purpose: place_order and place_bracket_order describe DUPLICATE_PROPOSAL (an
agent's second entry for the same proposal is refused, after the GIO incident of 03/12).

03/12/2026: changed on purpose: no cap on day trades any more (owner decision of 03/12). get_risk_limits'
day_trading loses max_day_trades_5d, available and frees_on (used_5d stays, as information); place_order,
place_bracket_order and preview_order no longer mention DAY_TRADE_LIMIT; schemas unchanged. Same day, owner's
widened decision (no limits on the agents' activity): the descriptions of run_backtest, the research tools,
get_quote, get_instrument, send_telegram, the watchlist and alert tools lose their caps.

04/12/2026: changed on purpose for the «storico dei dati» (owner decision of 04/12, addendum to spec
2026-12-02-smtrading-storico-prezzi-design): get_news_history, get_macro_history, get_sentiment_history and
get_events_history (read only, from SMTrading's database), with their roles in `mcp.roles`.

05/12/2026: changed on purpose for «Segnali per gli agenti» (owner decision of 04-05/12): get_active_signals
(read only, the cached «Segnali» computation) for the PM, RM, CEO and Market Analyst.

05/12/2026: changed on purpose for Sestante (Luca's request of 05/12, «modifica anche SMTrading per usarlo»):
get_portfolio_risk (read only, from Sestante: the whole portfolio's daily VaR/ES and each position's share of the
risk) for the PM and RM; get_forecast describes measured_coverage (Sestante's live coverage of its 80 % range).
05/12/2026 sera: run_backtest lists the ten new strategy types (bollinger, keltner, macd_cross, volume_breakout,
stochastic, ibs, down_streak, high_52w, supertrend, turn_of_month) and sma_filter on every type.

05/12/2026: changed on purpose for the lab tools (spec 2026-12-05-strategie-sperimentali): run_lab_backtest,
run_lab_holdout, get_lab_status and get_lab_code, and the Sperimentatore's role («experimenter») in `mcp.roles`
(get_lab_status also to the CEO, RM and PM; get_lab_code to the CEO).
05/12/2026 notte: get_lab_status describes `development` and `holdout` (the last development run and the
hold-out run in short, for the CEO who cannot read them with get_backtest); schema unchanged.
05/12/2026 notte (Task 9b, owner decision): run_lab_backtest describes the `data` the code gets, with bars_1m
and ticks read one symbol at a time; schema unchanged.
06/12/2026 (final review fix I-8): run_lab_holdout describes that it needs a completed development run of the
same code and that a final run failed for a reason not of the code can be asked again; schema unchanged.
06/12/2026 (fix/signals-wait-cap, owner decision): get_active_signals describes `computing` (a cold cache
answered within ~8 s, under the about 10 s Paperclip limit; call again in about a minute); schema unchanged.
08/12/2026 (plan 2026-12-08-lab-universo-storico, Task 4): run_lab_backtest describes the nightly snapshot's sets
fundamentals_daily (with its provider column) and sestante; schema unchanged.
09/12/2026 (owner decision of 09/12 22:30, the agents read the local model's news classifications): get_news and
get_news_history take `solo_gravi` and describe `classificazione`; get_news_world describes it.
10/12/2026 (spec 2026-12-10-notizie-ripasso-arricchito, owner decision of 10/12): get_news, get_news_history and
get_news_world describe riassunto, titoli, fatto_id and n_fonti (one item per fact); get_news_history's `symbol`
also finds a secondary title; schemas unchanged.
11/12/2026 (uso 5 «Fonti europee», feat/uso5-fonti-europee, owner decision of 11/12): get_news_europa (read only)
for the News Analyst, PM, RM and Market Analyst; recomputed on integrazione/usi-4-9 over the 10/12 ripasso.
11/12/2026 (owner decision of 11/12): get_news_europa also to the CEO and the Quant Researcher (read only).
11/12/2026: changed on purpose for «umore dei social» (uso 9 of the 16 GB card, approved by the owner on 11/12):
get_social_mood (read only, SMTrading's database: the social mood the local model read) for the PM, RM, Market
Analyst and News Analyst; recomputed on integrazione/usi-4-9.
11/12/2026 (uso 4 of the 16 GB card, branch feat/uso4-riassunti-agenti): new tool get_digest (the local model's
digests of the news, read only) for PM, RM, Market Analyst and News Analyst; its default set (held, open
proposals, watchlists, at most 60); recomputed on integrazione/usi-4-9.
11/12/2026 (uso 6, spec 2026-12-11-documenti-societari-design, branch feat/uso6-documenti-societari): get_document_cards
(read only, the official documents read in full by the local model) for the PM, RM, Market Analyst and News Analyst;
recomputed on integrazione/usi-4-9.
11/12/2026 (use n. 7 of the 16 GB card, approved by the owner on 11/12, branch feat/uso7-prima-dei-conti):
get_earnings_brief (read only, the local model's «prima dei conti» cards) for the PM, RM, Market Analyst and News
Analyst; recomputed on integrazione/usi-4-9.
11/12/2026 (uso n. 8 of the 16 GB card, branch feat/uso8-conference-call, built off): get_call_summary (read only,
the results calls' cards) and request_call_summary (queues a call; FORBIDDEN until the owner switches the agents'
requests on), with their roles in `mcp.roles`; recomputed on integrazione/usi-4-9.
11/12/2026 (use n. 7, owner decisions of 11/12, branch feat/uso7-decisioni): get_earnings_brief's description says
the cards also cover the agents' watchlists, lists `liste` and that positions and stops are computed at the call for
the agent's own portfolios only; schema unchanged.
11/12/2026 (owner decision of 11/12, branch fix/obiettivi-flussi): get_goals's description lists flows_eur, change_eur
and capital_eur and says pct, target_eur and gap_eur are net of the period's deposits and withdrawals; schema
unchanged.
12/12/2026 (the «Ricerca notturna», spec 2026-12-12-ricerca-notturna-design approved by the owner, branch
feat/ricerca-notturna): get_research_candidates (read only: candidates, nights, «non funziona» list) for the CEO and
the Sperimentatore; add_research_family (a family for the next nights, writes only the Ricerca's table) for the
Sperimentatore; Italian descriptions (after the final review: `oos_parametri` and the second-period note).
12/12/2026 (the Laboratorio's trials, spec 2026-12-12-lab-portafogli-per-strategia approved by the owner, branch
feat/lab-portafogli): get_lab_status's description lists `trial` (the hidden portfolio where SMTrading runs a
sperimentale strategy, the criteria measured there).
12/12/2026 (owner decisions of 12/12 23:20 and 23:40, branch feat/ricerca-si-proprietario): the descriptions of
get_research_candidates and get_lab_status say that real accounts need the owner's yes in the portal, with a maximum
amount (`consenso`); schemas unchanged.
13/12/2026 (branch unione-1312): get_research_candidates says that `oos` is the out-of-sample result and that
`oos_parametri` was chosen on the whole history; schema unchanged.
15/12/2026 (branch feat/etoro-frazioni): check_tradable's description lists min_order_usd and says that an EU
instrument with fractional true takes quantities in hundredths on that portfolio; schema unchanged.
16/12/2026 (E20, owner 15-16/12, branch feat/giri-semplici): new read-only tool get_snapshot (the
PM's, RM's and ES's single reads in one call, with `giro`, why SMTrading woke the agent).
16/12/2026 (the five pieces of information approved by the owner 15-16/12, branch feat/informazioni-1612):
get_central_banks, get_insider_trades and get_company_links (read only) for the PM, RM, Market Analyst and News
Analyst, get_central_banks also for the CEO and the Quant Researcher; get_economic_calendar describes `esito`;
get_news and get_news_history describe `non_confermata` / `motivo_voce`; schemas of the old tools unchanged.
16/12/2026 (release branch rilascio-giri-info-1612): the two changes above together (get_snapshot and the three
informazioni tools); fingerprint recomputed on the merged catalog, then again after merging main 73773154
(etoro-frazioni's check_tradable description)."""

from smtrading.mcp.catalog import catalog_fingerprint
from smtrading.mcp.server import build_mcp

FROZEN_FINGERPRINT = "ed03f3a810b18a21864a43209205f8873bb1b75b04bc63b1903dae3ac8ccea3e"


async def test_tool_catalog_changes_only_on_purpose():
    assert await catalog_fingerprint(build_mcp()) == FROZEN_FINGERPRINT, (
        "il catalogo MCP è cambiato: aggiornare FROZEN_FINGERPRINT solo di proposito")
