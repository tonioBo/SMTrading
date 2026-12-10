# Movimenti di soldi sui conti reali: piano di implementazione

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** a loud Telegram alert, and for Alpaca an automatic ledger entry, every time money enters or leaves a real broker account.

**Architecture:** a new worker job (`brokers/cash_movements.py`, every 300 s) walks the enabled real-money links. Alpaca live: reads the cash activities through `make_live_client` + `ReadOnlyHttp`, claims each activity id in `job_runs`, matches it against existing journals or books it, and alerts. eToro live: reads the account credit and compares its change with the change of our cash on the link (two consecutive reads before alerting). Per-link state (first run done, eToro baseline, error reported) lives in a new table `cash_movement_watch`. The portal deposit/withdraw route alerts too.

**Tech Stack:** Python 3.12, SQLAlchemy async, Alembic, pytest + testcontainers, httpx MockTransport (FakeLiveBroker).

**Spec:** `docs/superpowers/specs/2026-12-10-movimenti-soldi-conti-reali-design.md`

## Global Constraints

- Broker calls only through `make_live_client` (live gate) with the adapter's client wrapped in `ReadOnlyHttp`: GET only.
- Paper/demo links and portfolios are left out (`BrokerLink.kind in {"alpaca_live", "etoro_live"}` and `live_state IS NOT NULL`).
- Each Alpaca activity is processed once: `run_job_once(session, "cash_movement", f"{link_id}:{activity_id}")` in the same transaction as its journal and alert.
- Booked only with certain amount, currency and id; any doubt → alert only.
- First run of a link: no alert per activity, everything claimed, ONE summary message listing those not found in the ledger, nothing booked.
- A read error: one message per episode (state `error_since`), never stops the other links or jobs.
- Alerts: `category="live"`, `source="system:sync"`, text starting with `MONEY_HEAD = "💶 MOVIMENTO DI SOLDI"`, added to `telegram.outbox.LOUD_LIVE_HEADS` (rings at night).
- Commit trailer: `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Decisions (not in the spec)

- Alpaca activity types read (`GET /v2/account/activities?activity_types=...`, list from docs.alpaca.markets/docs/account-activities):
  - capital: `CSD`, `CSW`, `JNLC`, `ACATC` → `deposit()` if amount > 0, `withdraw()` if < 0;
  - income: `INT`, `INTNRA`, `INTTW` → journal `INTEREST` (contra `system_interest`); `DIV`, `DIVNRA`, `DIVFEE`, `CGD` → journal `DIVIDEND` (contra `system_equity`, as corporate.actions). Signed: a negative one (withholding) takes cash out.
  - `FEE` stays with brokers.fee_activities, `CFEE` with the crypto rate: not read here.
- Target portfolio: the link's only non-archived portfolio. None or several → alert only.
- A debit the target's cash does not cover → alert only.
- Matching (a journal already in the ledger stands for the activity; claimed in `job_runs` `cash_movement_journal / <journal id>` so it stands for one activity only): any portfolio linked to the link, same journal type family (capital: DEPOSIT for +, WITHDRAWAL for −; INT*: INTEREST; DIV*: DIVIDEND), a cash line in the activity currency equal to the signed amount, journal date (New York) within `MATCH_WINDOW_DAYS = 10` of the activity date, journal not reversed (no REVERSAL row with `reversed_journal_id` = it), journals written by this job excluded (author_id `cash_movement`).
- Lookback: 30 days on every pass; the first run reads 365 days.
- eToro: `gap = credit − our cash of the link in USD` (other currencies converted with `qs.get_fx_rate`; a missing rate skips the pass). First read sets the baseline. `|gap − baseline| > tol` (tol = `cash_tolerance(ours, eur_in_usd)` of live.reconcile + 1 % of the foreign cash) with no order of the link open and sent and no broker fill on it in the last 5 minutes: the first time it is stored as pending; on the next read, still within tol of the pending gap, the alert goes with amount `gap − baseline` and baseline = gap. Otherwise baseline follows the gap. Nothing booked.
- Portal alert: `admin.routes_portfolios._cash_move`, in the same transaction, when the portfolio's link is live.

## Review Focus

- A dividend already booked as DIVIDEND (corporate module before the link, or by hand) → matched, not booked again. Test in Task 3.
- A portal deposit of the same amount two days after the CSD → matched, no second journal. Test in Task 3.
- Two portfolios on one Alpaca link → alert only, no journal. Test in Task 3.
- The Alpaca read fails twice in a row → one message only; another link is still processed. Test in Task 3.
- eToro: a buy filled at the broker and synced → no alert (ours moves with it). Test in Task 4.

---

### Task 1: Alpaca cash activities in the adapter and the fake

**Files:**
- Modify: `backend/src/smtrading/brokers/base.py` (dataclass `BrokerCashActivity`, `BrokerAdapter.cash_activities`)
- Modify: `backend/src/smtrading/brokers/alpaca_core.py` (`CASH_ACTIVITY_TYPES`, `_cash_activity`, `cash_activities`)
- Modify: `backend/src/smtrading/brokers/live/fake.py` (`alpaca_cash_activity`, route `GET /v2/account/activities`)
- Test: `backend/tests/unit/test_alpaca_cash_activities.py`

**Interfaces:**
- Produces: `BrokerCashActivity(id: str, kind: str, day: date, amount: Decimal (signed), currency: str, symbol: str | None, description: str)`; `BrokerAdapter.cash_activities(since: date) -> list[BrokerCashActivity] | None` (None: not listed); `alpaca_core.CASH_ACTIVITY_TYPES: tuple[str, ...]`; `FakeLiveBroker.alpaca_cash_activity(kind, amount, day, symbol=None) -> str` (changes cash).

- [ ] Test: parse a CSD (+500), a CSW (−200), a DIV with symbol, an activity without id or net_amount (skipped), paging by last id; the request carries `activity_types` = the joined list.
- [ ] Run: fails (no method).
- [ ] Implement; the fake filters by `activity_types`, `after`, pages like `_alpaca_activities`.
- [ ] Run: passes. Commit.

### Task 2: state table and loud head

**Files:**
- Modify: `backend/src/smtrading/brokers/live/models.py` (`CashMovementWatch`: `link_id` PK FK broker_links, `seeded_at`, `baseline_gap`, `pending_gap` Numeric(38,18), `error_since`, `updated_at`)
- Create: `backend/migrations/versions/0076_cash_movement_watch.py`
- Modify: `backend/src/smtrading/telegram/outbox.py` (`LOUD_LIVE_HEADS` += `"💶 MOVIMENTO DI SOLDI"`)
- Test: `backend/tests/unit/test_live_render.py` (loud head)

- [ ] Test `loud_at_night` true for a live row starting with the head. Fail, implement, pass. Commit.

### Task 3: the job, Alpaca part

**Files:**
- Create: `backend/src/smtrading/brokers/cash_movements.py`
- Modify: `backend/src/smtrading/portfolios/service.py` (`deposit`/`withdraw` take `author_type: str = "admin"`)
- Modify: `backend/src/smtrading/jobs/scheduler.py` (`"cash movements"`, `CASH_MOVEMENT_INTERVAL_S = 300`)
- Test: `backend/tests/integration/test_cash_movements.py`

**Interfaces:**
- Produces: `watch_cash_movements(sessionmaker, qs, *, now=None, live_http_factory=None) -> int` (journals written); `MONEY_HEAD`; `process_activity(session, link_id, link_name, activity) -> str` ("booked" | "matched" | "alert" | "seen").

Tests (fake Alpaca live link through `make_live_client(maker, lid, inner=fake.transport())`):
- [ ] first run: two old activities (one matching the portfolio's initial deposit, one INT) → no per-activity alert, one summary listing only the INT, no journal; second run with nothing new → nothing.
- [ ] after the first run: CSD +500 → DEPOSIT journal 500 USD, author_type system, cash +500, one loud alert «💶 MOVIMENTO DI SOLDI · Versamento +500,00 USD»; a re-run books nothing.
- [ ] CSW −200 → WITHDRAWAL; INT +1,23 → INTEREST; DIV +3 with DIVNRA −0,45 → DIVIDEND +3 and −0,45.
- [ ] portal DEPOSIT 300 then CSD 300 → matched, no new journal, alert says «già registrato».
- [ ] two portfolios on the link → alert only with the portal hint.
- [ ] read error twice → one message; recovered → `error_since` cleared.
- [ ] only GET requests reach the transport.

### Task 4: eToro unexplained cash

**Files:** same module; test `backend/tests/integration/test_cash_movements_etoro.py`.

- [ ] first read: baseline set, no alert; credit +250 → no alert on the first read, alert on the second «movimento di cassa non spiegato» +250,00 USD with the portal hint, nothing booked; a third read → nothing.
- [ ] a broker buy synced to our ledger → no alert.

### Task 5: portal alert

**Files:** `backend/src/smtrading/admin/routes_portfolios.py`; test in `backend/tests/integration/test_cash_movements.py` (or the admin live-deposit test file).

- [ ] deposit/withdraw on a live-linked portfolio queues one loud alert «Versamento registrato dal portale»; a paper portfolio none.

### Task 6: movement rows, switches, last read (panel backend)

Matteo's addition of 10/12 (spec «Cosa» point 4, «Pannello»).

**Files:**
- Modify: `backend/migrations/versions/0076_cash_movement_watch.py` (not deployed yet: amended) — table
  `cash_movements` (id, link_id, broker_id, kind, category, day, amount, currency, symbol, status, journal_id,
  portfolio_id, note, resolved_by, resolved_at, created_at; unique (link_id, broker_id); status in
  `registrato`, `abbinato`, `solo_avviso`, `da_registrare`, `ignorato`); `cash_movement_watch` + `last_read_at`,
  `last_outcome`, `last_error`.
- Modify: `backend/src/smtrading/brokers/live/models.py` (`CashMovement`), `brokers/cash_movements.py`
- Create: `backend/src/smtrading/admin/routes_cash_movements.py` (+ registration in the app)
- Test: `backend/tests/integration/test_cash_movements.py`, `backend/tests/integration/test_admin_cash_movements.py`

**Decisions:**
- One row per movement replaces the job_runs claims: `INSERT ... ON CONFLICT (link_id, broker_id) DO NOTHING` is the
  once-only claim; a matched journal is one no row references yet (`cash_movements.journal_id`).
- Status: booked → `registrato`; matched → `abbinato` (journal link); first run not in the ledger, auto-booking off,
  no single portfolio, cash short, archived → `da_registrare` (note = why); amount finer than cents or a currency the
  ledger cannot hold → `solo_avviso`; eToro unexplained → `da_registrare` (broker_id `etoro:<read time>`, kind
  `UNEXPLAINED`); «Registra» → `abbinato`; «Ignora» → `ignorato` with the reason.
- Category (UI type): CSD/CSW/JNLC/ACATC and eToro by sign → `versamento` / `prelievo`, except eToro which is
  `non_spiegato`; INT* → `interessi`; DIV*, CGD → `dividendo`.
- Switches: `app_settings` key `cash_movements` = `{"alerts": true, "auto_book": true}` (missing = both on).
  Alerts off: no movement alert, no first-run summary, no portal alert (the read-error notice still goes).
- API (router default: reads for every user, writes admins only):
  - `GET /api/cash-movements?link_id=&category=&limit=` newest first (day, id), limit ≤ 500;
  - `GET /api/cash-movements/status` → `{accounts: [{link_id, name, kind, last_read_at, last_outcome, last_error,
    error_since}], settings: {alerts, auto_book}}`;
  - `PUT /api/cash-movements/settings` `{alerts?, auto_book?}`;
  - `POST /api/cash-movements/{id}/register` `{portfolio_id?}` (idempotency key; the row locked; only
    `da_registrare`; capital and eToro through `portfolios.service.deposit/withdraw`, income as INTEREST /
    DIVIDEND like the job; portfolio = the given one, linked to the row's link and not archived, or the only one);
  - `POST /api/cash-movements/{id}/ignore` `{reason}` (1–300 characters; `da_registrare` or `solo_avviso`).

- [ ] Tests: rows and statuses of the job tests above; auto_book off → `da_registrare`, alerts off → no message;
  register books once (second call refused, idempotent replay returns the same journal) and the row is `abbinato`;
  ignore keeps the reason; a viewer gets 403 on the writes and 200 on the reads.

### Task 7: the page «Movimenti dei conti reali»

**Files:**
- Create: `web/src/pages/CashMovements.tsx`, `web/src/pages/CashMovements.test.tsx`, `web/src/api/hooks/cashMovements.ts`
- Modify: `web/src/api/types.ts`, `web/src/routes.tsx`, `web/src/components/navConfig.ts` («Conti e rischio»,
  `/movimenti-conti-reali`)

**Decision:** a new page, not a card on «Registro denaro reale»: that page is the append-only audit of the link
steps, in the «Sistema» group, with its own filters and CSV; the movements have their own filters, row actions,
switches and per-account status, and Matteo wants them in «Conti e rischio».

- [ ] vitest: the list with statuses in Italian and the link to the matched journal's portfolio; filters send
  `link_id` / `category`; an admin sees «Registra» (confirm dialog, POST) and «Ignora» (reason, POST) and the two
  switches (PUT); a viewer sees none of them; the accounts' last read and error.

### Task 8: roadmap and full verification

- [ ] roadmap.json item refs += this plan.
- [ ] `uv run pytest tests/unit -q`, the touched integration tests, `uv run ruff check src tests`.
