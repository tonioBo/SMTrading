"""«Gemelli senza agenti»: for each campaign portfolio a twin, a hidden simulated portfolio
(`portfolios.twin_of_id` = the original) that runs on its own, every trading day, the
strategies the CEO approved for its original, with the backtester's rules, to compare the
agents' decisions with the rules alone.

- `setup`: the idempotent provisioning (`python -m smtrading.cli twins-setup`): one twin
  per portfolio of the open campaigns, «Gemello · <originale>», same capital at the
  campaign start and currency, same risk profile, slippage and portfolio fee rules, no
  broker link (simulated), outside the totals and the goals, no agent, exported to
  Neurograph with `ambito: gemello_senza_agenti`.
- `calendar`: when a market's day is evaluated (after its close, trading days only).
- `evaluate`: one evaluation of a twin on one market and day: the backtester's signals on
  the closed daily bars, next-session orders through the normal order engine.
- `job`: the worker job «twins».
- `compare`: original against twin (value and change since the campaign start).
"""
