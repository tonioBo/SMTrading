# Strategie sperimentali (Sperimentatore, Laboratorio, Python in gabbia) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A new agent writes long-only daily strategies in Python; SMTrading runs the code only inside an isolated container, rejects look-ahead, simulates it with the existing engine, trades the approved ones only in a 20.000 «Laboratorio» portfolio, and measures the promotion criteria to «new».

**Architecture:** New package `backend/src/smtrading/lab/` (worker side: data packaging, job files, checks, criteria, nightly job, MCP tools, API) and a separate tiny package `lab/cage/` (the container: `smt_lab`, its own image, `network_mode: none`). They talk only through a shared job folder (volume `lab_jobs`). Precomputed signals enter `backtest/engine.py` and `backtest/portfolio.py` through one new optional argument. Strategy lifecycle reuses the CEO's `strategy` decisions with new statuses.

**Tech Stack:** Python 3.12, SQLAlchemy async, Alembic, FastAPI, MCP server of SMTrading, pandas + numpy + pyarrow (cage and worker), Docker Compose, React/TypeScript (Vite, vitest).

**Spec:** `docs/superpowers/specs/2026-12-05-strategie-sperimentali-design.md` (read §13 first: the decisions after review). Recon notes with exact line numbers: `/home/matteo/smtrading-tools/recon-backtest.md`, `recon-roles.md`, `recon-portale.md`.

## Global Constraints

- Long only; signal at the day's close, execution at the next open with the portfolio's slippage and fees (same as the 16 types).
- The agent's code never runs in api/worker/scalper/backup: only in the `laboratorio` container (`network_mode: none`, read-only root, user uid 10001, no env secrets, only the `lab_jobs` volume).
- Per execution in the cage: CPU 300 s, address space 2 GiB, 64 processes, files 200 MiB, wall clock 600 s; whole lab job (all cutoffs) 1800 s.
- Data per job at most 15 million rows in total and 500 MiB of Parquet; above → `INVALID_ORDER` «dati troppo grandi» with the counts.
- Look-ahead check: at least 12 cutoffs and at least one per calendar year of the period, seeded by the code's SHA-256 (reproducible); signals on every day ≤ cutoff must be identical; plus a second full run that must be identical (determinism).
- Hold-out: development runs never receive data after `today − 365 days`; the hold-out run happens once per frozen code (SHA-256).
- Laboratorio: name «Laboratorio», code `LAB`, 20.000 EUR, simulated broker, `in_totals = false`, profile «Moderato», never linkable to a broker; at most 5 strategies `sperimentale` at once, 4.000 each; backtests of lab code use `initial_cash` 4000.
- Promotion criteria (all): ≥ 20 trading days since `sperimentale`; ≥ 10 closed trades; net P/L > 0 after costs; max drawdown ≤ 10 % of 4.000 from the peak; live mean P/L per trade ≥ 0.5 × hold-out mean per trade (judged only with ≥ 10 trades). Stale: 60 trading days without meeting them → flag to the CEO.
- Real accounts: a `new` strategy may go on a portfolio linked to a real account only after 20 more trading days without night failures and with the criteria still met on test portfolios (status `new_reale`, CEO).
- Night failure: no new entries from that strategy that day; positions keep their protections; Telegram + area; 2 trading days without signals → flag to the CEO.
- Agent sizes: the instructions every run loads stay within `test_agent_docs_appendix.py` budgets; long rules go in `10-appendice.md`.
- Italian in everything users and agents read; on Telegram «Sestante», never «Neurograph»; impersonal Telegram.
- Every change of a tool, role or flow keeps `FROZEN_FINGERPRINT`, Fiume dei flussi, roadmap and README true in the same commit.
- Deploy only with agents idle, all services recreated (api worker scalper backup paperclip-db web + laboratorio).

## Review Focus

1. Code that never returns (infinite loop) or allocates without limit → killed by the limits, run `failed` with «tempo/memoria esauriti», the worker and the cage keep serving other jobs. (Task 2 test `test_runaway_code_is_killed`.)
2. Code that tries the network, the filesystem outside its job, `os.system`, or reads env → no network exists, root is read-only, env empty; the result is still signals or a Python error, never a leak. (Task 2 test `test_no_network_no_env_no_writes`.)
3. Signals returned in a wrong shape (unknown symbol, value «BUY», a day not in the bars, NaN) → rejected with a precise message, never silently coerced except missing days = «hold». (Task 3 test `test_signal_shape_errors`.)
4. A strategy using a macro value «too early» (backfilled history) → the known-at rule (Task 3) makes truncated data lack it, the look-ahead check catches code that depends on it. (Task 4 test `test_macro_known_at_end_of_period_plus_lag`.)
5. Cage down or job folder full at night → nightly job marks every strategy «senza segnali», no entries, one Telegram, health tile red; next night recovers. (Task 9 test `test_cage_down_means_no_signals_and_one_alert`.)

---

### Task 1: Precomputed signals in the simulators

**Files:**
- Modify: `backend/src/smtrading/backtest/engine.py` (`_simulate_symbol` :59/:64, `run_backtest` :157/:166-167)
- Modify: `backend/src/smtrading/backtest/portfolio.py` (`validate_sleeves` :85, signals :176-184, sizing stop :286)
- Test: `backend/tests/unit/test_backtest_precomputed.py`

**Interfaces:**
- Produces: `run_backtest(..., signals: dict[str, list[Signal]] | None = None)` — when given, `strategy` must be `"lab"`, `params` may hold only `stop_pct` (Decimal 0.5–50, optional), `validate_params`/`min_bars` are skipped, and `signals[symbol]` must have exactly `len(bars)` items. `stop_pct` given → a position also exits at `entry_price × (1 − stop_pct/100)` intrabar (low touches it; open below → at the open), trade `exit: "stop"`.
- Produces: portfolio sleeve `{"strategy": "lab", "signals": {symbol: list[Signal]}, "symbols": [...], "stop_pct": Decimal | None}`; with `sizing=None` and only lab sleeves the fixed `stop_pct` stop of `DEFAULT_SIZING` is NOT applied (spec §13), the sleeve's own `stop_pct` is.
- `Signal` = `strategies.Signal`.

- [ ] **Step 1: Write the failing tests**

```python
def test_precomputed_signals_match_builtin_type():
    bars = walk()  # copy the helper of tests/unit/test_strategy_types.py
    sig = strategies.signals(bars, "rsi_reversion", {})
    a = run(bars, "rsi_reversion", {})
    b = run(bars, "lab", {}, signals={"X": sig})
    assert a["trades"] == b["trades"] and a["metrics"] == b["metrics"]

def test_precomputed_length_must_match_bars():
    with pytest.raises(SMTError) as e:
        run(walk(), "lab", {}, signals={"X": ["hold"] * 3})
    assert e.value.code == ErrorCode.INVALID_ORDER

def test_lab_stop_pct_exits_intrabar():
    # buy signal on bar 0, entry at bar 1 open 100, bar 2 low 94 with stop_pct 5 -> exit 95, exit == "stop"
    ...

def test_portfolio_lab_sleeve_without_fixed_stop():
    # same signals as a 1-symbol engine run, sizing None: identical trades (no 5% stop)
    ...
```

- [ ] **Step 2: Run and see them fail** — `cd backend && uv run pytest -q tests/unit/test_backtest_precomputed.py` → FAIL (unexpected keyword `signals`).
- [ ] **Step 3: Implement** the argument in both simulators (the hook replaces only the line that calls `strategies.signals`).
- [ ] **Step 4: Run** the new tests and `tests/unit/test_backtest*.py tests/unit/test_strategy_types.py` → PASS.
- [ ] **Step 5: Commit** `feat(backtest): precomputed signals ("lab") in both simulators`.

### Task 2: The cage (`smt_lab`, image, service)

**Files:**
- Create: `lab/cage/smt_lab/__init__.py`, `lab/cage/smt_lab/server.py`, `lab/cage/smt_lab/run.py`, `lab/cage/smt_lab/data.py`, `lab/cage/smt_lab/ind.py`, `lab/cage/pyproject.toml`, `lab/cage/Dockerfile`, `lab/cage/tests/test_cage.py`
- Modify: `docker-compose.yml` (new service `laboratorio`, volume `lab_jobs`; worker mounts `lab_jobs:/lab_jobs`), `backend/Dockerfile:33` (mkdir+chown `/lab_jobs`)

**Interfaces (the job folder protocol, used by Task 5):**
- Job dir `/lab_jobs/<job_id>/` written by the worker: `code.py`; `request.json` = `{"runs": [{"name": "full"|"cut-<YYYY-MM-DD>"|"again", "cutoff": "YYYY-MM-DD"|null}], "universe": [...], "start": "YYYY-MM-DD", "end": "YYYY-MM-DD"}`; `data/<set>.parquet` (sets: `bars_1d`, `news`, `macro`, `sentiment`, `predictions`, `events`, `instruments`) and, for the heavy sets (Task 9b), `data/bars_1m/<symbol>.parquet`, `data/ticks/<symbol>.parquet` (one file per symbol, name `quote(symbol, safe="")`), each with a `known_at` UTC column; finally an empty `READY` file (written last).
- The cage writes `result.json` = `{"runs": {name: {"status": "ok"|"error", "signals": {symbol: {"YYYY-MM-DD": "buy"|"sell"|"hold"}}, "error": str|null, "seconds": float}}}` then `DONE`; deletes `data/` afterwards. Worker deletes the whole dir after reading.
- For a run with `cutoff`, `smt_lab.data.load(job_dir, cutoff)` drops rows with `known_at.date() > cutoff` and bars after cutoff; the code sees `data` = `smt_lab.data.Data` with DataFrames `bars_1d` (index `[symbol, day]`, columns open high low close volume), `news`, `macro`, `sentiment`, `predictions`, `events`, `instruments` (only the declared sets, others empty); `bars_1m` and `ticks` read one symbol per call, `data.bars_1m(symbol)` / `data.bars_1m_of(symbol)`, `data.ticks(symbol)` / `data.ticks_of(symbol)`, cut at the same cutoff, only the last symbol kept (Task 9b); plus `data.universe`, `data.days(symbol)`.
- `smt_lab.ind`: float versions of `sma ema rsi atr bollinger macd stochastic_k ibs roc highest lowest` with the same definitions as `backend/src/smtrading/marketdata/indicators.py` and `backtest/strategy_types.py` (Series in, Series out).
- `run.py` is executed per run as `python -I -m smt_lab.run <job_dir> <run_name>` in a fresh subprocess with `resource.setrlimit` (Global Constraints values), env `{}`, cwd a fresh temp dir under the tmpfs.

- [ ] **Step 1: Write the failing tests** (run on the host with `uv run pytest lab/cage/tests`):

```python
def test_runs_signals_and_writes_result(tmp_path): ...       # tiny code returning buy on day 2 -> result.json ok
def test_cutoff_hides_later_rows(tmp_path): ...               # code returns len(data.bars_1d); cut run sees fewer rows
def test_python_error_is_reported(tmp_path): ...              # 1/0 -> status error, "ZeroDivisionError" in error, traceback ≤ 4000 chars
def test_runaway_code_is_killed(tmp_path): ...                # while True: pass -> error "tempo esaurito"; next job still served
def test_memory_bomb_is_killed(tmp_path): ...                 # bytearray(3 * 2**30) -> error "memoria esaurita"
def test_no_network_no_env_no_writes(tmp_path): ...           # socket.connect fails or raises, os.environ == {}, open("/etc/x","w") raises
```

- [ ] **Step 2: Run** → FAIL (module missing).
- [ ] **Step 3: Implement** server loop (poll `/lab_jobs/*/READY` without `DONE`, oldest first, one job at a time, every 1 s), runner with limits, data loader, `ind`.
- [ ] **Step 4: Dockerfile** `python:3.12-slim`, pinned `pandas`, `numpy`, `pyarrow` (exact versions in `lab/cage/pyproject.toml`), user 10001, `CMD ["python","-m","smt_lab.server"]`. Compose service: `image: smtrading-lab:local`, `build: ./lab/cage`, `network_mode: none`, `read_only: true`, `tmpfs: ["/tmp:size=1g"]`, `volumes: ["lab_jobs:/lab_jobs"]`, `restart: unless-stopped`, `mem_limit: 3g`, `pids_limit: 128`, no `env_file`.
- [ ] **Step 5: Run** the tests → PASS; `docker compose build laboratorio` → success; `docker compose run --rm laboratorio python -c "import socket; socket.create_connection(('1.1.1.1',53),2)"` → fails.
- [ ] **Step 6: Commit** `feat(lab): the cage — smt_lab, image and the laboratorio service without network`.

### Task 3: Data packaging and signal parsing (worker side)

**Files:**
- Create: `backend/src/smtrading/lab/__init__.py`, `backend/src/smtrading/lab/data.py`, `backend/src/smtrading/lab/declaration.py`
- Modify: `backend/pyproject.toml` (+ `pandas`, `pyarrow` direct deps; `uv lock`)
- Test: `backend/tests/unit/test_lab_data.py`, `backend/tests/unit/test_lab_declaration.py`

**Interfaces:**
- `Declaration` (frozen dataclass) in `lab/declaration.py`: `universe: list[str]` (1–50 canonical symbols, all in the catalog), `sets: list[str]` ⊆ {`bars_1d` (always added), `bars_1m`, `ticks`, `news`, `macro`, `sentiment`, `predictions`, `events`}, `macro_series: list[str]`, `warmup_days: int` (0–2000), `description: str` (20–1000 chars, Italian), `stop_pct: Decimal | None`. `parse_declaration(raw: dict) -> Declaration` raises `INVALID_ORDER` with the field.
- `async build_job_data(session, decl: Declaration, start: date, end: date, job_dir: Path) -> dict[str, int]` writes the Parquet files and returns row counts per set; raises `INVALID_ORDER` «dati troppo grandi» over the caps. Bars via `storico.store.read_bars` (:163) / `read_ticks` (:190); the other sets with SQL modelled on `mcp/tools_storico_dati.py` `_news` :103 etc.
- Known-at rule (my call, documented in the agent appendix): `bars_1d` → the day's close (the day); `bars_1m`/`ticks` → `ts`; `news` → `published_at`; `macro` → end of `period` (else `obs_date`) + 30 days; `sentiment` → `day` + 1 day; `predictions` → `hour` + 1 hour; `events` → `event_time` for actual values (forecast/previous at `first_seen_at` if earlier than the event, else `event_time − 1 day`).
- `parse_signals(raw: dict, bars_days: dict[str, list[date]]) -> dict[str, list[Signal]]`: values must be exactly "buy"/"sell"/"hold"; symbols ⊆ universe; days ⊆ that symbol's bar days; missing day → "hold"; anything else → `INVALID_ORDER` naming symbol and day.

- [ ] **Step 1: Failing tests** — `test_declaration_rejects_unknown_set`, `test_declaration_needs_italian_description_length`, `test_caps_refuse_big_jobs` (monkeypatched counts 15_000_001 → INVALID_ORDER «dati troppo grandi»), `test_known_at_columns_per_set`, `test_signal_shape_errors` (unknown symbol, "BUY", day not in bars, NaN → each INVALID_ORDER; missing day → hold).
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** → PASS (+ `uv run ruff check .`).
- [ ] **Step 5: Commit** `feat(lab): declaration, data packaging with known-at, signal parsing`.

### Task 4: Look-ahead and determinism checks

**Files:**
- Create: `backend/src/smtrading/lab/checks.py`
- Test: `backend/tests/unit/test_lab_checks.py`

**Interfaces:**
- `cutoffs(start: date, end: date, trading_days: list[date], seed_hex: str) -> list[date]` — ≥ 12 and ≥ 1 per calendar year in the period, random with `random.Random(int(seed_hex[:16], 16))`, sorted, unique, each a trading day after the warm-up.
- `compare(full: dict[str, dict[str, str]], cut: dict[str, dict[str, str]], cutoff: date) -> tuple[str, date] | None` — first (symbol, day ≤ cutoff) whose signal differs (a day missing on one side counts as "hold").
- `verdict(results: dict) -> LookaheadVerdict` with `ok: bool`, `reason: Literal["sbirciata","non_deterministico","errore",None]`, `symbol`, `day`, `message` (Italian: «Il segnale di <SIMBOLO> del <GG/MM/AAAA> cambia quando si aggiungono i dati successivi: la strategia usa informazioni future.»).

- [ ] **Step 1: Failing tests** — `test_cutoffs_reproducible_and_cover_years`, `test_peeking_strategy_is_caught` (full says buy on day d because of d+1, cut at d says hold → reason sbirciata with symbol/day), `test_nondeterminism_is_caught`, `test_macro_known_at_end_of_period_plus_lag` (a cut run before period end + 30 days lacks the value).
- [ ] **Step 2–4:** fail, implement, pass.
- [ ] **Step 5: Commit** `feat(lab): look-ahead and determinism checks`.

### Task 5: Lab strategies table, the lab run and the hold-out

**Files:**
- Create: `backend/migrations/versions/0065_lab.py`, `backend/src/smtrading/lab/models.py`, `backend/src/smtrading/lab/jobs.py`, `backend/src/smtrading/lab/runner.py`
- Modify: `backend/src/smtrading/backtest/runner.py` (`_compute` :236: branch `strategy == "lab"` → `lab.runner.compute_lab`), `backend/src/smtrading/portfolios/models.py` (+ `lab: bool` default false)
- Test: `backend/tests/unit/test_lab_runner.py`, `backend/tests/integration/test_lab_run.py`

**Interfaces:**
- Table `lab_strategies`: `id uuid`, `ref` («LAB-<n>», unique, sequence), `agent_id`, `code text`, `sha256 char(64)` unique, `declaration jsonb`, `created_at`, `holdout_backtest_id uuid null` (set once), `last_backtest_id uuid null`. Table `lab_signals`: PK (`ref`, `day`, `symbol`), `signal`, `computed_at`; table `lab_nights`: PK (`ref`, `day`), `status` ok|errore|gabbia_ferma, `message`. Column `portfolios.lab boolean not null default false`.
- `lab/jobs.py`: `async submit(job_id: str, code: str, request: dict, data_writer) -> None`, `async wait(job_id: str, timeout_s: float) -> dict` (polls `DONE`, deletes dir), `LAB_JOBS = Path("/lab_jobs")` (setting `SMT_LAB_JOBS_DIR`).
- `lab/runner.py`: `async compute_lab(session, router, backtest: Backtest) -> dict` — `backtest.params = {"lab_ref": str, "kind": "sviluppo"|"holdout"}`; sviluppo: end clipped to `today − 365 d` (warning added when clipped); holdout: start `today − 365 d`, end today, refused if `holdout_backtest_id` already set (`INVALID_ORDER` «prova finale già fatta per questo codice»). Runs: `full`, `again`, cutoffs (Task 4) only for sviluppo; verdict not ok → backtest `failed` with the Italian message and `result.lookahead`; ok → `run_backtest`/`run_portfolio_backtest` (1 symbol / several) with `signals`, `initial_cash` 4000 for LAB-linked strategies, LAB portfolio fees/slippage; `result` = engine result + `"lab": {"ref", "sha256", "runs_seconds", "rows"}`. Timeout 1800 s for `strategy == "lab"`.
- `async create_lab_strategy(session, agent_id, code: str, decl: Declaration) -> LabStrategy` (same sha256 → existing row, never a duplicate).
- `async attempts_this_month(session, agent_id) -> int` = distinct sha256 created this calendar month (Europe/Rome).

- [ ] **Step 1: Failing tests** — unit: `test_sviluppo_end_clipped_to_holdout`, `test_holdout_once_per_code`, `test_same_code_same_ref`, `test_attempts_count_distinct_codes`; integration (DB + a fake cage that answers from a dict): `test_lab_backtest_completes_with_metrics`, `test_lab_backtest_peeking_fails_with_italian_message`.
- [ ] **Step 2–4:** fail, implement (migration up/down), pass; `uv run alembic upgrade head` on the test DB.
- [ ] **Step 5: Commit** `feat(lab): lab strategies, lab runs through the cage, one-time hold-out`.

### Task 6: Lifecycle statuses and the Laboratorio rules

**Files:**
- Modify: `backend/src/smtrading/signals/service.py` (:112-114 statuses, `_choose` :226, `_approved` :264), `backend/src/smtrading/strategies/approved.py`, `backend/src/smtrading/strategies/attribution.py` (:46 `STRATEGY_REF` also `LAB-\d+`), `backend/src/smtrading/engine/service.py` (`_admit` :496 next to `_check_duplicate_proposal`; `preview_order` :915), `backend/src/smtrading/brokers/service.py` (`link_portfolio` :202)
- Test: `backend/tests/unit/test_lab_lifecycle.py`, `backend/tests/integration/test_lab_rules.py`

**Interfaces:**
- Statuses in `strategy` decisions (`details.status`, ref `details.ref` = «LAB-n»): `sperimentale`, `new`, `new_reale`, `ritirata`, `respinta`. `EXPERIMENTAL = {"sperimentale"}`, `NEW = {"new", "new_reale"}`; `APPROVALS` gains `NEW`; `STATUS_DECISIONS` gains all five. `ritirata` removes like `revocata`.
- `async lab_lifecycle(session) -> dict[str, LabState]`: `LabState(ref, status, since: datetime, portfolios: list[uuid])`; `sperimentale` strategies are bound to the LAB portfolio only (any other portfolio in the decision ignored, warning in the area); the CEO's `sperimentale` beyond 5 at once → the 6th is ignored and listed as «oltre i 5 posti».
- Engine rule (hard): on a portfolio with `lab = true`, an entry (`entry=True`, not reduce-only) must have a `client_order_id` whose strategy (`strategy_of_order` logic via proposal decisions) is a LAB ref in status `sperimentale`/`new`/`new_reale` → else `FORBIDDEN` «Nel Laboratorio solo strategie sperimentali». On a non-lab portfolio, an entry attributed to a LAB ref in `sperimentale` → `FORBIDDEN` «Strategia sperimentale: solo nel Laboratorio»; on a portfolio with a real broker link, a LAB ref not `new_reale` → `FORBIDDEN` «Sul conto reale solo dopo il secondo periodo». Same in `preview_order`.
- `link_portfolio`: portfolio `lab = true` → `FORBIDDEN` «Il Laboratorio non si collega mai a un conto».

- [ ] **Step 1: Failing tests** — `test_sperimentale_only_on_lab`, `test_sixth_sperimentale_is_ignored`, `test_new_everywhere_but_real`, `test_new_reale_on_real`, `test_ritirata_removes`, integration `test_lab_entry_without_lab_ref_forbidden`, `test_experimental_entry_elsewhere_forbidden`, `test_lab_portfolio_never_links`, `test_exits_always_allowed_on_lab`.
- [ ] **Step 2–4:** fail, implement, pass; run `tests/unit -k "signal or approved or attribution or engine"`.
- [ ] **Step 5: Commit** `feat(lab): statuses sperimentale/new/new_reale and the Laboratorio rules`.

### Task 7: Promotion criteria

**Files:**
- Create: `backend/src/smtrading/lab/criteria.py`
- Test: `backend/tests/unit/test_lab_criteria.py`

**Interfaces:**
- `async criteria(session, ref: str, today: date) -> Criteria` with fields `trading_days: int`, `closed_trades: int`, `net_pnl_eur: Decimal`, `max_drawdown_pct: Decimal` (on 4.000 from the peak of the strategy's cumulative realised+unrealised P/L), `live_mean_per_trade`, `holdout_mean_per_trade`, `live_vs_holdout: Decimal | None` (None under 10 trades), `met: dict[str, bool]` with keys `giorni`, `operazioni`, `netto`, `drawdown`, `vivo_vs_storico`, `all_met: bool`, `stale: bool` (≥ 60 trading days and not all met), `nights_without_signals: int` (consecutive, from `lab_nights`), and for `new`: `reale_ready: bool` (20 trading days since `new`, no `lab_nights` errors since, criteria still met on the test portfolios where it traded).
- Trading days from the exchange calendar of the strategy's first symbol (`exchange-calendars`, as elsewhere).

- [ ] **Step 1: Failing tests** with synthetic trades: `test_all_met_exactly_at_thresholds` (20 days, 10 trades, net 0.01, dd 10.00 %, ratio 0.5 → all met), `test_under_ten_trades_ratio_not_judged`, `test_drawdown_on_4000_base`, `test_stale_after_60_days`, `test_reale_ready_needs_20_clean_days`.
- [ ] **Step 2–4:** fail, implement, pass.
- [ ] **Step 5: Commit** `feat(lab): promotion criteria measured by SMTrading`.

### Task 8: MCP tools and the Sperimentatore role

**Files:**
- Create: `backend/src/smtrading/mcp/tools_lab.py`
- Modify: `backend/src/smtrading/mcp/server.py:46` (`_TOOL_MODULES`), `backend/src/smtrading/mcp/roles.py` (ROLE_TOOLS, ROLE_LABELS, FORBIDDEN, AGENT_ROLES `"sperimentatore": "experimenter"`), `backend/src/smtrading/mcp/examples.py`, `backend/src/smtrading/flow/map.py` (TOOL_DEST, TOOL_FAMILY, AGENT_DESCRIPTIONS), `backend/src/smtrading/flow/story.py` (if order tools list changes), `backend/tests/unit/test_mcp_catalog_frozen.py`
- Test: `backend/tests/unit/test_mcp_lab_tools.py`, `backend/tests/unit/test_mcp_roles.py`

**Interfaces (tools, all `run_tool` pattern of `tools_backtest.py`):**
- `run_lab_backtest(code: str, universe: list[str], description: str, from_date: str, to_date: str, sets: list[str] = ["bars_1d"], macro_series: list[str] = [], warmup_days: int = 0, stop_pct: Num | None = None) -> {lab_ref, backtest_id, status: "queued", attempts_this_month}` — role experimenter only; code ≤ 100 KB.
- `run_lab_holdout(lab_ref: str) -> {backtest_id, status}` — experimenter only; once per code.
- `get_lab_status(lab_ref: str | None = None) -> {strategies: [{ref, status, description, sha256, universe, criteria (Task 7), last_signals_day, nights_without_signals}], slots_free: int, attempts_this_month: int}` — experimenter, CEO, RM, PM.
- `get_lab_code(lab_ref) -> {ref, sha256, code}` — experimenter, CEO.
- `get_active_signals` includes LAB strategies (Task 9 data) with `type: "lab"`, `value_*` null, `triggered_closed` = signal of last night is "buy", `exit.triggered` = "sell", `exit.rule` «Segnale d'uscita del codice».
- Role `experimenter` = `COMMON` + read/research tools of the Quant (`_STORICO`, `_STORICO_DATI`, `_NEUROGRAPH` read tools, `screen`, `search_instruments`, `get_research`, `list_research`, `get_backtest`, `list_backtests`, `run_walk_forward`) + the 4 lab tools + `get_active_signals` + `log_decision` + `preview_order`; no `_ORDERS` (orders stay with ES); `FORBIDDEN` lists `_ORDERS`, `send_telegram`, `set_trading_halt`.
- Update `FROZEN_FINGERPRINT` with a dated docstring line.

- [ ] **Step 1: Failing tests** — `test_run_lab_backtest_queues_and_counts_attempts`, `test_only_experimenter_runs_lab`, `test_holdout_tool_once`, `test_lab_status_shapes`, roles guard tests.
- [ ] **Step 2–4:** fail, implement, pass; `uv run pytest -q tests/unit -k "mcp or flow or roles"`.
- [ ] **Step 5: Commit** `feat(mcp): lab tools and the Sperimentatore role`.

### Task 9: Nightly lab signals

**Files:**
- Create: `backend/src/smtrading/lab/nightly.py`
- Modify: `backend/src/smtrading/worker/main.py:206-334` (register `LabNightly`), `backend/src/smtrading/admin/system_health.py` (`JOB_INTERVALS`, `GATED_JOBS`, section `lab`), `web/src/lib/health.ts` (`JOB_LABELS["lab.nightly"] = "Segnali del Laboratorio"`)
- Test: `backend/tests/unit/test_lab_nightly.py`

**Interfaces:**
- `LabNightly` modelled on `twins/recap.py` `TwinsRecap` (:211-260): `JOB = "lab.nightly"`, `RUN_AT = time(22, 40)` Europe/Rome, key ISO date, Mon–Fri plus any day with a crypto strategy; for every strategy in `sperimentale`/`new`/`new_reale`: one cage run (`full`, data up to today, its declaration), store `lab_signals` for the last day only, `lab_nights` ok/errore/gabbia_ferma.
- Cage down = no `DONE` within 600 s for the first job → every remaining strategy `gabbia_ferma` without waiting, one Telegram (system:lab, warning) «Laboratorio: gabbia ferma, nessun segnale stanotte per N strategie»; code error → per strategy Telegram line in one message.
- After 2 consecutive non-ok nights → a task-style notification to the CEO via the existing activity feed (`warning`, «LAB-n senza segnali da 2 giorni di borsa: decidi se chiudere le posizioni»).

- [ ] **Step 1: Failing tests** — `test_runs_once_per_day_after_2240`, `test_stores_last_day_signals`, `test_cage_down_means_no_signals_and_one_alert`, `test_two_bad_nights_warn_the_ceo`.
- [ ] **Step 2–4:** fail, implement, pass.
- [ ] **Step 5: Commit** `feat(lab): nightly signals of the lab strategies`.

### Task 10: Portal — API, area «Sperimentatore», badges, health, Fiume

**Files:**
- Create: `backend/src/smtrading/admin/routes_lab.py`, `web/src/api/hooks/lab.ts`, `web/src/pages/Sperimentatore.tsx`, `web/src/pages/Sperimentatore.test.tsx`
- Modify: `backend/src/smtrading/api/main.py:247-293`, `web/src/routes.tsx`, `web/src/components/Sidebar.tsx` (group «Agenti»: `{ to: "/sperimentatore", label: "Sperimentatore", icon: FlaskConical }`), `web/src/api/types.ts`, `web/src/lib/signalWords.ts` + `signals.ts` (type `lab`: «codice dello Sperimentatore»; badges «sperimentale», «new»), `web/src/pages/SystemHealth.tsx` (tile `lab`), `backend/src/smtrading/flow/map.py` (STATIC_NODES `"gabbia"` column 3 kind core «Gabbia del Laboratorio»; STATIC_LINKS `("eng"... )` per the real paths: worker→gabbia→db), `backend/src/smtrading/flow/events.py` (literal path for every new link), `backend/src/smtrading/flow/health.py` (`"gabbia": _job(sections, "lab", ...)`)
- Test: `backend/tests/integration/test_admin_lab.py`, `backend/tests/unit/test_flow_map.py` (new node/links), web tests

**Interfaces:**
- `GET /api/lab` → `{strategies: [... get_lab_status items + created_at, promoted_at, retired_at, reason], recent_runs: [{backtest_id, lab_ref, kind, status, metrics, error, lookahead}], laboratorio: {portfolio_id, equity, cash, positions}, consumption: {attempts_this_month, runs_today}, cage: {up: bool, queued_jobs, last_error, last_night}}`; `GET /api/lab/{ref}/code` → `{ref, sha256, code}`. `require_access` (read for all users).
- Page sections in order: «In prova», «In Laboratorio» (criteria bars: «12/20 giorni · 6/10 operazioni · netto +2,1% · drawdown 3%/10% · vivo/storico 0,8»), «Promosse new», «Ritirate», «Portafoglio Laboratorio», «Consumo e gabbia». Code shown in a read-only `<pre>` with the SHA-256.

- [ ] **Step 1: Failing tests** — backend `test_lab_overview_shape`, `test_code_endpoint_read_only`; web `renders the five sections`, `shows criteria as n/m`, `menu has Sperimentatore`; flow tests for the new node and links.
- [ ] **Step 2–4:** fail, implement, pass (`uv run pytest -q tests/unit -k flow`, `./node_modules/.bin/vitest run`, `tsc --noEmit`).
- [ ] **Step 5: Commit** `feat(portale): area Sperimentatore, lab badges, health tile, Fiume`.

### Task 11: Agent instructions and the attempts penalty

**Files:**
- Create: `docs/paperclip-agents/11-sperimentatore.md`
- Modify: `docs/paperclip-agents/10-appendice.md` (new §LAB1 «Codice e dati della gabbia», §LAB2 «Ciclo di vita e criteri», §LAB3 «Laboratorio: ordini»), `docs/paperclip-agents/01-ceo.md`, `03-risk-manager.md`, `02-portfolio-manager.md`, `04-execution-supervisor.md`, `docs/paperclip-agents/README.md` (routines), `backend/tests/unit/test_agent_docs_appendix.py` (`BEFORE["sperimentatore"]` budget: use the PM's 76612 as reference) 
- Test: `uv run pytest -q tests/unit/test_agent_docs_appendix.py tests/unit -k agentdoc`

**Content decided here:**
- Sperimentatore: per run max 1 new strategy proposed and max 10 lab runs; nightly routine 23:10 (research + proposals) and 09:05 / 15:35 Laboratorio cycles (entries/exits from last night's signals via proposals «PROP-LAB-…» with `details.strategy_id` = LAB ref → RM → ES); proposal to the CEO «APPROVA SPERIMENTALE · LAB-n» with backtest_id, hold-out backtest_id, attempts this month; never more than 5 `sperimentale`.
- CEO: approves `sperimentale` with today's criteria plus the attempts penalty; promotes to `new` when `get_lab_status` says `all_met`; to `new_reale` when `reale_ready`; retires stale ones.
- **Attempts penalty: before writing it, send Matteo (AskUserQuestion, chat) the proposal with an example**: «Sharpe del periodo nascosto richiesto = soglia di oggi + 0,1 ogni 10 tentativi del mese (es. 35 tentativi → +0,3)». Write the approved rule.
- RM: refuses proposals referencing a `sperimentale` outside LAB, and a `new` on real-linked portfolios unless `new_reale` (SMTrading refuses anyway).

- [ ] **Step 1:** ask Matteo the penalty (above), record the answer.
- [ ] **Step 2:** write the docs; run the docs tests → PASS within budgets.
- [ ] **Step 3: Commit** `docs(agents): Sperimentatore, Laboratorio rules, CEO promotion`.

### Task 12: Roll-out and end-to-end check on the real system

**Files:**
- Modify: `README.md` (section «Strategie sperimentali»), `backend/src/smtrading/roadmap/roadmap.json` (item «Strategie composte dagli agenti» → done items per part), `/home/matteo/smtrading-tools/RIPRESA.md`, `/home/matteo/smtrading-tools/cron-jobs.md` if a check job is added

- [ ] **Step 1:** full suites: `cd backend && uv run pytest -q tests/unit && uv run ruff check .`; `cd web && ./node_modules/.bin/vitest run && ./node_modules/.bin/tsc --noEmit -p .`; `uv run pytest -q lab/cage/tests` → all PASS.
- [ ] **Step 2:** commit, `git.exe push origin main`, build `smtrading-backend:new`, `smtrading-web:new`, `smtrading-lab:local` from the clean worktree (`RIPRESA.md` procedure), wait agents idle, `docker compose run --rm migrate`, recreate all services + `laboratorio`.
- [ ] **Step 3:** create the portfolio via the admin API: «Laboratorio», `LAB`, 20.000 EUR, profile Moderato, `in_totals=false`, `lab=true`; check that linking it is refused.
- [ ] **Step 4:** create the Paperclip agent «Sperimentatore» (model as the Quant), instructions via the portal export, `agent_portfolios`: `trade` on LAB only; routines of Task 11; ES/RM access `trade`/`read` on LAB.
- [ ] **Step 5:** end-to-end as admin (source admin, audit «claude-drill»): run a lab backtest with the RSI code (must complete with metrics equal to the `rsi_reversion` backtest on the same symbol/period), one with a peeking code (`df.close.shift(-1)` → failed «sbirciata» with day/symbol), one infinite loop (failed «tempo esaurito», cage still serving), and one nightly run by hand; verify the area «Sperimentatore», the health tile and the Fiume node on real data; delete the drill rows afterwards (authorised: memory feedback-drill-traces).
- [ ] **Step 6:** publish the agent docs (publish_docs.py), Telegram (impersonal, «Sestante»), tell Matteo.
