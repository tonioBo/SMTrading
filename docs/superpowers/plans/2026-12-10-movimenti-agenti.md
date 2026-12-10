# Movimenti di soldi: gli agenti se ne accorgono da soli (punto 5) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** every money movement on a real account becomes one `warning` event in the agents' feed, and a movement that changes
the account's value by at least 10% opens one Paperclip issue to the CEO.

**Architecture:** `brokers/cash_movements.py` already sees every movement (Alpaca activities, eToro deductions, portal moves,
the panel's «Registra»). A new module `brokers/cash_movement_agents.py` values the account (EUR, `value_portfolio`) and records
the event `cash.movement` in the same transaction; the movement's row keeps the values, the event id and the CEO state
(migration 0077). After each pass of the watcher, `wake_ceo` opens the due issues with the existing issue writer
(`paperclip.issues.PaperclipIssues`, the only write SMTrading makes to Paperclip: POST of the company's issues), outside any
transaction, once per row.

**Tech Stack:** Python 3.12, SQLAlchemy async, alembic, httpx, pytest + testcontainers; React + vitest.

**Spec:** `docs/superpowers/specs/2026-12-10-movimenti-soldi-conti-reali-design.md` (point 5).

## Global Constraints

- Event: type `cash.movement`, level `warning`, not sent to Telegram by the activity planner (`direct` false: the money alert
  already goes); one per movement; on the movement's portfolio (visible to the agents of that portfolio).
- `data`: `movement_id`, `link`, `portfolio`, `kind`, `category`, `amount`, `currency`, `amount_eur`, `value_before_eur`,
  `value_after_eur`, `change_pct`, `booked`, `journal_id`, `source` (`broker` | `portale` | `pannello`).
- The plain `portfolio.cash` activity is not recorded for a move that records `cash.movement` (the Redis event stays).
- CEO threshold: `abs(amount_eur) / value_before_eur >= 0.10` (a value before ≤ 0 counts as due).
- Issue: Italian, informative only; title «Versamento di 550 USD sul Portafoglio Reale Alpaca: capitale da 96 € a 602 €»;
  says it is not a request to open or close positions.
- Switch «Avvisa il CEO» (`ceo`), on by default, in app_settings `cash_movements`.
- A failure is logged and told once on Telegram (category `system`, silent); never blocks booking or alerts. Paperclip
  disabled: recorded on the row, no message.
- Migration `0077`, `down_revision = "0076"`.

## Review Focus

- A portal deposit later matched by the Alpaca job: one event, not two (the match adopts the portal's event by `journal_id`).
- A movement first `da_registrare` and then registered from the panel or the portal: one event (told at detection).
- Several portfolios on one link and the movement not booked: one event per non-archived portfolio of the link.
- Valuation failure (FX missing): the event still goes, values null, no CEO issue.
- Paperclip timeout: a retry adopts the issue by title, never a second one.

---

### Task 1: migration 0077 and model columns
**Files:** `backend/migrations/versions/0077_cash_movement_agents.py`, `backend/src/smtrading/brokers/live/models.py`,
`backend/tests/integration/test_migrations.py` (migration matches models already covers it).
Columns on `cash_movements`: `activity_id` BigInteger, `value_before_eur` / `value_after_eur` Numeric(38,18),
`ceo_status` String(16) (`null` = not due | `da_avvisare` | `avvisato` | `spento` | `non_inviato`), `ceo_issue_id` String(64),
`ceo_issue_identifier` String(64), `ceo_error` String(200), `ceo_attempts` SmallInteger default 0, `ceo_told_failure` bool.

### Task 2: the event (`brokers/cash_movement_agents.py`, `activity/mapping.py`, `events.queue_event(record=...)`)
- `account_value_eur(session, qs, link_id) -> Decimal | None`, `tell_agents(session, qs, row, *, booked, source, link_name)`
  sets the row's values, `activity_id`, `ceo_status`; `tell_portal_move(...)` for the portal (adopts a `da_registrare` row
  with the same signed amount, else creates a `portale:<journal>` row on links without a movement list (eToro), else an
  event with `journal_id` the job's match adopts).
- Tests (integration `test_cash_movement_agents.py`): booked deposit → one `cash.movement` warning with before/after/pct,
  no `portfolio.cash` activity; matched portal deposit → one event; eToro unexplained → event, `booked` false; seeding → none;
  feed visibility via `list_feed` for an agent with / without the portfolio.

### Task 3: CEO issue (`wake_ceo`) and the switch
- `find_ceo(agents)`: by name («CEO SMTrading», «CEO»), else the only agent with `role` `ceo`.
- `wake_ceo(sm, *, issues_factory=None, now=None) -> int` called at the end of `watch_cash_movements` (parameter
  `issues_factory` passed through).
- Tests: due movement → one issue to the CEO, identifier on the row, second pass none; switch off → `spento`; failure → one
  silent Telegram, retried, adoption by title after a failure; `IssuesOnlyTransport` refuses PATCH/DELETE/other POSTs (unit).

### Task 4: panel (routes + web)
- `SettingsIn.ceo`, `_dto` with `ceo_status`, `ceo_issue_identifier`; register route passes `qs` and tells the agents.
- Web: third switch «Avvisa il CEO», identifier shown on the row. Vitest in `CashMovements.test.tsx`.

### Task 5: agent instructions
- `10-appendice.md` new §C26 «Movimenti di soldi sui conti reali (`cash.movement`)»; one line in `00-regole-comuni.md` §7,
  `01-ceo.md`, `02-portfolio-manager.md`, `03-risk-manager.md`. Budget tests in `test_agent_docs_appendix.py` stay green.

### Task 6: verification
Full unit suite, the integration tests named in the task, vitest on the touched files, ruff.
