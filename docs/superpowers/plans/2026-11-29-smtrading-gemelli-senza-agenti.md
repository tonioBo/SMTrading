# Gemelli senza agenti Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One hidden simulated «twin» per campaign portfolio that mechanically runs the CEO-approved strategies of its original with the backtester's rules, for an agents-vs-rules comparison.

**Architecture:** `smtrading.twins` package: twin provisioning (CLI, idempotent), a worker job that after each market's close evaluates the approved strategies of each original (signals/backtester entry-exit rules on closed daily bars) and places next-session orders on the twin through the normal order engine (simulated broker); comparison data route + portal/TV display; activity/export/flow wiring.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy, existing backtest/signals/engine modules; React 18 + TS.

**Spec:** `docs/superpowers/specs/2026-11-29-smtrading-gemelli-senza-agenti-design.md` (read whole; binding).

## Global Constraints

- Twins: hidden, simulated broker, outside totals (`total_portfolio_ids`) and goals, no `AgentPortfolio` rows, not reachable by MCP; Neurograph (oggi Sestante) export `ambito = gemello_senza_agenti`.
- Rules identical to the backtester's for the strategy (reuse its code, don't re-implement); orders for the next session; sizing as the backtester within the original's risk-profile limits; fees from the original's fee rules.
- Strategy source = CEO `strategy` decisions of the original (same resolution as `signals.service`); changes apply from the next trading day; suspended/revoked → close at next session.
- Campaign totals, goal, daily/weekly summaries unchanged; twins only in the comparison (portal campaign page, TV «Andamento della campagna», weekly report card line).
- Flow map node/links for the new path; roadmap item; activity catalog for any new unsafe route.
- Idempotent daily job (one evaluation per market per day, safe on restart); clear Italian messages; no secrets.

## Review Focus

1. Worker restart mid-day: no duplicate orders for the same day.
2. Strategy revoked on the original: twin closes its positions at the next session, opens nothing new.
3. Market holiday / half day: no evaluation on closed days, correct next session.
4. Original with no approved strategy: twin stays in cash, comparison shows it plainly.
5. A twin never appears in campaign totals, goal progress, daily summary, agent tools.

### Task 1: backend (provisioning, daily job, comparison data, export/flow/catalogs)
### Task 2: web (comparison on campaign page and TV screen) + roadmap
