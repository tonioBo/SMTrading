# Ricerca notturna Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** every night (22:30–06:30 Rome) a dedicated `ricerca` container tries thousands of variants of the approved
strategies and new `combinata` strategies on the stored daily bars with the existing engine, keeps only those that pass
severe anti-luck checks, puts up to 3 a week into hidden test portfolios, proposes the survivors to the CEO after 20
trading days, and reports every morning on Telegram and on the portal page «Ricerca notturna».

**Architecture:** package `smtrading.ricerca`. Pure parts (thresholds, Deflated Sharpe, search space, family
evaluation) run in a process pool inside the new `ricerca` container (DB + Redis only, no secrets, no providers). The
worker (which has the network and the order engine) runs the daily part: admissions, the hidden portfolios (the twins'
evaluation reused), the judgement with `lab.criteria.measure`, the CEO proposal, the morning Telegram report. A
`combinata` built-in type joins `backtest.strategies.STRATEGIES`, so «Segnali», probes, twins and real portfolios treat
it like any other type.

**Tech Stack:** Python 3.12, SQLAlchemy async, Alembic, multiprocessing (spawn), FastAPI, MCP server, React + vitest.

**Spec:** `docs/superpowers/specs/2026-12-12-ricerca-notturna-design.md` (the «Builder-check answers» are binding).

## Global Constraints

- Window 22:30–06:30 Europe/Rome; stops at 06:30 whatever the state; resumable (a family is stored whole or not at all).
- Every threshold and the window live in `smtrading/ricerca/soglie.py` (one docstring explains each).
- Checks, all required: WF positive windows ≥ 2/3; plateau: neighbour median ≥ 75 % of the candidate's metric;
  ≥ 60 % of symbols positive OOS, no symbol > 40 % of total OOS P/L; DSR ≥ 0.95 over the family's cumulative tries;
  OOS Sharpe and CAGR > parent's (messa a punto), OOS Sharpe > equal-weight buy-and-hold; ≥ 30 OOS trades; OOS max DD ≤ 15 %;
  signal correlation < 0.8 with every active strategy and queued candidate.
- > 10 candidates in a night → warning «controlli forse troppo larghi».
- At most 3 admissions per ISO week (Mon–Sun), at most 6 `in_prova`; waiting list ranked by DSR, expiring after 30 days.
- Hidden portfolio «Ricerca · <nome>», 4.000 EUR, outside totals, no agent, no broker, not exported.
- Test period ≥ 20 trading days, proposed when `lab.criteria.measure` holds (hold-out stand-in: WF OOS mean per trade);
  stale at 60 trading days: «non provata abbastanza» with < 10 trades, «non funziona» only on a negative result.
- Real accounts: a RIC-n entry on a real-money portfolio only once `reale_dal` is set (CEO approval + 20 more trading
  days with the criteria still met).
- Pool 4 processes; 2 while the regista reports a model spilling onto the CPU; no GPU, no LLM.
- Italian for every user-facing text (portal, Telegram, MCP descriptions); English for code, comments, commits.
- Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. No Paperclip writes.
- Migration `0084` (next free after main's `0083`).

## Review Focus

1. A family whose bars are too short for 6 walk-forward windows: it must be recorded as «dati insufficienti», never
   crash the night nor be marked «non funziona» (Task 4 test `test_short_history_is_insufficient_not_dead`).
2. The container restarted inside the window: the same night row is reused and families already stored tonight are
   not redone (Task 6 test `test_resume_same_night_skips_done_families`).
3. A candidate already `in_prova` whose hidden portfolio was archived by hand: the worker must not crash; it retires
   the candidate «portafoglio archiviato» (Task 7 test `test_archived_hidden_portfolio_retires_candidate`).
4. Admission across the week boundary: the 3/week cap counts Monday–Sunday in Rome time (Task 7 test
   `test_weekly_cap_resets_on_monday`).
5. A RIC strategy approved by the CEO on a real-money portfolio before `reale_dal`: the agent's entry is refused,
   exits are never blocked (Task 7 test `test_ric_entry_refused_on_real_before_second_period`).

---

### Task 1: Thresholds and Deflated Sharpe Ratio

**Files:**
- Create: `backend/src/smtrading/ricerca/__init__.py`, `backend/src/smtrading/ricerca/soglie.py`, `backend/src/smtrading/ricerca/dsr.py`
- Test: `backend/tests/unit/ricerca/test_dsr.py`, `backend/tests/unit/ricerca/test_soglie.py`

**Interfaces:**
- Produces: `soglie` constants: `INIZIO = time(22, 30)`, `FINE = time(6, 30)`, `ROMA`, `RAPPORTO = time(7, 30)`,
  `PROCESSI = 4`, `PROCESSI_CEDUTI = 2`, `ANNI_STORIA = 6`, `MIN_BARRE = 500`, `CAPITALE = Decimal(4000)`,
  `FINESTRE = 6`, `IS_PCT = 70`, `MIN_FINESTRE_POSITIVE = Fraction(2, 3)`, `PLATEAU_TOLLERANZA = Decimal("0.25")`,
  `MIN_SIMBOLI_POSITIVI = Decimal("0.6")`, `MAX_QUOTA_SIMBOLO = Decimal("0.4")`, `MIN_DSR = 0.95`, `MIN_OPERAZIONI = 30`,
  `MAX_DRAWDOWN = Decimal(15)`, `MAX_CORRELAZIONE = 0.8`, `TROPPE_CANDIDATE = 10`, `MAX_SETTIMANA = 3`,
  `MAX_IN_PROVA = 6`, `SCADENZA_ATTESA_GIORNI = 30`, `SALTA_NON_FUNZIONA_GIORNI = 30`, `PRUNE_GIORNI = 90`,
  `GIORNI_PROVA = 20`, `GIORNI_STALLO = 60`, `MAX_SUGGERITE = 20`, `MAX_SIMBOLI_PANIERE = 20`, `CORR_BARRE = 504`,
  `SPILL_MODELLI: frozenset[str] = frozenset()`, `REGISTA_SCHEDA = "regista:scheda"`;
  `in_finestra(now: datetime) -> bool`, `notte_di(now: datetime) -> date` (the Rome date the window started),
  `fine_finestra(now: datetime) -> datetime` (UTC).
- Produces: `dsr.sharpe_atteso_massimo(n_prove: int, varianza: float) -> float`,
  `dsr.deflated_sharpe(sr: float, n_prove: int, varianza: float, t: int, asimmetria: float, curtosi: float) -> float`
  (per-period SR; kurtosis not excess), `dsr.momenti(rendimenti: list[float]) -> tuple[float, float]`
  (skew, kurtosis), `dsr.giornaliero(sr_annuo: float) -> float` (÷ √252), `dsr.varianza(n, somma, somma2) -> float`.

- [ ] **Step 1: failing tests**
  - `test_paper_example`: `deflated_sharpe(2.5/sqrt(250), 100, 0.5/250, 1250, -3, 10)` ≈ 0.9004 (abs 0.002) and
    `sharpe_atteso_massimo(100, 0.5/250)` ≈ 0.1132 (abs 0.0005) (Bailey & López de Prado 2014, numeric example).
  - `test_single_trial_is_probabilistic_sharpe`: n_prove=1 → expected max 0; DSR equals PSR against 0.
  - `test_momenti_normal_like`: symmetric series → skew 0; kurtosis of [-1, 1]*50 = 1.
  - `test_window`: 22:29 Rome out, 22:30 in, 03:00 in, 06:29 in, 06:30 out; `notte_di(03:00 of 13/12)` = 12/12; DST
    night (25/10/2026) still ends 06:30 local.
- [ ] **Step 2:** run `uv run pytest -q tests/unit/ricerca` → FAIL (module missing).
- [ ] **Step 3:** implement with `statistics.NormalDist`; Euler–Mascheroni 0.5772156649; n_prove ≤ 1 → 0; varianza ≤ 0 → 0;
  denominator `1 - skew*sr + (kurt-1)/4*sr²` clamped to a small positive.
- [ ] **Step 4:** tests pass. **Step 5:** commit `feat(ricerca): thresholds module and Deflated Sharpe Ratio`.

### Task 2: the `combinata` strategy type and RIC refs

**Files:**
- Create: `backend/src/smtrading/backtest/combinata.py`
- Modify: `backend/src/smtrading/backtest/strategy_types.py` (register DEFAULTS/IMPL/check/min_bars/entry/exit_rule),
  `backend/src/smtrading/backtest/strategies.py` (`_norm`: a "choice" kind from `strategy_types.CHOICES`; docstring),
  `backend/src/smtrading/strategies/attribution.py` (`STRATEGY_REF` also `RIC-\d+`)
- Test: `backend/tests/unit/test_backtest_combinata.py`

**Interfaces:**
- Produces: type `"combinata"` with defaults `{"entrata": "rsi", "e_periodo": 14, "e_soglia": Decimal(30),
  "uscita": "media", "u_periodo": 5, "u_soglia": Decimal(70), "stop_pct": Decimal(0), "max_giorni": 0}`;
  `CHOICES = {"entrata": ("rsi", "bollinger", "rottura", "ribasso", "ibs", "momento"),
  "uscita": ("rsi", "media", "minimo", "massimo_prec", "nessuna")}`; kinds: e_soglia/u_soglia signed, max_giorni int0,
  stop_pct pct. Pieces: entry rsi RSI(e_periodo) < e_soglia; bollinger close < SMA − e_soglia·σ (e_soglia > 0);
  rottura close > max high of previous e_periodo; ribasso e_periodo lower closes in a row; ibs IBS < e_soglia;
  momento ROC(e_periodo) > e_soglia. Exit rsi RSI(u_periodo) > u_soglia; media close > SMA(u_periodo); minimo close <
  min low of previous u_periodo; massimo_prec close > previous high; nessuna. Plus close-based `stop_pct` (from the
  open of the bar after the buy signal) and `max_giorni` (bars held); `sma_filter` / `max_atr_pct` applied inside the
  state machine (and again, idempotently, by `signals`).
- Produces: `combinata.descrivi(params: dict) -> str` (Italian, e.g. «Entrata RSI 2 sotto 10 · uscita chiusura sopra
  media 5 · stop 6% · al massimo 10 giorni · filtro trend SMA 200»), `combinata.signals(bars, p)`,
  `combinata.entry(p, bars) -> Entry`, `combinata.exit_rule(p, bars) -> Exit`.

- [ ] **Step 1: failing tests**
  - `test_validates_choices_and_needs_an_exit`: unknown `entrata` → INVALID_ORDER; `uscita="nessuna"` with stop 0 and
    max_giorni 0 → INVALID_ORDER; `validate_params("combinata", {})` returns the defaults.
  - `test_state_machine_stop_and_time`: falling bars buy (rsi), then a close 7 % under the next open with stop 6 →
    "sell" that bar; with `max_giorni=3` "sell" on the 3rd held bar; no second "buy" until the sell bar has passed.
  - `test_engine_round_trip`: `run_backtest(..., "combinata", ...)` trades and its trade count equals the buy→sell
    pairs of `signals`.
  - `test_filters_inside`: `sma_filter` blocks the buy and the state stays flat (a later exit condition does not
    leave a phantom position).
  - `test_probes`: `strategy_types.entry("combinata", p, bars).indicator` names the piece; `exit_rule` for
    `uscita="nessuna"` has value None.
  - `test_ric_ref_attributed`: `attribution._ref("RIC-12") == "RIC-12"`.
  - `test_twins_plans_accept_combinata`: `twins.evaluate.plans_for` keeps an approved `combinata` strategy.
- [ ] **Step 2:** FAIL. **Step 3:** implement. **Step 4:** run `uv run pytest -q tests/unit/test_backtest_combinata.py
  tests/unit/test_backtest_more_strategies.py tests/unit/test_backtest_engine.py` → PASS.
- [ ] **Step 5:** commit `feat(backtest): combinata built-in type (entry × exit × filter, stop and time exit)`.

### Task 3: search space and walk-forward per-symbol results

**Files:**
- Create: `backend/src/smtrading/ricerca/spazio.py`
- Modify: `backend/src/smtrading/backtest/research.py` (`run_walk_forward` output gains `by_symbol` {sym: {pnl,
  trades}} from the OOS trades and `oos_metrics.cagr_pct` from the chained curve; additive)
- Test: `backend/tests/unit/ricerca/test_spazio.py`, `backend/tests/unit/test_backtest_research.py` (one new test)

**Interfaces:**
- Produces: `@dataclass(frozen=True) Famiglia(chiave: str, tipo: str ("messa_a_punto" | "nuova"), strategia: str,
  base: dict, griglia: dict[str, list], simboli: tuple[str, ...], valuta: str, portafoglio_id: str | None,
  genitore_ref: str | None, genitore_params: dict | None, ricetta: dict, nome: str)`.
- Produces: `famiglie_messa_a_punto(approvate: list[Approved]) -> list[Famiglia]` (daily, known type, not
  buy_and_hold/lab, ≥ 1 symbol; grid: the type's first 3 default numeric params × `FATTORI = (0.6, 0.8, 1, 1.25, 1.5)`
  around the parent's values, plus `sma_filter ∈ {0, 200}`; chiave `mp|<type>|<sorted symbols>`),
  `famiglie_nuove(panieri: list[Paniere]) -> list[Famiglia]` (every entrata × uscita × filtro ∈ {nessuno, trend,
  volatilita} per basket; piece grids from `GRIGLIE_ENTRATA` / `GRIGLIE_USCITA`; `stop_pct ∈ {0, 4, 8}`,
  `max_giorni ∈ {0, 5, 10}`; chiave `nuova|<entrata>|<uscita>|<filtro>|<paniere>`),
  `famiglia_suggerita(s: dict, panieri) -> Famiglia`,
  `@dataclass(frozen=True) Paniere(chiave: str, portafoglio_id: str, nome: str, valuta: str, simboli: tuple[str, ...])`,
  `raffina(griglia: dict, migliore: dict) -> dict` (midpoints between the best value and its grid neighbours; ints
  rounded; empty when nothing new), `differenze(strategia, prima: dict, dopo: dict) -> str` (Italian «buy_below da 30 a
  25»), `nome_candidata(f: Famiglia, params: dict) -> str`.

- [ ] **Step 1: failing tests** — `test_messa_a_punto_grid_around_parent` (RSI 14/30/70 → values ×FATTORI, all valid,
  parent included), `test_new_families_cover_pieces` (count = 6×5×3 per basket minus invalid combos; every grid point
  validates), `test_refine_midpoints`, `test_differenze_italian`, `test_wf_by_symbol_sums_to_total` (research).
- [ ] **Step 2:** FAIL. **Step 3:** implement. **Step 4:** PASS (`tests/unit/ricerca tests/unit/test_backtest_research.py`).
- [ ] **Step 5:** commit `feat(ricerca): search space (messa a punto, combinate) and WF per-symbol results`.

### Task 4: evaluation of one family (pure, pool-safe)

**Files:**
- Create: `backend/src/smtrading/ricerca/valuta.py`
- Test: `backend/tests/unit/ricerca/test_valuta.py`

**Interfaces:**
- Consumes: Task 1 `soglie`, `dsr`; Task 3 `Famiglia`, `raffina`; `research.run_param_sweep`, `research.run_walk_forward`,
  `engine.run_backtest`.
- Produces: `@dataclass Dati(barre: dict[str, list[Bar]], commissioni: dict[str, FeeRuleData], lotti: dict[str, Decimal],
  slippage_bps: int)`; `@dataclass Precedenti(n: int, somma: float, somma2: float)`;
  `@dataclass Esito(chiave: str, prove: list[dict], n: int, somma: float, somma2: float, candidato: dict | None,
  controlli: dict[str, bool | None], motivo: str | None, insufficiente: bool, combinazioni: int, secondi: float)`;
  `valuta_famiglia(f: Famiglia, dati: Dati, prec: Precedenti) -> Esito`;
  `posizioni(strategia: str, params: dict, barre: list[Bar]) -> list[int]` (0/1 per bar from the signals);
  `correlazione(a: list[int], b: list[int]) -> float` (Pearson, 0 for a constant series).
- `candidato` keys: `params`, `oos` (WF aggregate + cagr_pct + mean per OOS trade `media_operazione`), `genitore_oos`,
  `compra_tieni_oos`, `finestre_positive` "k/n", `dsr`, `sharpe`, `per_simbolo`.

- [ ] **Step 1: failing tests** (synthetic bars: a mean-reverting saw-tooth on 3 symbols, 1600 bars)
  - `test_good_family_passes_all_checks` (RSI on the saw-tooth: candidato not None, every control True,
    `n == combinazioni`).
  - `test_isolated_peak_fails_plateau` (monkeypatched sweep rows with one spike → `controlli["plateau"] is False`,
    motivo mentions «picco isolato»).
  - `test_dsr_counts_previous_tries` (same family, `Precedenti(n=100000, ...)` with high variance → `dsr` False).
  - `test_one_symbol_carries_it` (one trending symbol + two flat → `concentrazione` False).
  - `test_short_history_is_insufficient_not_dead` (200 bars → `insufficiente` True, candidato None, no exception).
  - `test_correlazione` (identical → 1, opposite → −1, constant → 0).
- [ ] **Step 2:** FAIL. **Step 3:** implement: sweep (sharpe, robust) → plateau → refine (once) → WF over the family's
  coarse grid (6 windows, 70 %, rolling, sharpe) → parent WF (grid {}) and buy_and_hold WF → DSR on the selected
  sweep Sharpe (daily, T = timeline bars, moments from its full-history equity curve, variance from prec + tonight) →
  checks in fixed order; `motivo` = Italian text of the first failed check. SMTError «not enough bars» → insufficiente.
- [ ] **Step 4:** PASS. **Step 5:** commit `feat(ricerca): evaluation of a family with the anti-luck checks`.

### Task 5: migration 0084 and models

**Files:**
- Create: `backend/migrations/versions/0084_ricerca_notturna.py`, `backend/src/smtrading/ricerca/models.py`
- Modify: `backend/src/smtrading/models.py` (import the models)
- Test: `backend/tests/integration/test_ricerca_models.py`

**Interfaces:**
- Produces tables: `ricerca_notti(notte date pk, inizio, fine, stato in_corso|completata|interrotta, famiglie int,
  combinazioni int, candidate int, secondi int, avvisi jsonb, processi int)`;
  `ricerca_famiglie(chiave varchar(200) pk, tipo, strategia, ricetta jsonb, simboli jsonb, valuta, portafoglio_id uuid
  null, genitore_ref null, prove_totali int, somma_sharpe float, somma_sharpe2 float, verdetto null|non_funziona|
  candidata|insufficiente, motivo text, verdetto_at, ultima_notte date, suggerita_da null, nota, creata_at)`;
  `ricerca_prove(id bigint identity, notte date, famiglia fk, passo grossa|fine, params jsonb, metriche jsonb,
  creata_at)` index (notte), (famiglia);
  `ricerca_candidate(id int identity, ref varchar(16) unique (RIC-n from sequence ricerca_candidate_seq), famiglia fk,
  notte date, nome, descrizione, strategia, params jsonb, simboli jsonb, valuta, genitore_ref, origine_id uuid null,
  metriche jsonb, controlli jsonb, dsr float, stato in_attesa|in_prova|proposta|ritirata|scaduta, motivo text,
  portafoglio_id uuid fk null, in_attesa_dal, in_prova_dal, proposta_at, approvata_at, reale_dal, chiusa_at,
  criteri jsonb, aggiornata_at)` with check constraint on stato.
- Produces ORM: `RicercaNotte`, `RicercaFamiglia`, `RicercaProva`, `RicercaCandidata`, `RIC_SEQ`, constant `STATI`.

- [ ] Steps: failing test (`test_tables_and_ref_sequence`: insert two candidates → refs RIC-1, RIC-2; bad stato
  refused) → FAIL → migration + models → `uv run pytest -q tests/integration/test_ricerca_models.py` PASS (also the
  existing migrations-vs-models comparison test) → commit `feat(ricerca): tables (migration 0084)`.

### Task 6: the night (container side)

**Files:**
- Create: `backend/src/smtrading/ricerca/dati.py` (loading), `backend/src/smtrading/ricerca/notte.py` (planning,
  pool loop, storing, pruning), `backend/src/smtrading/ricerca/main.py` (entry: env SMT_DATABASE_URL / SMT_REDIS_URL only)
- Modify: `docker-compose.yml` (service `ricerca`)
- Test: `backend/tests/integration/test_ricerca_notte.py`, `backend/tests/unit/ricerca/test_notte_pure.py`

**Interfaces:**
- Produces: `dati.panieri(session) -> list[Paniere]` (campaign originals via `twins.setup.campaign_originals`: held
  symbols ∪ their approved strategies' symbols with ≥ MIN_BARRE stored daily bars; crypto only if the portfolio holds
  crypto; at most MAX_SIMBOLI_PANIERE, the longest histories first); `dati.carica(session, simboli, portafoglio_id,
  oggi) -> tuple[Dati, list[str]]` (bars_1d of ANNI_STORIA years; fee rule per symbol resolved like the runner and
  converted with the last stored close of the FX pair `<A><B>` (or inverse) else kept + warning; lots from instruments;
  slippage: the portfolio's else 5).
- Produces: `notte.pianifica(session, oggi: date) -> list[Famiglia]` (messa a punto, then suggested, then new; within
  each: never tried first, then oldest `ultima_notte`; skip `non_funziona` within 30 days unless symbols changed; skip
  families with `ultima_notte == oggi`); `notte.processi(redis) -> int` (PROCESSI_CEDUTI when hash REGISTA_SCHEDA has
  `sulla_cpu` truthy or `modello` ∈ SPILL_MODELLI, else PROCESSI; Redis error → PROCESSI);
  `notte.salva(session, notte: date, f: Famiglia, esito: Esito, attive: list[tuple[str, dict, list[int]]]) -> bool`
  (one transaction: prove rows, family stats and verdict, duplicate check, candidate `in_attesa`);
  `class Notte(sessionmaker, redis, *, esecutore_factory, clock)` with `async esegui() -> RicercaNotte`;
  `notte.pota(session, oggi)` (prove older than PRUNE_GIORNI deleted).
- Executor: `multiprocessing.get_context("spawn").Pool(PROCESSI)`, `apply_async`, in-flight ≤ `processi()` re-read
  every result; at `fine_finestra` → `pool.terminate()`, night `interrotta`; tests inject a synchronous executor.

- [ ] **Step 1: failing tests**
  - unit `test_processi_yield` (fake redis: `{"modello": b"x", "sulla_cpu": b"1"}` → 2; empty → 4; error → 4).
  - integration `test_full_night_small` (seeded portfolio in an active campaign, two symbols with 1600 synthetic bars
    in bars_1d, an approved rsi_reversion; synchronous executor; clock inside the window): night `completata`,
    `ricerca_prove` rows = sum of combinations, families have `ultima_notte`, a candidate `in_attesa` with RIC ref.
  - `test_resume_same_night_skips_done_families` (run twice in the same window → second run stores nothing new).
  - `test_stops_at_window_end` (clock past 06:30 after the first family → `interrotta`, the rest untouched).
  - `test_non_funziona_skipped_for_30_days` and `test_duplicate_candidate_refused` (a candidate with the same params
    as an approved strategy → no candidate, family motivo «doppione»).
  - `test_prune_keeps_recent`.
- [ ] **Step 2:** FAIL. **Step 3:** implement; compose service:
  ```yaml
  ricerca:
    image: smtrading-backend:local
    restart: unless-stopped
    command: ["nice", "-n", "15", "python", "-m", "smtrading.ricerca.main"]
    environment: {SMT_DATABASE_URL: …, SMT_REDIS_URL: …, TZ: Europe/Rome}
    networks: [smtrading-net]
    cpus: 4
    mem_limit: 6g
    depends_on: {postgres: healthy, redis: healthy, migrate: completed}
  ```
  (no env_file: no secrets).
- [ ] **Step 4:** PASS. **Step 5:** commit `feat(ricerca): the nightly search container (resumable, yields to the GPU)`.

### Task 7: the worker side (test portfolios, judgement, proposals, real-account gate, morning report)

**Files:**
- Create: `backend/src/smtrading/ricerca/prove_vive.py` (admissions and hidden portfolios),
  `backend/src/smtrading/ricerca/giudizio.py` (criteria, proposals, retirements, `reale_dal`),
  `backend/src/smtrading/ricerca/regole.py` (engine guard), `backend/src/smtrading/ricerca/rapporto.py` (Telegram text),
  `backend/src/smtrading/ricerca/lavoro.py` (worker job `RicercaJob`)
- Modify: `backend/src/smtrading/twins/job.py` (extract `async def run_pair(twin, original, plans, notes, now) ->
  list[dict]` from `tick`, behaviour unchanged), `backend/src/smtrading/twins/setup.py` (`copy_fee_rules` public alias),
  `backend/src/smtrading/engine/service.py` (`_check_lab` also calls `ricerca.regole.check_ricerca_entry`),
  `backend/src/smtrading/worker/main.py` (supervise «ricerca notturna»), `backend/src/smtrading/admin/system_health.py`
  (the job's expected tick)
- Test: `backend/tests/integration/test_ricerca_lavoro.py`, `backend/tests/unit/ricerca/test_rapporto.py`

**Interfaces:**
- Produces: `prove_vive.ammetti(session, now) -> list[RicercaCandidata]` (expire `in_attesa` older than 30 days →
  `scaduta`; then while in_prova < 6 and admitted this Rome ISO week < 3: best DSR first → hidden portfolio via
  `create_portfolio(name=«Ricerca · <nome>» cut to 128, initial_cash=4000, EUR, risk profile and slippage of the origin
  portfolio)`, `in_totals=False`, `neurograph_export=False`, origin's fee rules copied; `in_prova_dal = now`);
  `prove_vive.piano(c: RicercaCandidata) -> Plan`.
- Produces: `giudizio.operazioni(session, qs, portafoglio_id) -> list[TradeResult]` (closed round trips from fills,
  FIFO per symbol, net of fees, in EUR at today's rate; open positions unrealised from `value_portfolio`);
  `giudizio.giudica(session, qs, today: date, now) -> list[str]` (per `in_prova`/`proposta`: `measure(...,
  holdout_mean=metriche.oos.media_operazione)`; ≥ 20 days & all met → `proposta` + `notify(kind="ricerca.proposta",
  agent_id=<CEO agent id>, payload {ref, nome, testo}` where testo is one Italian line that, for a messa a punto, suggests a `modificata` of the parent's ref (the CEO may add it as new instead)); 20+ days & net ≤ 0 & drawdown failed → `ritirata` «non funziona» (family verdict);
  stale → `ritirata` «non provata abbastanza» (< 10 trades) or «non funziona»; for `proposta`: CEO approval found in
  `signals.service.strategy_states` (approvata/modificata on the ref) → `approvata_at`; 20 trading days later with the
  criteria still met → `reale_dal`; hidden portfolio archived → `ritirata` «portafoglio archiviato»).
- Produces: `regole.check_ricerca_entry(session, portfolio, client_order_id) -> None` (FORBIDDEN «Sul conto reale una
  strategia della Ricerca notturna solo dopo il secondo periodo» for a RIC ref on a real-money portfolio without
  `reale_dal`; exits never checked).
- Produces: `rapporto.testo(notte: RicercaNotte, candidate: list[RicercaCandidata], scartate: int, proposte:
  list[RicercaCandidata]) -> str` and `RicercaJob(sessionmaker, router, redis, *, clock)` with `tick()`: admissions,
  evaluations (`TwinsJob.run_pair` with `[piano(c)]`, empty plans for `ritirata` while holding), judgement, morning
  report once per Rome day after 07:30 (`job_runs` key `ricerca.rapporto:<date>`, category `ricerca`, only when the
  night row is not `in_corso`).

- [ ] **Step 1: failing tests**
  - `test_admission_caps` (8 in_attesa → 3 admitted in a week, the highest DSR; 6 in_prova → none),
    `test_weekly_cap_resets_on_monday`, `test_waiting_list_expires_after_30_days`.
  - `test_hidden_portfolio_shape` (`hidden_portfolio_ids()` contains it; no agent; EUR 4000; fee rules copied).
  - `test_evaluation_places_next_open_order` (synthetic falling bars → a buy order source "gemello", coid with RIC ref).
  - `test_proposal_after_20_days_notifies_ceo` (fills giving 10 winning round trips → `proposta`, a Notification for
    the CEO's agent id with kind `ricerca.proposta`).
  - `test_stale_with_few_trades_not_dead` (60 days, 3 trades → «non provata abbastanza», family verdict unchanged).
  - `test_archived_hidden_portfolio_retires_candidate`.
  - `test_ric_entry_refused_on_real_before_second_period` (real-money link fake → FORBIDDEN; sell allowed; with
    `reale_dal` set → allowed).
  - `test_morning_report_once` (one outbox row category `ricerca`, top 3 only, warning line when > 10).
  - unit `test_rapporto_text` (Italian numbers «+9,4%/anno», «5 finestre su 6 positive»).
  - existing `tests/integration/test_twins_job.py` still passes (refactor).
- [ ] **Step 2:** FAIL. **Step 3:** implement. **Step 4:** PASS. **Step 5:** commit
  `feat(ricerca): test portfolios, judgement, CEO proposal, real-account gate and morning report`.

### Task 8: API and MCP tools

**Files:**
- Create: `backend/src/smtrading/ricerca/vista.py` (one builder for portal and MCP),
  `backend/src/smtrading/admin/routes_ricerca.py`, `backend/src/smtrading/mcp/tools_ricerca.py`
- Modify: `backend/src/smtrading/api/main.py`, `backend/src/smtrading/mcp/server.py` (register),
  `backend/src/smtrading/mcp/roles.py` (`get_research_candidates`: ceo, experimenter; `add_research_family`:
  experimenter), `backend/tests/unit/test_mcp_catalog_frozen.py` (new fingerprint + dated note),
  other catalog/role pin tests as they require
- Test: `backend/tests/integration/test_ricerca_api.py`

**Interfaces:**
- Produces: `vista.panoramica(session, *, stato: str | None = None) -> dict` = {notti (latest 14), candidate (all,
  newest first, each with nome, descrizione, stato, metriche, controlli, dsr, portafoglio {id, name}, criteri, date),
  attesa (in_attesa ranked by DSR), non_funziona (families with that verdict in 30 days: chiave, nome, motivo, quando),
  suggerite, soglie (the thresholds as numbers)}; `vista.suggerisci(session, dati: dict, da: str) -> RicercaFamiglia`
  (validates strategia ∈ STRATEGIES (not buy_and_hold) or combinata pieces, 1–20 symbols known, nota ≤ 300; at most
  MAX_SUGGERITE pending; INVALID_ORDER in Italian otherwise).
- Routes: `GET /api/ricerca` (require_access) → panoramica; `POST /api/ricerca/famiglie` (require_admin, audited
  `admin:ricerca_famiglia`).
- MCP: `get_research_candidates(stato: str | None = None)` read only; `add_research_family(strategia: str, simboli:
  list[str], entrata: str | None, uscita: str | None, filtro: str | None, nota: str | None)`; Italian descriptions.

- [ ] Steps: failing tests (`test_get_ricerca_shape`, `test_post_family_admin_only`, `test_mcp_tools_by_role` via
  `mcp_server` fixture: CEO lists `get_research_candidates`, not `add_research_family`) → FAIL → implement → recompute
  the frozen fingerprint deliberately → PASS (`tests/unit/test_mcp_catalog_frozen.py tests/unit/test_mcp_roles.py
  tests/unit/test_mcp_catalog.py tests/integration/test_ricerca_api.py`) → commit
  `feat(ricerca): portal API and MCP tools (get_research_candidates, add_research_family)`.

### Task 9: portal page «Ricerca notturna»

**Files:**
- Create: `web/src/api/hooks/ricerca.ts`, `web/src/pages/RicercaNotturna.tsx`, `web/src/pages/RicercaNotturna.test.tsx`
- Modify: `web/src/api/types.ts`, `web/src/routes.tsx` (`ricerca-notturna`), `web/src/components/navConfig.ts`
  (after «Sperimentatore»)

**Interfaces:**
- Consumes: `GET /api/ricerca`. Produces: page sections «Ultime notti» (date, combinazioni, durata, candidate,
  avvisi), «Candidate» (top first: nome, descrizione, fuori campione %/anno, DD, vs originale, vs compra-e-tieni,
  finestre, stato badge), «In prova» (portfolio link, days, criteria), «Lista d'attesa», «Non funziona».

- [ ] Steps: failing vitest (renders a night line «41.280 combinazioni», a candidate with «fuori campione +9,4%/anno»,
  the «Non funziona» list, empty state «Nessuna notte ancora») → FAIL → implement → `npx vitest --run
  src/pages/RicercaNotturna.test.tsx src/routes.test.tsx` PASS → commit `feat(web): «Ricerca notturna» page`.

### Task 10: verification and whole-branch review

- [ ] `cd backend && uv run pytest -q tests/unit` → all pass.
- [ ] Full integration suite `uv run pytest -q tests/integration` → all pass (report any failure by name).
- [ ] `cd web && npx vitest --run && npm run lint && npm run build` → pass.
- [ ] Fresh reviewer subagent (opus) on the whole branch diff against main; fix Critical/Important with tests;
  re-run the affected suites; commit.
