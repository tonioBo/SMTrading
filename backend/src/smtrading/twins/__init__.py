"""The rules engine of the retired «Gemelli senza agenti» (twins retired on 09/12; their job, recap, provisioning
and comparison removed on 15/12): a hidden simulated portfolio runs, every trading day, a set of approved
strategies with the backtester's rules. Today it runs the Ricerca notturna's and the Laboratorio's test portfolios.

- `core`: the run keys (`job_runs` «twins.evaluate»), the orders' source «gemello» and client order ids, and the
  structural guards that keep a twin (3 archived ones exist) away from brokers and agents.
- `calendar`: when a market's day is evaluated (after its close, trading days only).
- `evaluate`: one evaluation of a portfolio on one market and day: the backtester's signals on the closed daily
  bars, next-session orders through the normal order engine.
- `job`: `TwinsJob.run_pair`, used by `ricerca.lavoro` and `lab.prove_job`.

The test portfolios themselves are made by `portfolios.prova`.
"""
