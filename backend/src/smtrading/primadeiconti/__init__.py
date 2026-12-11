"""The «prima dei conti» card (use n. 7 of the 16 GB card, spec docs/superpowers/specs/2026-12-11-prima-dei-conti-
design.md): the evening before a title held (or with a resting entry order) on a real-money portfolio reports its
results, the local model prepares an Italian card for the agents (MCP `get_earnings_brief`) and, behind its own switch,
for Matteo on Telegram. It prepares and signals, it never decides: no order, no write path into orders or risk.

- `fatti`: the facts (titles, calendar, surprises, news, documents, positions with stop and target), numbers only from
  the sources;
- `modello`: the model's summary, its numbers checked against the facts, order-like sentences refused; the text;
- `documenti`: the hook to the company documents of use n. 6 (empty while that module is absent);
- `job`: the worker job and the cards' store (`app_settings`)."""
