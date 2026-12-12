# Laboratorio: un portafoglio nascosto per ogni strategia, prova a regole — design

Owner: Matteo. Decided 12/12/2026 ~09:00 (terminal). Status: **approved by the owner in conversation** (choice «2»).

## Intent and why

Today every lab strategy in trial («sperimentale», at most 5) trades inside ONE shared «Laboratorio» portfolio of
20.000 €, through the agents. Each is judged on a notional 4.000 € share (`lab.criteria.SHARE_EUR`), but the cash is
shared: a losing strategy, or one holding many positions, leaves less money for the others and for later trials, and
the results contaminate each other. Matteo: a reset now and then, or a new hidden portfolio per strategy trial,
deleted at the end — «forse ha più senso un portafoglio laboratorio nuovo per ogni strategia».

Decisions (owner, 12/12):
- **One hidden portfolio per lab strategy in trial**, 4.000 €, created when it becomes «sperimentale», closed when the
  trial ends (promoted to «new», retired, rejected, stale). No periodic reset (it would break the trial's P/L history
  and the promotion criteria).
- **Option 2: the trial is run by SMTrading alone, following the strategy's own signals** (the nightly cage signals,
  `lab_signals`), with the backtester's rules — like the twins («Gemelli senza agenti») and the Ricerca notturna
  candidates. Agents no longer place orders for strategies in trial; the CEO still decides promotion/retirement from
  the results. Laboratorio and Ricerca become one trial path.

## Goals

1. For each lab strategy entering «sperimentale»: a hidden simulated portfolio «Laboratorio · LAB-n», 4.000 €, base
   EUR, profile Moderato, outside totals and goals, no broker, no agent (reuse the Ricerca/twins provisioning and
   `twins.job.run_pair`-style daily evaluation on the strategy's stored nightly signals).
2. Every trading day after the relevant close, its signals of that night are executed with the backtester's rules
   (signal at close → next open, fees per symbol, slippage, whole lots, its declared `stop_pct`).
3. `lab.criteria` measures the trial on that portfolio only (trades attributed to LAB-n there), with the 4.000 €
   share = the real capital now. Stale / promotion rules unchanged (20 trading days, ≥10 closed trades, …).
4. End of trial (new / ritirata / respinta / stale): open positions flattened at the next open, portfolio archived
   (hidden), history kept for the page.
5. The «Laboratorio» page and the TV screen show the overview as the sum of the trial portfolios (each strategy with
   its own equity line); the old shared portfolio stays read-only for its history.
6. Agents: SMTrading rejects agents' entries in the trial portfolios and no longer accepts new entries in the old
   shared Laboratorio for «sperimentale» strategies (clear Italian error message pointing to the new rule). The
   agents' Paperclip instructions that tell them to trade the Laboratorio are updated **only with the owner's OK**
   (prepared text, shown to Matteo before the deploy).
7. «new» and «new_reale» are unchanged (agents use approved lab strategies on test/real portfolios as today).
   **Owner, 12/12 23:20 and 23:40:** on real accounts `new_reale` is only the CEO's request; it takes Matteo's yes in the
   portal, with a maximum amount (see `2026-12-12-ricerca-notturna-design.md`).

## Transition (my call)

- Strategies already «sperimentale» at the switch: their new hidden portfolio starts on the switch day and their
  trial clock **restarts** from that day (the old trades were measured on shared, contaminated cash); their old open
  positions in the shared Laboratorio are left to the agents to close as today (exits always allowed), never forced.
- The old shared Laboratorio portfolio: no new entries, kept for history.

## Non-goals

- No change to the cage, the nightly signals, the lifecycle states, the promotion criteria thresholds, the
  real-account gate.
- No change to the Ricerca notturna beyond sharing code.

## Left to the builder

Provisioning hooks on lifecycle transitions, the daily job wiring (reuse the Ricerca/twins job), attribution so the
criteria read the right trades, the page/TV changes, the Paperclip instruction draft (not applied), migrations if
needed (next free number after 0084).
