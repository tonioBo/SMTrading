# Laboratorio: un portafoglio nascosto per strategia in prova — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (native execution chosen by the
> coordinator). Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** every lab strategy «sperimentale» gets its own hidden 4.000 € portfolio, traded by SMTrading alone on the
strategy's nightly signals with the backtester's rules; the criteria read that portfolio only; agents no longer
trade strategies in trial.

**Architecture:** a new table `lab_prove` (migration 0085) links a LAB ref to its trial portfolio. A worker job
`LabProveJob` (module `lab/prove.py` + `lab/prove_job.py`) opens/ends trials from the lifecycle and runs each trial
portfolio through `TwinsJob.run_pair` (the Ricerca/twins engine) with a LAB plan whose signals come from
`lab_signals` instead of the built-in strategies. `lab.rules` refuses agents' entries in trial portfolios, in the old
shared Laboratorio and for sperimentale refs; `lab.criteria` reads the trial portfolio; `/api/lab`, the TV screen and
`get_lab_status` show the trials.

**Tech Stack:** Python 3.12, SQLAlchemy async, Alembic, pytest; React + TypeScript (vitest).

**Spec:** `docs/superpowers/specs/2026-12-12-lab-portafogli-per-strategia-design.md`

## Global Constraints

- Trial portfolio: name «Laboratorio · LAB-n», 4.000 EUR, base EUR, profile Moderato, outside totals and goals
  (`in_totals=False`), `neurograph_export=False`, `lab=False`, no broker, no agent (a hidden portfolio).
- Signal at close → next open, fees per symbol, slippage, whole lots, the declared `stop_pct`.
- Criteria thresholds unchanged (20 trading days, ≥10 closed trades, …); `SHARE_EUR` 4.000 = the real capital.
- No change to the cage, nightly signals, lifecycle states, thresholds, the real-account gate.
- Italian for user-facing text, English for code and commits; migration 0085.
- Paperclip instructions: only a prepared document, never written to Paperclip.
- Tests: backend unit freely; integration only the files touched, one at a time; never the full integration suite.

## Rulings (builder's calls, to report)

1. **Night gate.** Market M day D of a trial is evaluated once the night of D (`lab_nights` row for the ref, day D,
   any status) is written, or 12 h after M's close (`SIGNAL_WAIT`), whichever first. The signals used are the rows
   of `lab_signals` for the ref with `day <= D` and `computed_at` after the newest one consumed by the previous
   evaluations of that portfolio and market (`job_runs` «lab.segnali», written in the evaluation's own transaction;
   none: after the trial start): a signal stored late (a US bar not ready at 22:40) is not lost; the newest non-hold
   per symbol wins. The nightly moves a row's `computed_at` only when its signal changes (never acted on twice).
   A symbol without the day's bar still gets its stored signal (exit as is, entry sized at the quote).
2. **Stop.** `stop_pct` becomes a resting stop sell (GTC) at avg price × (1 − stop/100), tick-rounded down, placed on
   every pass for a held position without one; canceled before any other exit of that symbol.
3. **Criteria.** sperimentale with a trial: that portfolio's trades only (`ricerca.giudizio.operazioni`), clock from
   the trial start. new/new_reale: the closed trial's trades plus the agents' attributed trades elsewhere, clock from
   the trial start when there was one; without any trial (promoted before the switch): unchanged.
4. **Stale** ends the trial (positions closed at the next open, portfolio archived); it is not reopened until the
   strategy enters «sperimentale» again after that end (a CEO decision moving it away and back).
5. **Old shared Laboratorio**: every agent entry refused (exits always allowed); trial portfolios: every agent entry
   refused; a sperimentale ref anywhere: refused, message pointing to the new rule.
6. **Portfolio settings** copied from the shared Laboratorio when it exists (slippage, timezone, fee rules); else
   the Ricerca defaults (`soglie.SLIPPAGE_BPS`, Europe/Rome).
7. **Archive**: an ended trial's portfolio is archived on the first pass with no position and no open order.
8. **Over cap** (a 6th sperimentale): no trial.
9. `get_lab_status` gains `trial` → the MCP catalog fingerprint changes deliberately.
10. **Timing limit (after review):** the night runs at 22:40 Rome. Markets closing before ~10:40 Rome (Tokyo, Hong
    Kong, Sydney) hit the 12 h fallback before their night, so they act one session later than the backtester;
    crypto's day closes after the night, so its signals are as the nightly computes them today. Documented, not
    gated (the lab universes are US/EU in practice).
11. A trial opens only for a strategy whose stored declaration parses; an open trial whose declaration stops
    parsing is skipped (never run with no plan, which would close its positions). The criteria (heavy) run in the
    job only for trials old enough to be stale.

## Review Focus

- A night in error / cage down: no signals → hold, positions kept (protected by the stop). Test in Task 3.
- A trial ended while an entry waits for the open: the entry is canceled, nothing bought. Test in Task 3.
- A sell signal while a protective stop rests: the stop is canceled and the exit placed. Test in Task 2.
- The worker restarts the same evening: no duplicate trial, no duplicate order. Test in Task 3.
- An agent order on a trial portfolio or for a sperimentale ref: clear Italian FORBIDDEN. Test in Task 4.

---

### Task 1: table `lab_prove` and the trial portfolio

**Files:** Create `backend/migrations/versions/0085_lab_prove.py`, `backend/src/smtrading/lab/prove.py`;
Modify `backend/src/smtrading/lab/models.py`; Test `backend/tests/integration/test_lab_prove.py`.

**Interfaces — Produces:**
- `LabProva` (table `lab_prove`): `id` int pk, `ref` str(16), `portfolio_id` uuid FK portfolios, `stato_dal`
  datetime (the lifecycle entry into sperimentale it belongs to), `iniziata_at`, `finita_at` nullable, `motivo`
  text nullable, `archiviata_at` nullable; partial unique index on `ref` where `finita_at is null`.
- `prove.NOME_PREFISSO = "Laboratorio · "`, `prove.CAPITALE = Decimal(4000)`.
- `async def apri_e_chiudi(session, now, states, criteria) -> list[str]`: opens a trial for each active
  sperimentale without one (ruling 4), ends open trials whose ref is no longer active sperimentale (motivo = the
  status, or «stallo» when `criteria[ref].stale`); returns Italian lines.
- `async def prova_aperta(session, ref) -> LabProva | None`, `async def ultima_prova(session, ref) -> LabProva | None`,
  `async def portafogli_prova(session) -> set[uuid]` (every trial portfolio, archived included).

- [ ] Tests: opening creates the portfolio with the Global Constraints shape and Moderato; a second call creates
  nothing; ritirata/new/respinta ends it with motivo; stale ends it and does not reopen; over cap: none.
- [ ] Run, see fail; implement; run, pass; commit.

### Task 2: LAB plans in the twins engine

**Files:** Modify `backend/src/smtrading/twins/evaluate.py`, `backend/src/smtrading/twins/job.py`;
Test `backend/tests/integration/test_lab_prove.py`.

**Interfaces — Produces:**
- `Plan` gains `stored: tuple[tuple[str, str], ...] = ()` and `stop_pct: Decimal | None = None`; `LAB = "lab"` type:
  its signal per symbol is `dict(plan.stored).get(sym, "hold")`; `need_bars` → 1.
- `_Book.open_sells` excludes stop orders; `_Book.stops: dict[str, list[Order]]`; `_close` and
  `close_stale_positions` cancel the symbol's stops first.
- `TwinsJob.run_pair(..., prepare=None)`; `prepare(plans, market, day, closed_at, now) -> list[Plan] | None`
  (None: wait, next pass) is awaited in `_market` after the `job_done` check.

- [ ] Tests: a LAB plan with a stored buy places a market buy for the next open; with a sell while a stop rests the
  stop is canceled and the exit placed; existing twins tests still pass (`test_twins.py`, `test_twins_job.py`).
- [ ] Run, fail; implement; run, pass; commit.

### Task 3: the job `LabProveJob`

**Files:** Create `backend/src/smtrading/lab/prove_job.py`; Modify `backend/src/smtrading/worker/main.py`,
`backend/src/smtrading/admin/system_health.py` (job «laboratorio prove», 300 s); Test `test_lab_prove.py`.

**Interfaces — Produces:** `LabProveJob(sessionmaker, router, redis=None, *, clock, tick_s=300)` with `tick() ->
dict`: lifecycle + criteria → `apri_e_chiudi`; each trial portfolio not archived → `run_pair(p, p, plans, [], now,
prepare=...)` (open trial: one LAB plan, universe of the declaration, `stop_pct`; ended: no plan); then stops
(ruling 2) and archive (ruling 7). `prove.segnali(session, ref, portfolio_id, market, day, closed_at, now) ->
dict[str, str] | None` implements ruling 1.

- [ ] Tests: night written with buy → order; night missing → nothing until 12 h; night in error → hold; late signal
  of D−1 picked up on D; ended trial: waiting entry canceled, position closed, then archived; a second tick places
  nothing twice; the stop is placed after the fill.
- [ ] Run, fail; implement; run, pass; commit.

### Task 4: rules and criteria

**Files:** Modify `backend/src/smtrading/lab/rules.py`, `backend/src/smtrading/lab/criteria.py`;
Test `backend/tests/integration/test_lab_rules.py`, `test_lab_prove.py`.

Messages (exact): `LAB_CHIUSO = "Il vecchio Laboratorio condiviso non prende più nuove entrate: le strategie in prova
le conduce SMTrading, ognuna nel suo portafoglio nascosto"`; `PROVA_NASCOSTA = "Portafoglio di prova del Laboratorio:
lo conduce SMTrading sui segnali notturni, nessun agente vi apre posizioni"`; `EXPERIMENTAL_ONLY_LAB = "Strategia
sperimentale: la prova la conduce SMTrading nel suo portafoglio nascosto «Laboratorio · LAB-n», nessun agente vi apre
posizioni"`.

- [ ] Tests: agent entry on the old Laboratorio → FORBIDDEN LAB_CHIUSO (exits pass); on a trial portfolio →
  PROVA_NASCOSTA; a sperimentale ref elsewhere → EXPERIMENTAL_ONLY_LAB; criteria of a sperimentale read only its trial
  portfolio with the clock from the trial start; update existing lab_rules tests to the new rule.
- [ ] Run, fail; implement; run, pass; commit.

### Task 5: page, TV, get_lab_status

**Files:** Modify `backend/src/smtrading/admin/routes_lab.py`, `backend/src/smtrading/tv/lab_screen.py`,
`backend/src/smtrading/mcp/tools_lab.py` (+ fingerprint), `web/src/api/types.ts`, `web/src/api/tvTypes.ts`,
`web/src/pages/Sperimentatore.tsx`, `web/src/tv/labScreen.tsx`; Tests `test_admin_lab.py`, `test_tv_lab_screen.py`,
`test_mcp_lab.py`, `Sperimentatore.test.tsx`, `TvScreens`/lab screen test.

**Interfaces:** `/api/lab` gains `prove: {totale_eur, capitale_eur, items: [{ref, portfolio_id, name, iniziata_at,
finita_at, motivo, equity_eur, cash_eur, positions, linea: [{day, equity_eur}]}]}`; `laboratorio` stays (the old one,
shown as «storico, sola lettura»). TV: `prove: {count, totale_eur, items: [{ref, equity_eur, linea}]}`. get_lab_status
strategy view: `trial: {portfolio_id, name, since, ended_at, reason} | null`.

- [ ] Tests, fail, implement (a small inline SVG `Linea` component), pass; web vitest, lint, build; commit.

### Task 6: Paperclip instruction draft

**Files:** Create `docs/paperclip-istruzioni-lab-2026-12-12.md` (Italian): old → new paragraphs for
`11-sperimentatore.md`, `01-ceo.md`, `10-appendice.md` §LAB1–§LAB3, `04-execution-supervisor.md`, `README.md`
routines. Not applied anywhere. Commit.

### Task 7: final review (opus) and fixes; ledger.
