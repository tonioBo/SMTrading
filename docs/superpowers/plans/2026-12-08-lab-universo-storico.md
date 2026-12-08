# Laboratorio: universo con i dati di allora e più storico — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Lab strategies choose their stocks with a rule computed by SMTrading from the data of the time (with hidden names in the cage and, later, delisted stocks), and the lab gets more history: a nightly snapshot from today (Yahoo fundamentals, Sestante answers), point-in-time SEC EDGAR fundamentals since 2009, fear indexes since 1986/1990, news since 2015.

**Architecture:** Everything stays inside the existing lab (`backend/src/smtrading/lab/` on the worker side, `lab/cage/smt_lab/` in the cage, the job-folder protocol of plan 05/12). New data lives in new tables (or the existing `sentiment_points` / `news_items`), each row with the time SMTrading could have known it; `lab/data.py` turns that into `known_at`, and the cage cuts on it as today. Collectors are worker jobs modelled on `storico/dati_jobs.py` (Redis «last run» per step, night window, resumable progress table). The universe rule is a new declaration field; the universe file is one more light set cut by the cage like the others.

**Tech Stack:** Python 3.12, SQLAlchemy async, Alembic, pandas + pyarrow, httpx, the market-data router, React/TypeScript (portal page «Sperimentatore»).

**Spec:** `docs/superpowers/specs/2026-12-08-lab-universo-storico-design.md` — read the section «Decisioni (08/12)» first: it overrides the rest. Background: `docs/superpowers/specs/2026-12-05-strategie-sperimentali-design.md` (§13) and `docs/superpowers/plans/2026-12-05-strategie-sperimentali.md` (job folder protocol, cage layout).

## Global Constraints

- US stocks only for the lab universe rules and for the new collectors (decision 5); the code keeps a `MARKETS = ("US",)` constant per collector so adding EU is one line.
- Rule universes: `from_date` ≥ `2016-01-04` (`RULE_MIN_START`); the union of the universe over the period ≤ 300 symbols (`MAX_RULE_SYMBOLS`); `n` 1–100 per rebalance. Fixed lists keep the 50-symbol cap.
- A fixed list carries the warning «titoli scelti a mano: può contenere il senno di poi» on every result (MCP and portal) and never counts for promotion.
- «Dati giovani»: a declared set whose first row is later than `today − 365 − 3×365 days` makes the strategy not promotable, warning «dati con meno di 3 anni prima della prova finale: la prova si vede ma non conta per la promozione». The test is run on the data actually in the database, so it lifts by itself when the history is long enough.
- Every new row has a collection/publication time; `known_at` rules (UTC): Yahoo snapshot = `collected_at`; Sestante = `answered_at`; EDGAR fact = filing day + 1 day 00:00; CFTC = report day (Tuesday) + 4 days 00:00; other sentiment = day + 1 (unchanged); historical news = `published_at`; universe row = rebalance day 00:00.
- Sestante: never called by the snapshot job until the setting `lab_snapshot.sestante_on` is true (off by default; switched on by a person after Sestante's answer and Matteo's yes). At most 300 symbols × 3 tools a night, one call at a time, ≥ 1 s apart, only in the window 23:45–05:00 Europe/Rome, every call with `sestante_headers()` and `neurograph_caller()` as the tools do.
- EDGAR: User-Agent = `settings.sec_user_agent` (generic project name, never a person's name or email), ≤ 10 requests/s (`sec_edgar.MIN_INTERVAL_S`); history from the bulk `companyfacts.zip` (one request) plus `submissions.zip` (one request).
- Yahoo: only through the market-data router (its cache, quota and rate limits), ≤ 1 request every 1.5 s from collectors. Alpaca: ≤ 100 requests/min from collectors (half the 200/min limit; the storico backfill shares it).
- GDELT: one request every 5 s and its 429 cooldown (as `datasources/gdelt.py`). CNN Fear & Greed: only after the terms check in Task 13 says yes.
- Historical Alpaca/Benzinga news (`provider = "alpaca_storico"`) is never sent to Sestante's storico until Matteo decides (license).
- Hidden names (A2) apply to codes created after this plan's deploy (`declaration.nomi_coperti = true` set by `parse_declaration` for new codes); frozen codes keep running as they are.
- Italian in everything users and agents read; «Sestante», never «Neurograph», on Telegram and in agent docs.
- Every change of an MCP tool signature or docstring updates `FROZEN_FINGERPRINT` (`backend/tests/unit/test_mcp_catalog_frozen.py`), `flow/map.py`, `docs/paperclip-agents/11-sperimentatore.md` and the README in the same commit.
- Each task on its own branch from `main`, merged after review; no deploy in this plan (deploy is a person's decision, agents idle).
- Tests: `cd backend && uv run pytest -q <paths>` (integration tests need the test Postgres of `tests/conftest.py`); cage: `cd lab/cage && uv run pytest -q tests`; portal: `cd web && npx vitest run <file>`.

## Review Focus

1. A price-based rule on split-adjusted bars: NVDA's 2016 adjusted close is about 1 $, so «prezzo > 5 $» on adjusted prices drops it with hindsight → price rules use raw prices from the splits table (Task 14); until it exists the rule `prezzo_min` is refused. (Task 15 test `test_price_min_uses_raw_price_not_adjusted`.)
2. A reused ticker (BBBY, FB, MON) or a renamed company (SQ and XYZ) puts two companies in one series or one company in two → the company boundary (gap > 10 days) cuts the series, the old company gets a suffixed symbol, duplicates of a rename are dropped. (Task 21 tests `test_reused_ticker_is_split_at_gap`, `test_rename_duplicate_is_dropped`.)
3. A symbol that leaves the rule universe while held → sold at the rebalance; a `buy` for a symbol outside the universe that day → ignored, never an error that kills the whole backtest. (Task 8 tests.)
4. CFTC positions dated Tuesday but published Friday → `known_at` Saturday, so a cut on Wednesday–Friday does not see them. (Task 12 test `test_cftc_known_after_friday_publication`.)
5. Sestante off, unreachable, or answering 401/5xx in the night → the snapshot row is written with `status = "errore"` and the message, the night goes on with the next symbol, no retry storm, and a stopped Sestante never blocks the Yahoo snapshot. (Task 3 tests `test_sestante_off_makes_no_call`, `test_sestante_error_is_stored_and_night_continues`.)

---

## Phase 1 — Nightly snapshot (first: every day lost is history lost)

### Task 1: Snapshot tables (≈ ½ day)

**Files:**
- Create: `backend/src/smtrading/lab/snapshot_models.py`, `backend/migrations/versions/0067_lab_snapshots.py`
- Test: `backend/tests/integration/test_lab_snapshot_tables.py`

**Interfaces:**
- Produces `FundamentalsSnapshot` (`fundamentals_snapshots`): PK (`day` Date, `symbol` String(64)); `provider` String(16), `collected_at` timestamptz, `market_cap`, `pe`, `eps`, `dividend_yield`, `high_52w`, `low_52w` Numeric nullable, `currency` String(16), `extra` JSONB.
- Produces `SestanteSnapshot` (`sestante_snapshots`): PK (`day`, `symbol`, `tool` String(16) ∈ `forecast|regime|trend`); `asked_at`, `answered_at` timestamptz (null on error), `status` String(8) ∈ `ok|errore`, `message` Text, `answer` JSONB (the tool's English result as `to_jsonable`).
- Produces `SnapshotSet` (`lab_snapshot_sets`): PK (`month` String(7) `YYYY-MM`, `symbol`); `rank` Integer, `dollar_volume` Numeric — the fixed 300 of a month.
- Index `ix_sestante_snapshots_symbol_day (symbol, day)`, `ix_fundamentals_snapshots_symbol_day (symbol, day)`.

- [ ] **Step 1: Write the failing test** `test_tables_exist_and_upsert_by_key`: insert a row in each table, insert again with the same key and `ON CONFLICT DO UPDATE`, count = 1; `status` outside `ok|errore` raises (check constraint `ck_sestante_snapshots_status`).
- [ ] **Step 2: Run** `uv run pytest -q tests/integration/test_lab_snapshot_tables.py` → FAIL (relation does not exist).
- [ ] **Step 3: Implement** models (imported in the models registry like `lab/models.py`) and migration `0067` (down_revision `0066`).
- [ ] **Step 4: Run** the test and `uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head` → PASS.
- [ ] **Step 5: Commit** `feat(lab): tables of the nightly snapshot (fundamentals, Sestante answers, the 300 of the month)`.

### Task 2: Nightly Yahoo fundamentals snapshot (≈ 1 day)

**Files:**
- Create: `backend/src/smtrading/lab/snapshot.py`
- Modify: `backend/src/smtrading/worker/main.py` (supervise «lab istantanea», gated like the others)
- Test: `backend/tests/unit/test_lab_snapshot.py`

**Interfaces:**
- Consumes: `router.get_fundamentals(symbol) -> Fundamentals` (`marketdata/router.py:1219`), `run_job_once` / `job_done` (`jobs/runs.py`), `job_tick`.
- Produces: `class LabSnapshotJob(sessionmaker, router, redis, *, clock, settings)` with `async tick() -> dict | None`; job name `JOB = "lab.snapshot"`, key per step `f"{day}:fondamentali"` / `f"{day}:sestante"`; constants `START_AT = time(23, 45)`, `END_AT = time(5, 0)` (Rome), `YAHOO_GAP_S = 1.5`, `MARKETS = ("US",)`.
- Produces: `async snapshot_fundamentals(sm, router, day: date, now: Callable[[], datetime]) -> dict[str, int]` → `{"ok": n, "errore": m}`; symbols = active `stock` instruments with `market` in MARKETS; resumable (symbols already in `fundamentals_snapshots` for `day` are skipped); `day` = the Rome date at START_AT (the trading day just closed); one row per symbol, `collected_at` = time of the answer, `provider` from `Fundamentals.extra.get("provider")` or `"router"`.

- [ ] **Step 1: Write the failing tests** (fake router, fake clock):

```python
async def test_writes_one_row_per_us_stock_with_collected_at(): ...  # 3 US stocks + 1 EU + 1 crypto -> 3 rows
async def test_resumes_without_asking_twice(): ...                   # 2 rows already there -> router asked once
async def test_provider_error_skips_symbol_and_counts_it(): ...      # SMTError on one -> {"ok": 2, "errore": 1}
async def test_runs_only_in_window_and_once_per_day(): ...           # 23:30 nothing; 23:50 runs; second tick same day nothing
```

- [ ] **Step 2: Run** `uv run pytest -q tests/unit/test_lab_snapshot.py` → FAIL (module missing).
- [ ] **Step 3: Implement** with `asyncio.sleep(YAHOO_GAP_S)` between router calls that were not cache hits (router call time > 50 ms), stop at END_AT (resumes next night for the same `day` only if `day` is yesterday; older days are abandoned, the count is logged).
- [ ] **Step 4: Run** tests → PASS; `uv run pytest -q tests/unit/test_worker*.py` → PASS.
- [ ] **Step 5: Commit** `feat(lab): nightly snapshot of the Yahoo fundamentals of US stocks`.

### Task 3: Nightly Sestante snapshot, off by default (≈ 1½ days)

**Files:**
- Modify: `backend/src/smtrading/lab/snapshot.py`
- Modify: `backend/src/smtrading/mcp/tools_trend.py` (extract `trend_from_bars(session, sym, bars) -> dict` used by the tool and the job, like `forecast_from_bars`)
- Modify: the settings store used by `neurograph/indirizzo.py` for the switch `lab_snapshot.sestante_on` (bool, default false) and the portal page «Sestante» (`web/src/pages/NeurographLab.tsx`, one toggle with the text «Istantanea notturna per il laboratorio: 300 titoli × 3 strumenti»)
- Test: `backend/tests/unit/test_lab_snapshot_sestante.py`, `web/src/pages/NeurographLab.test.tsx` (toggle)

**Interfaces:**
- Consumes: `forecast_from_bars(session, sym, Timeframe.d1, 5, bars)`, `regime_from_bars(session, sym, Timeframe.d1, 5, bars)`, `trend_from_bars(session, sym, bars)`; `storico.store.read_bars` for bars (600 daily bars from our own history, no provider call).
- Produces: `async month_set(session, month: str) -> list[str]` — the 300 US stocks with the highest mean `close × volume` over the 60 trading days before the month's first day, computed once per month and stored in `lab_snapshot_sets` (never recomputed for a month already stored).
- Produces: `async snapshot_sestante(sm, day, now) -> dict[str, int]`; constants `SESTANTE_N = 300`, `TOOLS = ("forecast", "regime", "trend")`, `SESTANTE_GAP_S = 1.0`, `MAX_ERRORS_IN_ROW = 20` (then the night stops: Sestante is down).

- [ ] **Step 1: Write the failing tests**

```python
async def test_sestante_off_makes_no_call(): ...                         # switch false -> 0 HTTP calls, 0 rows
async def test_month_set_is_top_dollar_volume_and_frozen(): ...          # 305 symbols seeded -> 300 by mean close*volume; second call same month reads the table
async def test_three_tools_per_symbol_with_answered_at(): ...            # respx: /rischio /regime /tendenza -> 3 rows status ok, answered_at set
async def test_sestante_error_is_stored_and_night_continues(): ...       # /regime 503 on one symbol -> row errore with message, next symbol asked
async def test_stops_after_twenty_errors_in_a_row(): ...                 # all 503 -> 20 calls, then stop, dict says "fermato"
async def test_resume_skips_rows_already_written(): ...
```

- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement**; the Yahoo step and the Sestante step are independent steps of `tick()` (one failing never blocks the other).
- [ ] **Step 4: Run** the tests plus `tests/unit/test_mcp_neurograph_short_trend.py` (trend tool unchanged) → PASS; `npx vitest run src/pages/NeurographLab.test.tsx` → PASS.
- [ ] **Step 5: Commit** `feat(lab): nightly Sestante snapshot of 300 US stocks (forecast, regime, trend), off until switched on`.

### Task 4: Lab sets `fondamentali_giornalieri` and `sestante` (≈ 1 day)

**Files:**
- Modify: `backend/src/smtrading/lab/declaration.py` (`SETS` += `"fundamentals_daily"`, `"sestante"`), `backend/src/smtrading/lab/data.py` (`_LIGHT_WHERE` + queries), `lab/cage/smt_lab/data.py` (`LIGHT`, `SETS`), `backend/src/smtrading/mcp/tools_lab.py` (docstring), `docs/paperclip-agents/11-sperimentatore.md`, `backend/tests/unit/test_mcp_catalog_frozen.py` (fingerprint), `backend/src/smtrading/flow/map.py`
- Test: `backend/tests/integration/test_lab_job_data.py` (extend), `lab/cage/tests/test_cage.py` (extend)

**Interfaces:**
- `data.fundamentals_daily`: DataFrame `symbol, day, market_cap, pe, eps, dividend_yield, high_52w, low_52w, currency, known_at` (`known_at = collected_at`).
- `data.sestante`: DataFrame `symbol, day, tool, status, answer (JSON text), known_at` (`known_at = answered_at`; error rows are not given).

- [ ] **Step 1: Write the failing tests** `test_fundamentals_daily_known_at_is_collected_at`, `test_sestante_rows_known_at_answer_and_no_errors` (worker side) and `test_cut_hides_snapshot_collected_after_cutoff` (cage side: a row collected at 2026-12-09T00:10Z is not seen with cutoff 2026-12-08).
- [ ] **Step 2: Run** → FAIL (`sets: ['sestante'] non esistono`).
- [ ] **Step 3: Implement**; both sets counted in `count_rows` under `MAX_LIGHT_ROWS`.
- [ ] **Step 4: Run** the tests, `tests/unit/test_lab_declaration.py tests/unit/test_mcp_catalog_frozen.py` → PASS (fingerprint updated).
- [ ] **Step 5: Commit** `feat(lab): the nightly snapshot as lab sets (fundamentals_daily, sestante)`.

## Phase 2 — Universe chosen with the data of the time (A1 + A2)

### Task 5: Declaration of a universe rule (≈ ½ day)

**Files:**
- Modify: `backend/src/smtrading/lab/declaration.py`, `backend/src/smtrading/mcp/tools_lab.py` (`run_lab_backtest` gets `universe_rule: dict | None = None`; `universe` becomes optional, exactly one of the two), docs/fingerprint/flow map as in Global Constraints
- Test: `backend/tests/unit/test_lab_declaration.py`, `backend/tests/unit/test_mcp_lab_tools.py`

**Interfaces:**
- Produces: `@dataclass(frozen=True) class UniverseRule: rule: str ("piu_scambiati" | "piu_grandi" | "prezzo_min"), market: str ("US"), n: int (1–100), window_days: int (20–250, default 60), rebalance: str ("annuale" | "trimestrale" | "mensile"), min_price: Decimal | None (only with prezzo_min, 1–1000)`; `Declaration.universe_rule: UniverseRule | None`; `Declaration.nomi_coperti: bool` (true for every declaration parsed from the MCP tool from now on; absent in stored ones → false); `Declaration.fixed_list` property = `universe_rule is None`.
- JSON shape accepted (Italian keys, as in the spec): `{"regola": "piu_scambiati", "mercato": "US", "n": 50, "finestra_giorni": 60, "ribilancio": "annuale"}`; `as_json()` writes the same keys.
- `piu_grandi` is refused until Task 17 (`"regola piu_grandi: arriva con i fondamentali EDGAR"`), `prezzo_min` until Task 15.
- `RULE_MIN_START = date(2016, 1, 4)`; `lab_period`-time check in `tools_lab`: a rule with `from_date` earlier → `INVALID_ORDER` field `from_date`, «con un universo a regola le prove partono dal 04/01/2016: prima mancano i titoli che non ci sono più».

- [ ] **Step 1: Write the failing tests**

```python
def test_rule_parsed_with_defaults(): ...            # {"regola":"piu_scambiati","n":50} -> window 60, rebalance annuale, market US
def test_exactly_one_of_universe_and_rule(): ...      # both -> INVALID_ORDER field universe; none -> same
def test_rule_bounds_and_unknown_keys(): ...          # n 0 / 101, finestra 10, ribilancio "settimanale", key "foo" -> INVALID_ORDER field universe_rule
def test_rule_before_2016_refused(): ...              # tool with from_date 2012-01-02 -> field from_date
def test_new_declarations_have_hidden_names(): ...    # parsed from the tool -> nomi_coperti True; stored dict without it -> False
```

- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `tests/unit/test_lab_declaration.py tests/unit/test_mcp_lab_tools.py tests/unit/test_mcp_catalog_frozen.py` → PASS.
- [ ] **Step 5: Commit** `feat(lab): a strategy may declare a universe rule instead of a list`.

### Task 6: Computing the universe and packaging it (≈ 1½ days)

**Files:**
- Create: `backend/src/smtrading/lab/universe.py`
- Modify: `backend/src/smtrading/lab/data.py` (`build_job_data` takes the symbols from the universe for rule declarations; writes `data/universe.parquet`), `backend/src/smtrading/lab/runner.py` (`Backtest.symbols` = union), `backend/src/smtrading/lab/nightly.py` (nightly universe = membership of the last rebalance ≤ today)
- Test: `backend/tests/unit/test_lab_universe.py`, `backend/tests/integration/test_lab_universe_data.py`

**Interfaces:**
- Produces: `rebalance_days(trading_days: list[date], start: date, end: date, every: str) -> list[date]` — the first trading day ≥ start, then the first trading day of each new year / quarter / month.
- Produces: `async compute_universe(session, rule: UniverseRule, start: date, end: date) -> list[Membership]`, `Membership(day: date, symbol: str, rank: int)`, one row per rebalance day and member. For rebalance day R: candidates = instruments with `asset_class = stock`, `market = rule.market` (active or not: the pool grows with Task 22); score `piu_scambiati` = mean of `close × volume` over the last `window_days` bars with `day < R`; a symbol needs at least `window_days` bars before R; ties broken by symbol; the top `n`.
- Trading days = the days of `SPY`'s bars (a constant `CALENDAR_SYMBOL = "SPY"`).
- Union of all members over the period ≤ `MAX_RULE_SYMBOLS` (300), else `INVALID_ORDER` field `universe_rule` «l'universo cambia troppo: N titoli in tutto, massimo 300; riduci n o ribilancia meno spesso».
- `universe.parquet`: `day, symbol, rank, known_at` with `known_at = R 00:00 UTC`; `request.json` `universe` = the union (sorted).

- [ ] **Step 1: Write the failing tests**

```python
def test_rebalance_days_annual_quarterly_monthly(): ...
async def test_rank_uses_only_bars_before_rebalance_day(): ...   # a symbol whose volume explodes ON day R is not ranked by it
async def test_symbol_without_enough_history_not_eligible(): ...
async def test_union_cap(): ...                                   # n 100 monthly over 5 years with churn -> refused with the count
async def test_universe_file_known_at_rebalance_midnight(): ...
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement** with one SQL per rebalance day (window function over `bars_1d` for the candidates; `DISTINCT ON (symbol, day)` as in `build_job_data`). **Step 4: Run** → PASS, plus `tests/integration/test_lab_job_data.py tests/integration/test_lab_run.py`.
- [ ] **Step 5: Commit** `feat(lab): the universe of a rule, computed by SMTrading with the bars before each rebalance`.

### Task 7: The universe in the cage (≈ ½ day)

**Files:**
- Modify: `lab/cage/smt_lab/data.py` (`LIGHT` += `"universe"`; `Data.universe_on(day) -> list[str]`, `Data.members` DataFrame), `lab/cage/smt_lab/run.py` (unchanged contract: signals per symbol of `data.universe`)
- Test: `lab/cage/tests/test_cage.py`

**Interfaces:**
- `data.universe` stays the full list (union) so `data.days(symbol)` works; `data.universe_on(day)` = members of the last rebalance ≤ day, as known at the cutoff (empty before the first).

- [ ] **Step 1: Write the failing tests** `test_universe_on_follows_rebalances` and `test_cut_hides_future_rebalance` (cutoff before the second rebalance → `universe_on(late_day)` still gives the first membership).
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** `cd lab/cage && uv run pytest -q tests` → PASS.
- [ ] **Step 5: Commit** `feat(lab): the cage cuts the universe file like the data (data.universe_on)`.

### Task 8: The simulator respects the universe (≈ 1 day)

**Files:**
- Create: `backend/src/smtrading/lab/membership.py`
- Modify: `backend/src/smtrading/lab/runner.py` (`_compute_lab`: signals filtered before `run_portfolio_backtest`), `backend/src/smtrading/lab/nightly.py` (a `buy` outside today's membership is not stored; a symbol that left is stored as `sell`)
- Test: `backend/tests/unit/test_lab_membership.py`, `backend/tests/integration/test_lab_run.py` (one rule case)

**Interfaces:**
- Produces: `apply_membership(signals: dict[str, list[str]], days: dict[str, list[date]], members: list[Membership]) -> tuple[dict[str, list[str]], list[str]]` — returns new signals and warnings. On a day when the symbol is not a member: `buy` → `hold` (counted, one warning `fuori_universo:<n>` in total); on the rebalance day where a symbol stops being a member, its signal becomes `sell` (if it is already `sell` or the position is flat, nothing changes: the simulator ignores a sell when flat).

- [ ] **Step 1: Write the failing tests** `test_buy_outside_universe_ignored`, `test_leaving_symbol_sold_on_rebalance`, `test_member_signals_untouched`, `test_warning_counts_ignored_buys`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS with `tests/unit/test_lab_runner.py tests/unit/test_lab_nightly.py`.
- [ ] **Step 5: Commit** `feat(lab): buys outside the universe ignored, symbols that leave it sold at the rebalance`.

### Task 9: Hidden names in the cage (A2) (≈ 1 day)

**Files:**
- Create: `backend/src/smtrading/lab/aliases.py`
- Modify: `backend/src/smtrading/lab/data.py` (rename every `symbol` column, the `symbols` arrays of news, `events.symbol`, `universe.parquet`; drop `instruments.name`), `backend/src/smtrading/lab/runner.py` and `nightly.py` (request `universe` aliased; signals mapped back before `parse_signals`), `docs/paperclip-agents/11-sperimentatore.md` (one paragraph: «nel codice i titoli si chiamano T0001…; il settore e l'industria restano»)
- Test: `backend/tests/unit/test_lab_aliases.py`, `backend/tests/integration/test_lab_job_data.py`

**Interfaces:**
- Produces: `make_aliases(symbols: list[str], seed: str) -> dict[str, str]` (real → `T0001`…, order = a shuffle seeded by `seed`; the job uses `seed = backtest id hex` or `f"{ref}:{day}"` at night, so the same alias never means the same stock across jobs) and `unalias(signals: dict, aliases: dict[str, str]) -> dict` (unknown alias → `INVALID_ORDER` «segnali per simboli fuori dall'universo»).
- Only when `decl.nomi_coperti`; the look-ahead cuts and the «again» run of one job share the job's aliases.
- Known leak (documented, not fixed): headlines in `news.title` can name the company.

- [ ] **Step 1: Write the failing tests**

```python
def test_aliases_are_a_seeded_shuffle_not_alphabetical(): ...
def test_every_symbol_column_is_aliased(tmp_path): ...     # bars_1d, news.symbols, events.symbol, universe, fundamentals_daily, sestante; instruments has no name
def test_signals_mapped_back(): ...
def test_old_declaration_keeps_real_names(): ...
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS, plus `tests/integration/test_lab_run.py tests/integration/test_lab_nightly.py`.
- [ ] **Step 5: Commit** `feat(lab): the cage sees T0001… instead of the names (new codes)`.

### Task 10: What counts for promotion, and where it is shown (≈ 1 day)

**Files:**
- Create: `backend/src/smtrading/lab/promotion.py`
- Modify: `backend/src/smtrading/lab/lifecycle.py` (a CEO decision moving a non-promotable ref to `sperimentale`/`new`/`new_reale` is ignored like `over_cap`, new field `LabState.blocked: list[str]`), `backend/src/smtrading/lab/runner.py` (result `lab.promotable`, `lab.blockers`, warnings), `backend/src/smtrading/mcp/tools_lab.py` (`get_lab_status` shows `promotable`, `blockers`), `web/src/pages/Sperimentatore.tsx` (a yellow box with each blocker's sentence), `docs/paperclip-agents/11-sperimentatore.md`, `docs/paperclip-agents/01-ceo.md` (a blocked LAB ref cannot be promoted: the decision is ignored)
- Test: `backend/tests/unit/test_lab_promotion.py`, `backend/tests/unit/test_lab_lifecycle.py`, `web/src/pages/Sperimentatore.test.tsx`

**Interfaces:**
- Produces: `async first_days(session) -> dict[str, date]` (first day of each set in the database: `bars_1d` 2000-01-03 as fixed floor, `news` min(`published_at`), `sentiment` min(`day`) per source declared, `predictions`, `events`, `fundamentals_daily`, `sestante`, `fundamentals`; cached 1 h in Redis `lab:first_days`).
- Produces: `blockers(decl: Declaration, first: dict[str, date], today: date, created_at: datetime) -> list[str]` with codes `lista_fissa` and `dati_giovani:<set>`; `PROMOTION_RULES_FROM = date of deploy` constant: strategies created before it get only warnings, never blockers (open question in the spec; flip if Matteo decides otherwise).
- Sentences (exact): `lista_fissa` → «titoli scelti a mano: può contenere il senno di poi»; `dati_giovani:<set>` → «<set>: dati con meno di 3 anni prima della prova finale: la prova si vede ma non conta per la promozione»; rule universe without delisted (until Task 22) → warning «senza titoli delistati: risultato un po' ottimista».

- [ ] **Step 1: Write the failing tests**

```python
def test_fixed_list_is_blocked(): ...
def test_young_set_blocked_until_four_years(): ...        # sestante first day 2026-12-09: blocked on 2030-12-08, free on 2030-12-10
def test_old_strategies_only_warned(): ...
def test_ceo_decision_on_blocked_ref_ignored(): ...       # lifecycle: status stays in_prova, blocked lists the codes
```
and in vitest `shows the senno di poi warning for a fixed list`.

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS (+ `tests/unit/test_mcp_catalog_frozen.py` with the new fingerprint).
- [ ] **Step 5: Commit** `feat(lab): fixed lists and young data are shown but never count for promotion`.

## Phase 3 — Fear indexes since 1986/1990

### Task 11: A resumable history backfill for sentiment (≈ 1 day)

**Files:**
- Create: `backend/src/smtrading/storico/sentiment_backfill.py`
- Modify: `backend/src/smtrading/storico/dati_jobs.py` (step `recupero` also takes one sentiment item after the macro ones), `backend/src/smtrading/datasources/cboe.py` (`history() -> list[dict]`: every row of the CSV), `backend/src/smtrading/datasources/cftc.py` (`history(market_id, since: date) -> list[dict]`, Socrata `$where=report_date_as_yyyy_mm_dd >= '…'`, `$order`, `$limit=50000`, paged with `$offset`), `backend/src/smtrading/datasources/feargreed.py` (`history() -> list[dict]` with `limit=0`)
- Test: `backend/tests/unit/test_sentiment_backfill.py`

**Interfaces:**
- Reuses the `macro_backfill` table as progress (`source` = `cboe` | `cftc` | `feargreed`, `item` = series) — no migration.
- Produces: `sentiment_items() -> list[tuple[str, str]]` (`("cboe","VIX")`, one per market of `cftc.MARKETS`, `("feargreed","fear_greed")`); `async sentiment_rows(src, source, item) -> list[Row]` using the existing `dati.vix_rows` / `cftc_rows` / `feargreed_rows` shapes; written with `dati.write_sentiment`.
- Since dates: VIX whole file (1990), CFTC `1986-01-01`, crypto F&G whole (2018).

- [ ] **Step 1: Write the failing tests** `test_vix_history_all_rows_from_1990` (fixture CSV of 3 rows incl. 01/02/1990), `test_cftc_history_pages_until_short_page`, `test_feargreed_history_limit_zero`, `test_items_resume_in_macro_backfill_table`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS with `tests/unit/test_storico_dati.py`.
- [ ] **Step 5: Commit** `feat(storico): history of VIX since 1990, CFTC since 1986 and the crypto Fear & Greed`.

### Task 12: CFTC known when published (≈ ½ day)

**Files:**
- Modify: `backend/src/smtrading/lab/data.py` (`sentiment_known_at(day, source)`: `cftc` → day + 4 days; others day + 1), `docs/paperclip-agents/11-sperimentatore.md` (the rule)
- Test: `backend/tests/unit/test_lab_data.py`

- [ ] **Step 1: Write the failing test** `test_cftc_known_after_friday_publication`: report day Tuesday 2024-03-05 → `known_at` 2024-03-09T00:00Z; VIX 2024-03-05 → 2024-03-06T00:00Z.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement** (`SELECT source, …` already in the query). **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `fix(lab): CFTC positions known from the Saturday after their Friday publication`.

### Task 13: CNN Fear & Greed history — only if its terms allow (≈ ½ day check + 1 day if yes)

**Files (only if allowed):**
- Create: `backend/src/smtrading/datasources/cnn_feargreed.py`
- Modify: `backend/src/smtrading/storico/sentiment_backfill.py` (item `("cnn","fear_greed_cnn")`)
- Test: `backend/tests/unit/test_cnn_feargreed.py`

- [ ] **Step 1: Terms check.** Read CNN's Terms of Use (cnn.com/terms) and any robots/automated-access clause for the data endpoint. Write the finding (allowed / not allowed, with the clause quoted) in the task's PR description and in `~/smtrading-tools/RIPRESA.md`. Not clearly allowed → stop here, mark the task «non fatto: condizioni d'uso» in this plan and tell Matteo; no code.
- [ ] **Step 2 (if allowed): Write the failing test** `test_parses_history_and_dates_points` on a saved fixture of the answer.
- [ ] **Step 3: Run** → FAIL. **Step 4: Implement** (one request per backfill item, cached; never in the live snapshot without a second yes). **Step 5: Run** → PASS.
- [ ] **Step 6: Commit** `feat(storico): CNN Fear & Greed history (terms checked on <date>)`.

## Phase 4 — Point-in-time US fundamentals from SEC EDGAR

### Task 14: Splits table (≈ 1 day)

**Files:**
- Create: `backend/src/smtrading/storico/splits.py`, `backend/migrations/versions/0068_splits.py`
- Modify: `backend/src/smtrading/cli.py` (operator command `smtrading storico-splits [--apply]`)
- Test: `backend/tests/unit/test_splits.py`, `backend/tests/integration/test_splits_table.py`

**Interfaces:**
- Table `splits`: PK (`symbol`, `ex_date`); `ratio` Numeric (new shares per old, 4-for-1 = 4), `source` String(16), `fetched_at`.
- Produces: `async backfill_splits(sm, router, symbols, *, gap_s=1.5)` through the Yahoo provider's split history (`providers/yahoo.py:353`, via the router's calendar capability or the provider directly as `storico/adjust.py` does), resumable.
- Produces: `raw_factor(splits: list[tuple[date, Decimal]], day: date) -> Decimal` = product of ratios with `ex_date > day` (multiply an adjusted price of `day` by it to get the raw price; divide an adjusted volume).
- Produces: `shares_factor(splits, since: date, day: date) -> Decimal` = product of ratios with `since < ex_date ≤ day`.

- [ ] **Step 1: Write the failing tests** `test_raw_factor_nvda_like` (splits 2021-07-20 ×4, 2024-06-10 ×10: factor on 2016-06-01 = 40, on 2024-06-10 = 1), `test_shares_factor_between_dates`, `test_backfill_resumes`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat(storico): the splits of US stocks, to undo the split adjustment where raw prices matter`.

### Task 15: Rule `prezzo_min` on raw prices (≈ ½ day)

**Files:**
- Modify: `backend/src/smtrading/lab/universe.py`, `backend/src/smtrading/lab/declaration.py` (accept `prezzo_min`: base rule `piu_scambiati` plus a raw-close filter on the day before R)
- Test: `backend/tests/unit/test_lab_universe.py`

- [ ] **Step 1: Write the failing test** `test_price_min_uses_raw_price_not_adjusted`: adjusted close 1.2 on the day before R, raw factor 40 → raw 48 → eligible with `min_price` 5; a symbol without split rows and close 3 → not eligible.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat(lab): universe rule with a minimum raw price`.

### Task 16: EDGAR facts by filing date, from the bulk archive (≈ 2 days)

**Files:**
- Create: `backend/src/smtrading/storico/edgar_history.py`, `backend/migrations/versions/0069_edgar_facts.py`
- Modify: `backend/src/smtrading/cli.py` (`smtrading edgar-history [--apply]`: download and load; also a weekly worker step later is out of scope), `backend/src/smtrading/datasources/sec_edgar.py` (constants `BULK_FACTS_URL = "https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip"`, `BULK_SUBMISSIONS_URL = "https://www.sec.gov/Archives/edgar/daily-index/bulkdata/submissions.zip"`)
- Test: `backend/tests/unit/test_edgar_history.py` (small zip fixtures), `backend/tests/integration/test_edgar_facts_table.py`

**Interfaces:**
- Tables: `edgar_companies` PK `cik` Integer; `name`, `tickers` ARRAY(String), `exchanges` ARRAY(String), `former_names` JSONB. `edgar_facts` PK (`cik`, `concept`, `unit`, `period_end`, `period_start` (nullable → use `'0001-01-01'` sentinel), `accn`); `symbol` String(64) nullable, `form`, `fp`, `fy`, `filed` Date, `value` Numeric; index (`symbol`, `filed`).
- Concepts kept (`CONCEPTS`): the existing `FLOW_FACTS` + stock facts of `sec_edgar.py`, plus `dei:EntityCommonStockSharesOutstanding`, `us-gaap:Assets`, `Liabilities`, `StockholdersEquity`, `CashAndCashEquivalentsAtCarryingValue`, `LongTermDebt`, `dei:TradingSymbol` (stored for Task 20).
- Companies kept: every CIK whose ticker (from `submissions.zip` `tickers`) is a US stock in `instruments` (active or not), plus every CIK of `delisted_candidates` (Task 20) when it exists.
- Download: streamed to a temp file under the worker's data folder, one request each, `User-Agent: settings.sec_user_agent`, `Accept-Encoding: gzip`; never a per-company request loop for the history. A 403 → stop with the message «SEC ha rifiutato lo scarico: serve un contatto nel User-Agent (domanda aperta per Matteo)».
- Every filing of a value is a row (restatements are new rows with a later `filed`): no dedup across `accn`.

- [ ] **Step 1: Write the failing tests**

```python
def test_parse_companyfacts_keeps_listed_concepts_only(): ...
def test_restatement_is_a_second_row_with_later_filed(): ...
def test_company_mapped_by_submissions_tickers(): ...
def test_user_agent_is_the_setting_and_never_a_person(): ...   # header equals settings.sec_user_agent; no "@" unless the setting has it
def test_403_stops_with_contact_question(): ...
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement** (parse zip entries one at a time, `ijson` not needed: each company file is small; insert with `COPY`-style batches of 10.000 like `storico/store.py`). **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat(storico): SEC EDGAR facts since 2009 by filing date, from the bulk archives`.

### Task 17: Lab set `fondamentali` and rule `piu_grandi` (≈ 1 day)

**Files:**
- Modify: `backend/src/smtrading/lab/declaration.py` (`SETS` += `"fundamentals"`; rule `piu_grandi` allowed), `backend/src/smtrading/lab/data.py`, `backend/src/smtrading/lab/universe.py`, `lab/cage/smt_lab/data.py`, MCP docstring/agent doc/fingerprint/flow map
- Test: `backend/tests/unit/test_lab_universe.py`, `backend/tests/integration/test_lab_job_data.py`, `lab/cage/tests/test_cage.py`

**Interfaces:**
- `data.fundamentals`: `symbol, concept, unit, period_start, period_end, fp, form, filed, value, known_at` (`known_at = filed + 1 day 00:00 UTC`).
- Produces: `market_cap_at(shares: list[tuple[date period_end, date filed, Decimal]], splits, adj_close: Decimal, day: date) -> Decimal | None` = latest `EntityCommonStockSharesOutstanding` with `filed + 1 ≤ day` × `shares_factor(splits, period_end, day)` × `adj_close × raw_factor(splits, day)`; none filed yet → None (not eligible for `piu_grandi`).
- `piu_grandi` ranks by `market_cap_at` on the trading day before R.

- [ ] **Step 1: Write the failing tests** `test_fact_known_day_after_filing`, `test_market_cap_across_a_split` (shares 1.000 reported 2021-05-01, split ×4 on 2021-07-20, adj close 50 with raw factor 1 on 2021-08-02 → 4.000 × 50), `test_piu_grandi_ignores_unfiled_companies`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat(lab): EDGAR fundamentals as a lab set, and the universe of the largest companies of the time`.

## Phase 5 — News since 2015

### Task 18: Alpaca/Benzinga headlines since 2015 (≈ 1½ days)

**Files:**
- Create: `backend/src/smtrading/storico/news_history.py`, `backend/migrations/versions/0070_news_backfill.py` (progress table `news_backfill`: PK `month` `YYYY-MM`, `status`, `rows`, `page_token`, `updated_at`)
- Modify: `backend/src/smtrading/marketdata/providers/alpaca.py` (`get_news_page(start, end, page_token) -> tuple[list[NewsItem], str | None]`: no symbol filter, `limit=50`, `sort=asc`, `include_content=false`), `backend/src/smtrading/storico/dati_jobs.py` (night step), `backend/src/smtrading/storico/neurograph.py` (exclude `provider = 'alpaca_storico'` from the news sent to Sestante)
- Test: `backend/tests/unit/test_news_history.py`, `backend/tests/unit/test_storico_neurograph.py` (exclusion)

**Interfaces:**
- One month at a time from `2015-01` to last month, resumable by `page_token`; ≤ 100 requests/min (`ALPACA_PER_MIN = 100`), only in the night window `NIGHT_FROM..NIGHT_TO`; rows via `dati.news_rows_of_items("alpaca_storico", items)` + `dati.write_news` (symbols canonical through `instruments.provider_symbols`, unknown symbols kept as given in upper case).
- Only headline, link, source, time, symbols (never `summary` or content).

- [ ] **Step 1: Write the failing tests** `test_month_paged_until_no_token`, `test_resume_from_saved_token`, `test_rate_is_at_most_100_per_minute` (fake clock), `test_no_summary_stored`, `test_storico_export_skips_alpaca_storico`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS with `tests/unit/test_storico_dati.py`.
- [ ] **Step 5: Commit** `feat(storico): Alpaca/Benzinga headlines since 2015 (kept in SMTrading, not sent to Sestante)`.

### Task 19: GDELT tone history — only if the API serves past dates (≈ ½ day probe + 1 day if yes)

**Files (if yes):** `backend/src/smtrading/storico/gdelt_history.py`; Test: `backend/tests/unit/test_gdelt_history.py`

- [ ] **Step 1: Probe** (one request, through the connector so its 5 s gate and cooldown hold): `timelinetone` for `WORLD_QUERY` with `STARTDATETIME=20150301000000&ENDDATETIME=20150331235959`. Points dated March 2015 → yes; an error, empty, or only the last 3 months → no: write the finding in the plan and `RIPRESA.md`, stop (the raw GKG files are terabytes: out of scope).
- [ ] **Step 2 (if yes): Write the failing test** `test_monthly_tone_written_as_daily_points` (fixture answer → one `sentiment_points` row per day, series `tono:<query>`, `source = "gdelt"`).
- [ ] **Step 3: Run** → FAIL. **Step 4: Implement** as a sentiment backfill item per month (Task 11's table), one request per month, the gate's spacing. **Step 5: Run** → PASS.
- [ ] **Step 6: Commit** `feat(storico): GDELT tone of the world economy since 2015`.

## Phase 6 — Delisted US stocks from Alpaca (from the probe of 08/12)

Facts from the probe: Alpaca serves full daily SIP bars from 2016 until delisting (one request per symbol); its inactive list (19.132 entries, 2.104 simple symbols on main exchanges) misses SIVB, FRC, BBBY, LNKD, YHOO; bars are per symbol, not per company (reused tickers BBBY, FB, MON, VXX mix companies; renames SQ/XYZ duplicate history); no delisting date, reason or CUSIP. About 1.400 delisted with ≥ 100.000 $/day, ~1,9 M bars, 10–40 minutes at 100 requests/min. Total 4–6 days.

### Task 20: The list of delisted candidates (≈ 1½ days)

**Files:**
- Create: `backend/src/smtrading/storico/delisted.py`, `backend/migrations/versions/0071_delisted.py`
- Test: `backend/tests/unit/test_delisted_list.py`

**Interfaces:**
- Table `delisted_candidates`: PK `ticker` + `last_seen` (Date, nullable until bars are read); `cik` Integer nullable, `name`, `sources` ARRAY (`alpaca_inactive` | `edgar_form25` | `sp500_changes`), `reason` (`acquisita` | `fallita` | `altro` | null), `reason_source` (the form/accn), `status` (`nuovo` | `scaricato` | `scartato`), `note`.
- Sources: (1) Alpaca `GET /v2/assets?status=inactive&asset_class=us_equity`, simple symbols (`^[A-Z]{1,5}$`) on NYSE/NASDAQ/ARCA/AMEX/BATS; (2) EDGAR quarterly `form.idx` since 2016Q1 for forms `25`, `25-NSE` (one request per quarter, 40 in all), ticker of the CIK from `edgar_companies.tickers` or the latest `dei:TradingSymbol` fact (Task 16); (3) the «changes» table of Wikipedia's «List of S&P 500 companies» (removed tickers since 2016; CC BY-SA, cited in the module docstring).
- Reason: EDGAR 8-K item `1.03` or Form 15 without merger → `fallita`; forms `S-4`, `DEFM14A`, `SC TO-T`, 8-K item `2.01` within 12 months before the last bar → `acquisita`; else `altro`.

- [ ] **Step 1: Write the failing tests**

```python
def test_union_of_sources_finds_the_probe_misses(): ...   # fixtures: SIVB, FRC, BBBY, LNKD, YHOO present via edgar_form25 / sp500_changes
def test_non_simple_symbols_dropped(): ...                # "BRK.A", "ABC.WS", "XYZ/U" dropped
def test_reason_from_filings(): ...                       # 1.03 -> fallita; S-4 -> acquisita; nothing -> altro
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat(storico): the list of delisted US stocks since 2016 (Alpaca, EDGAR Form 25, S&P 500 changes)`.

### Task 21: Delisted instruments and their bars, one company per series (≈ 2 days)

**Files:**
- Modify: `backend/src/smtrading/storico/delisted.py`, `backend/src/smtrading/instruments/models.py` (+ `delisted_on` Date nullable, `alpaca_only` Boolean default false; migration in `0071`), `backend/src/smtrading/marketdata/router.py` (an `alpaca_only` instrument is served only by Alpaca), `backend/src/smtrading/storico/backfill.py` and `storico/adjust.py` (skip `alpaca_only` / inactive in second pass, seam repair and evening refresh)
- Modify: `backend/src/smtrading/cli.py` (`smtrading storico-delisted [--apply]`)
- Test: `backend/tests/unit/test_delisted_bars.py`, `backend/tests/integration/test_delisted_instruments.py`, `backend/tests/unit/test_storico_backfill*.py` (exclusion)

**Interfaces:**
- Produces: `split_companies(bars: list[Bar], gap_days: int = 10) -> list[list[Bar]]` (a gap of more than 10 calendar days without bars = another company).
- Produces: `delisted_symbol(ticker: str, last_day: date, taken: set[str]) -> str` = `ticker` if free in `instruments`, else `f"{ticker}~{last_day.year}"` (then `~{year}b`…); `provider_symbols = {"alpaca": ticker}`, `active = false`, `alpaca_only = true`, `delisted_on = last bar day`, `market = "US"`, `asset_class = stock`, `source` as the catalog's import source.
- For a ticker that is also an active symbol today: the series part before the gap is the old company (suffixed); the part after belongs to the active one and is discarded here.
- Rename duplicates: a candidate whose bars over its last 250 days equal (close within 0.1 %) an active symbol's on the same days is `scartato` with note «stessa società di <symbol> (cambio di nome)».
- ≤ 100 requests/min, one request per ticker, `start = 2016-01-04`, adjustment split.

- [ ] **Step 1: Write the failing tests**

```python
def test_reused_ticker_is_split_at_gap(): ...              # MON-like: bars to 2018-06, gap, bars from 2023 -> old part MON~2018, new part discarded
def test_rename_duplicate_is_dropped(): ...                # SQ-like candidate equal to active XYZ -> scartato
def test_delisted_never_asked_to_yahoo(): ...              # router with alpaca_only instrument -> yahoo provider not called
def test_backfill_and_seam_repair_skip_delisted(): ...
def test_suffix_when_symbol_taken(): ...
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS, then the full storico suites `tests/unit/test_storico*.py tests/integration/test_storico*.py`.
- [ ] **Step 5: Commit** `feat(storico): delisted US stocks since 2016 from Alpaca, one company per series`.

### Task 22: Delisted stocks in the rule universe and the delisting return (≈ 1 day)

**Files:**
- Modify: `backend/src/smtrading/lab/universe.py` (candidates include `active = false` stocks while `day < delisted_on`), `backend/src/smtrading/lab/membership.py` (a member whose last bar comes before the next rebalance is sold at its last bar), `backend/src/smtrading/lab/runner.py` (delisting return), `backend/src/smtrading/lab/promotion.py` (warning «senza titoli delistati» only when the period starts before the earliest `delisted_on` coverage, i.e. never from 2016 once Task 21 ran), agent doc
- Test: `backend/tests/unit/test_lab_membership.py`, `backend/tests/unit/test_lab_universe.py`

**Interfaces:**
- Produces: `delisting_exit(last_close: Decimal, reason: str | None) -> Decimal` = `last_close` for `acquisita`, `last_close × (1 − DELIST_LOSS)` otherwise, `DELIST_LOSS = Decimal("0.30")` (open question in the spec; one constant). The simulator gets a synthetic final bar on the next trading day with open = close = `delisting_exit` and a `sell` on the last real bar.
- A delisted symbol is never a member on or after `delisted_on`.

- [ ] **Step 1: Write the failing tests** `test_delisted_symbol_eligible_before_its_end_only`, `test_position_exits_at_delisting_value_bankrupt` (last close 10, fallita → exit 7), `test_acquired_exits_at_last_close`, `test_survivor_warning_gone_with_delisted`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS with `tests/integration/test_lab_run.py`.
- [ ] **Step 5: Commit** `feat(lab): rule universes include delisted stocks, with their delisting value`.

---

## Sizes and order

| # | Task | Size |
|---|---|---|
| 1 | Snapshot tables | ½ d |
| 2 | Yahoo fundamentals snapshot | 1 d |
| 3 | Sestante snapshot (off until yes) | 1½ d |
| 4 | Lab sets fundamentals_daily, sestante | 1 d |
| 5 | Universe rule declaration | ½ d |
| 6 | Universe computation and file | 1½ d |
| 7 | Universe in the cage | ½ d |
| 8 | Simulator respects the universe | 1 d |
| 9 | Hidden names (A2) | 1 d |
| 10 | Promotion: fixed list, young data | 1 d |
| 11 | Sentiment history (VIX, CFTC, crypto F&G) | 1 d |
| 12 | CFTC known_at fix | ½ d |
| 13 | CNN F&G (terms-gated) | ½ d (+1 d) |
| 14 | Splits table | 1 d |
| 15 | Rule prezzo_min | ½ d |
| 16 | EDGAR facts by filing date | 2 d |
| 17 | Lab set fundamentals, rule piu_grandi | 1 d |
| 18 | Alpaca headlines since 2015 | 1½ d |
| 19 | GDELT tone history (probe-gated) | ½ d (+1 d) |
| 20 | Delisted list | 1½ d |
| 21 | Delisted instruments and bars | 2 d |
| 22 | Delisted in the universe, delisting return | 1 d |

Total ≈ 23–25 agent days. Tasks 1–3 first (the Yahoo snapshot starts collecting as soon as Task 2 is deployed; Sestante only after its answer). Task 12 is independent and small: it can go any time.
