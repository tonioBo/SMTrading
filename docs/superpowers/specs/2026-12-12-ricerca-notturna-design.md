# Ricerca notturna in massa (idea 12) — design

Owner: Matteo. Brainstorming 11/12/2026 23:40–00:05 (Telegram/terminal). Status: **approved by the owner 12/12 00:10** («procedi fino in fondo da solo»).

## Intent and why

The Sperimentatore today tries strategies one at a time in the Laboratorio. Matteo wants the nights used to try
**thousands of variants and new combinations**, so that in the morning there is a short list of strategies that beat
what we run today **on periods never seen while tuning them**, with every idea that failed written down so nobody
tries it again. Matteo: «anche su strategie nuove»; a candidate that passes the checks **enters a test portfolio on its
own** (fake money); real money stays his decision, as always.

## What Matteo will see

Every morning (≈07:30 Rome, on trading days and weekends alike):

- **Telegram**: the night's numbers (combinations tried, hours, how many passed) and **the top 3 candidates**, each with
  what changes in plain words («stop più largo, uscita dopo 10 giorni invece di 5»), its out-of-sample result net of
  fees and FX, and the comparison with the strategy it comes from and with buy-and-hold.
- **Portal page «Ricerca notturna»** (under Sperimentatore): every candidate of every night, the waiting list, the
  candidates in test portfolios and how they are doing, and the **«non funziona» list**: the families of ideas discarded
  and why (the Sperimentatore and the agents read it too, so the same dead idea is not retried).

```
Ricerca notturna · notte 12/12            41.280 combinazioni · 6 h 10 min · 2 candidate
┌───────────────────────────────────────────────────────────────────────────────┐
│ 1. RSI rimbalzo · stop 6% · uscita 10 g      fuori campione +9,4%/anno  DD 7% │
│    vs originale +5,1% · vs compra-e-tieni +6,8% · 5 finestre su 6 positive    │
│    stato: in prova (Ricerca 1) dal 12/12                                      │
│ 2. Rottura Donchian + filtro trend SMA200    +7,9%/anno  DD 9%   in attesa (2°)│
└───────────────────────────────────────────────────────────────────────────────┘
Non funziona (ultimi 30 giorni): incroci di medie veloci (<10) su ETF · 18 notti …
```

## Goals

1. Each night, run a large search on the daily bars we already store, with the **existing engine** (same costs,
   slippage, lots, fees per symbol, signal at close → execution at next open): no second simulator to trust.
2. Two kinds of search:
   - **Messa a punto**: around each strategy the CEO approved (`strategies.approved`), vary its parameters (stops,
     thresholds, targets, durations, filters).
   - **Strategie nuove**: combinations of existing «mattoni» — an entry rule of one type, an exit rule of another, an
     optional trend/volatility filter, a stop — expressed as a new built-in strategy type `combinata`.
3. **Severe anti-luck checks** (all must pass; constants in one module, documented):
   - walk-forward out-of-sample (the existing `backtest.research.walk_forward`), positive net result in at least 2/3 of
     the windows;
   - **plateau, not a peak**: the existing `robust` neighbour median (param_sweep) within 25 % of the candidate's own
     metric;
   - **more symbols**: positive out-of-sample on at least 60 % of the symbols of its universe (or of its sector basket),
     never carried by one symbol (max share of the total P/L of a single symbol 40 %);
   - **correction for the number of tries**: Deflated Sharpe Ratio (Bailey–López de Prado) over the night's tries of
     the same family ≥ 0.95, so «the best of 40.000» is not mistaken for skill;
   - beats the strategy it comes from (messa a punto) and buy-and-hold on the same symbols and period, net;
   - at least 30 out-of-sample trades; max drawdown ≤ 15 %;
   - **not a duplicate**: signal correlation < 0.8 with every active strategy and every candidate already queued.
4. **No fixed number per night**: every candidate that passes is kept. Expected 0–3 on a normal night; more than 10
   on one night raises a «controlli forse troppo larghi» warning in the report.
5. **Entering a test portfolio on its own**: at most **3 new candidates per week** (Monday–Sunday) and at most **6 in
   test at once** (*my call*); the rest wait in a ranked list (by deflated Sharpe), expiring after 30 days. Each one
   runs in its own **hidden simulated portfolio «Ricerca · <nome>»**, built like the twins («Gemelli senza agenti»:
   `twins.setup`/`twins.evaluate`): no agent, no broker, outside totals and goals, 4.000 € like a lab share, running
   the candidate's rules every trading day with the backtester's rules. After **20 trading days** a candidate whose
   live results respect the lab's promotion criteria (`lab.criteria`) is proposed to the CEO through the usual path
   (an LLM-free proposal in the CEO's inbox, as for the lab); one that fails them is retired and goes to «non
   funziona». **Superseded for real money by the owner's decision of 12/12 23:20, see «Owner decision 12/12 23:20».**
   From there the CEO decides alone, real money included (owner, 12/12 00:15: «non serve un mio sì,
   basta il CEO»): the same lifecycle as the lab strategies (`lab.lifecycle`: «new» on test portfolios, then
   «new_reale» on real-account portfolios after the second period without a failed night), always inside the
   existing risk limits of each portfolio (risk profile, goals' max_loss, halts, quotas) — this project changes none
   of them.

## Non-goals

- No GPU. Measured on 11/12: one backtest of 5 years on one symbol takes 12–50 ms; with 4 cores a night gives millions
  of runs, far more than the search needs. The GPU stays for the LLM and for idea 13 (machine learning), which is a
  separate project after this one.
- No new data purchases; no intraday bars (daily only for now).
- No LLM, no Claude usage: the search is pure computation (it does not touch the subscription).
- No changes to the lab cage, the lab lifecycle, the real-money path or any risk limit.

## Anti-goals (a failure even if it runs)

- «Migliaia di vincitrici» that only work on the past.
- A candidate whose description Matteo cannot understand.
- Slowing down SMTrading: orders, prices, agents and the morning jobs always come first.

## Constraints

- Runs **22:30–06:30 Rome** only, in a dedicated container `ricerca` (same image as the worker, no network except the
  DB), **at most 4 of the 6 CPU cores** (`cpus: 4`), low priority (`nice`), memory capped. It stops at 06:30 whatever
  the state and resumes the next night from where it stopped (resumable by construction: every tried combination is a
  row).
- It does not use the GPU, but it **yields** when the regista della scheda reports a model spilling onto the CPU
  (then it drops to 2 cores), so the two never fight for the CPU.
- Reads bars and the fee schedule only; never touches ledger, orders, brokers (like `research_runner`).
- Italian for every user-facing text; English for code.
- Everything stored: `ricerca_notti` (one per night: counts, times, warnings), `ricerca_prove` (one row per family ×
  parameters × universe: metrics, check outcomes — compact, pruned to 90 days except candidates), `ricerca_candidate`
  (state: in_attesa | in_prova | proposta | ritirata | scaduta, the hidden portfolio, the reasons).

## Approaches considered

| | How | Trade-off |
|---|---|---|
| **A (chosen)** | Existing exact engine, parallel on 4 CPU cores at night, smart search order | Same rules as every other backtest; millions of runs a night are enough; no new simulator to validate |
| B | New vectorised simulator on the GPU (PyTorch) as a fast first filter, finalists re-run on the exact engine | 100× faster, but a second engine whose costs/fills must match the first; the GPU is busy with the LLM; the speed is not needed |
| C | Ask the Sperimentatore (Claude agent) to propose every variant | Uses the subscription (already at 74 % this week), slow, few variants per night |

The Sperimentatore keeps its role: it can **add families to try** (a short list in the portal/MCP), and it reads the
«non funziona» list.

## Search order (my call, for the builder to refine)

1. Messa a punto of the approved strategies first (they matter most), then new combinations.
2. Coarse grid first, then refine only around plateaus (two passes), so the night is spent where results are good.
3. Families with a «non funziona» verdict in the last 30 days are skipped unless their data changed (new symbols).

## Left to the builder

- The exact `combinata` type (which entry/exit/filter pieces are combinable; probes for «Segnali»; validation).
- The worker/container wiring, the resumable queue, the pruning, the API and the page, the Telegram text.
- The DSR implementation and its tests (with a reference example from the paper).
- Migrations: next number after main's latest.

## Owner decisions recorded (11/12)

- New strategies too, not only tuning.
- No fixed number per night; Telegram shows the top 3, the portal everything; max 3 new per week into test.
- A candidate that passes enters a test portfolio on its own; after 20 trading days the CEO decides alone, real money
  included, through the lab lifecycle and inside the existing risk limits (12/12 00:15). **Superseded for real money
  by the next section.**

## Owner decision 12/12 23:20 and 23:40: real money only with Matteo's yes, up to an amount

Supersedes «the CEO decides alone, real money included» (12/12 00:15), here and in builder-check 1. The same rule, with
the same table, service, endpoint and dialog (`smtrading.consensi`), holds for the Laboratorio's LAB-n.

- **The request.** RIC-n: still approved by the CEO and the second period passed. LAB-n: the CEO's `new_reale`. Either
  only asks: a row in `consensi_reali` (one per approval / per `new_reale`) and one Telegram message to the owner.
- **The yes.** Only in the portal, by an admin with the TOTP (`POST /api/conti-reali/{ref}/si`), with a **maximum
  amount in EUR** written each time (no default); a new amount needs the TOTP again. No or revoke: `/no`, admin login.
  Who and when are stored and audited. No MCP tool or agent can write it. It falls with the approval or with
  `new_reale`: a new one needs a new yes.
- **Until then** an agent's entry on a portfolio linked to a real account is refused: for the RIC-n / LAB-n, for the
  parent the candidate tunes, for a new ref naming it or with the same type and parameters on its symbols. Test
  portfolios are unchanged; exits are never blocked.
- **The amount** is an additional limit, checked at every agent's entry and when a waiting order grows: open positions
  on all the real portfolios together (cost or market, the higher) + waiting buys + the new order. Copies and parent
  share the original's amount; what a parent had open before adopting the candidate counts in full. Price, exchange
  rate or strategy of a position unknown: refused. One order at a time per strategy (row lock).
- A revoke does not cancel orders already sent nor close positions.

## Builder-check answers (my calls, 12/12 00:20; the owner delegated technical decisions)

1. **What the CEO's approval creates.** A candidate is always a **built-in strategy** (an existing type with new
   parameters, or the new `combinata` type, which therefore must be a full member of `strategies.STRATEGIES`: «Segnali»,
   probes, twins' `plans_for`, real portfolios). The CEO approves it with an ordinary `strategy` decision, like any
   built-in strategy, on the portfolio(s) it chooses; a messa a punto is proposed as a new `RIC-n` too. Refs: `RIC-n`. There is no LLM-free inbox today: the proposal is a
   row in state `proposta`, exposed by a new read-only MCP tool `get_research_candidates` (CEO and Sperimentatore roles)
   and announced with one line in the CEO's existing SMTrading notifications; **no Paperclip writes** (the agents'
   instructions on Paperclip are changed only with the owner). The lifecycle on real accounts follows the lab rule:
   real-account portfolios only after a second period of 20 trading days without problems, inside every risk limit.
   **Owner decision (Matteo, 12/12 08:45):** a candidate that tunes an approved strategy goes through exactly the same
   trial path as a new strategy, with no shortcut to the real accounts: the proposal no longer suggests a `modificata`
   of the parent, and if the CEO still makes a `modificata` of the parent that adopts the candidate (its parameters, or
   naming its `RIC-n`), the real-account gate refuses the parent's entries on real-account portfolios until that
   candidate has completed its second period (test portfolios unaffected).
2. **Test period.** At least 20 trading days; it is proposed as soon as `lab.criteria` hold (≥ 10 closed trades, net
   P/L > 0, DD ≤ 10 % of 4.000, mean per trade ≥ half the walk-forward out-of-sample mean per trade, the stand-in for
   the lab's hold-out). Stale after **60 trading days** like the lab: retired as «non provata abbastanza» (not «non
   funziona») when it simply had too few trades; «non funziona» only on a negative result.
3. **Family** = the recipe (strategy type, or `combinata`'s entry × exit × filter pieces) × the universe, parameters
   free. The Deflated Sharpe counts **every try of the family over all nights** (cumulative), never only tonight's.
   The 30-day skip and the «non funziona» list work per family.
4. **Universe.** Messa a punto: the parent's own symbols (the universe is not varied). New combinations: one basket per
   active portfolio (its watch/holdings symbols with stored daily bars), in that portfolio's currency; crypto only in
   portfolios that hold crypto. 60 % / 40 % are measured on that basket. (Made precise on 12/12 evening: see «After the
   first night», 1.)
5. **«Beats»** = out-of-sample, net of costs, on the same symbols and windows: **higher Sharpe and higher CAGR** than the
   original (messa a punto), and **higher Sharpe** than equal-weight buy-and-hold (raw return would let almost nothing
   pass in a bull market for a long-only strategy often in cash).
6. **CPU yield.** The regista della scheda (being built on `feat/regista-scheda`) publishes its state in Redis; the
   `ricerca` container reads it (DB + Redis only). Spilling model loaded → the pool drops to 2 worker processes at
   runtime (Docker `cpus: 4` stays the ceiling). If the regista is not deployed yet: no yield, 4 processes.

## After the first night (12/12/2026 evening)

The first real night took 184 s of its 8 h: 12 families, all messa a punto, 1.254 tries. Two defects, fixed:

1. **No new combination was ever planned.** The baskets came from the portfolios of the active campaigns, and the only
   campaign was over. Now: every portfolio that is not archived, whatever the campaigns, but the Laboratorio, the twins
   and the hidden test portfolios («Laboratorio · LAB-n», «Ricerca · …», «Opzioni prova»). Its «watch» symbols are
   those of its approved strategies (watchlists belong to agents, not to portfolios); over 20 symbols the held ones
   stay first, then the longest histories. Under 3 symbols the basket is skipped with a logged reason (one symbol would
   always make more than 40 % of the result). Each symbol trades in its own currency on an equal share: exchange-rate
   moves are left out; fees and slippage are the portfolio's. A night with no new combination says why in its warnings.
2. **Two families «dati insufficienti» with long histories.** One symbol listed late (MEUD.PA 2024, IVG.MI 2022) had too
   few bars to warm up inside a window, and that stopped the whole family; a longer history alone would have made it
   worse. Now the bars before each window warm the indicators up (read, never traded); the timeline starts where 60 % of
   the symbols are warm; a symbol still cold is left out of that window without keeping an idle share, for the
   candidate, the parent and buy-and-hold alike, and still counts in the 60 % check. The history is 12 years instead of
   6 (out of sample about 8 years). No threshold changed.

**Known limit (not changed).** The sweep that picks the candidate's parameters reads the whole history, the
walk-forward's out-of-sample periods included. The checks use `oos`, where each window chooses on its past only: clean,
but it judges the family's re-tuning procedure, not the chosen parameters. `oos_parametri` (shown on Telegram and the
page) is the chosen parameters on those same periods: in sample for them, so optimistic.
