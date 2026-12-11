# Notizie: ripasso con il modello nuovo e lettura arricchita — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** one versioned prompt per news item that also returns an Italian `riassunto` and every `titolo` involved; news
of the same fact grouped; the provider's legal text read; a resumable nightly «ripasso» of the archive with the chosen
model; the agents, the sentinel, the podcast, the GPU page and Sestante's export reading the new fields.

**Architecture:** new columns on `news_classifications` (riassunto, titoli, simboli, titoli_scartati, corrente) plus
three tables (`news_testi`, `news_fatti`, `news_fatto_membri`) in migration 0076. «Current» becomes a per-news flag
(`corrente`: the latest `ok` row) instead of «the row of the current version», so a prompt bump never hides the old
readings while the archive is re-read. The ripasso is a third queue of `classify` (news whose current row is of an
older version), run by `NewsLlmJob` in the night window after the arrears.

**Tech Stack:** Python 3.12, SQLAlchemy async, Alembic, FastAPI, pytest + testcontainers, React + vitest.

**Spec:** `docs/superpowers/specs/2026-12-10-notizie-ripasso-arricchito-design.md` (base:
`docs/superpowers/specs/2026-12-08-notizie-modello-locale-design.md`).

## Global Constraints

- One model call per news item for the reading (prompt «A» of the spec); PROMPT_VERSION bumped to `r3-arricchito-1`.
- `riassunto`: Italian, at most 200 characters. `titoli`: list of {simbolo, ruolo, direzione};
  ruolo ∈ principale | concorrente | fornitore | cliente | acquirente | acquisito | citato; direzione ∈ positiva |
  negativa | neutra.
- Every symbol is verified like today (`rules.verify_symbol`: tags, catalog, `.MI`, BRANDS aliases); never invented;
  the unresolved are dropped and counted (`titoli_scartati`).
- Facts: deterministic pass = same normalized title, or same symbol and similar titles, within 48 h; the model only
  confirms the pairs in the doubtful band; no embeddings. A grave fact told again by other sources never re-alerts.
- Text only from legal API fields: Finnhub `summary`, Alpaca `summary`, Alpaca/Benzinga `content` only with the Alpaca
  connector's `news_content` config on (default off). No scraping of Yahoo, RSS, GDELT. HTML stripped, cut at
  `news_text_max_chars` (setting, default 1500).
- Ripasso: switch `ripasso` on the GPU page, admin only, OFF by default; Rome window 00:30–06:30 after the new and
  the arrears; resumable; panel «Adesso» with progress; never alerts. A model error leaves the old row current.
- Sentinel: alert text = riassunto, original title under it; from the principale, or a secondary with direzione
  negativa on a grave news held on a real-money account («indiretto»).
- The lab keeps reading one version (`current_version`), unchanged.
- Sestante «notizie» rows: same `id`, optional fields riassunto, titoli, fatto_id, n_fonti, giudizio {grave, direzione,
  importanza}, modello, versione, classified_at.
- Roadmap item stays `in_corso`; this plan is in its refs.
- Never run Windows binaries; no merge, push or deploy.

## Review Focus

- A prompt bump with nothing re-read yet: agents, sentinel, podcast and GPU page still see the old readings
  (corrente) — test in Task 4 (`test_old_version_stays_current_until_reread`).
- The model answering garbage during the ripasso: the old row stays current, an `errore` row is stored, the item is
  not asked again in the same version — test in Task 4.
- A secondary symbol not in the catalog or not cited in headline/text: dropped and counted — test in Task 3/4.
- The same grave fact from three sources in one round and in later rounds: one alert only — test in Task 6.
- Alpaca HTML content with scripts/entities and a huge body: stripped and cut — test in Task 2.

---

### Task 1: Migration 0076 and models

**Files:** Create `backend/migrations/versions/0076_news_ripasso.py`; modify `backend/src/smtrading/newsllm/models.py`;
test `backend/tests/integration/test_newsllm_migration.py`.

**Interfaces — Produces:**
- `NewsClassification` new columns: `riassunto: str|None (String 240)`, `titoli: list[dict]|None (JSONB)`,
  `simboli: list[str] (ARRAY String(32), default '{}', GIN index)`, `titoli_scartati: int|None (SmallInteger)`,
  `corrente: bool (default false)`; partial unique index `uq_news_classifications_corrente` on (news_id) where
  corrente.
- `NewsText` (`news_testi`): news_id PK FK news_items cascade, testo String(4000), fonte String(16) (summary|content),
  provider String(32), created_at.
- `NewsFact` (`news_fatti`): id, simbolo String(32)|None, primo_news_id FK news_items set null, prima_at, ultima_at,
  n_fonti int default 1, created_at.
- `NewsFactMember` (`news_fatto_membri`): news_id PK FK cascade, fatto_id FK news_fatti cascade (index), chiave
  String(64) (sha256 of `storico.dati.normal_title`, index), simbolo String(32)|None, published_at (index with
  simbolo), come String(8) ∈ primo|titolo|simili|modello.
- Upgrade backfills `corrente = true` on the latest `ok` row per news (classified_at, id).

- [ ] Step 1: tests `test_0076_corrente_backfilled_latest_ok` (two ok rows and a later errore row → the later ok is
  corrente), `test_only_one_current_row_per_news` (IntegrityError), `test_fact_tables` (member insert, cascade).
- [ ] Step 2: run, FAIL. Step 3: migration + models. Step 4: PASS (`uv run pytest tests/integration/test_newsllm_migration.py`).
- [ ] Step 5: commit.

### Task 2: Provider text kept (news_testi)

**Files:** modify `marketdata/types.py` (NewsItem `content: str | None = None`), `marketdata/providers/alpaca.py`
(`news_content` optional config; `include_content=true` and `content` read only when on), `storico/dati.py`
(`clean_text(raw, limit) -> str|None`, `_testo` in `news_rows_of_items` for providers TEXT_PROVIDERS = {"alpaca",
"finnhub"}, `write_news` stores the text of inserted or text-less rows in `news_testi`), `common/config.py`
(`news_text_max_chars: int = 1500`). Tests `tests/unit/test_storico_dati.py`, alpaca provider unit test,
`tests/integration/test_storico_dati.py`.

- [ ] Step 1: tests: `clean_text("<p>A &amp; B</p><script>x</script>", 5) == "A & B"`; HTML of 10 000 chars cut to the
  limit at a word; yahoo/rss items carry no `_testo`; alpaca request has `include_content` only with
  `news_content: "true"`; `write_news` keeps the text once (a second copy does not overwrite).
- [ ] Step 2–4: fail, implement, pass. Step 5: commit.

### Task 3: Prompt r3 (riassunto, titoli, text)

**Files:** `newsllm/prompt.py`, `tests/unit/newsllm/test_newsllm_prompt_rules.py`.

**Interfaces — Produces:** `PROMPT_VERSION = "r3-arricchito-1"`; `RUOLI`; `RIASSUNTO_MAX = 200`; `Titolo(simbolo,
ruolo, direzione)` frozen dataclass; `Card` gains `riassunto: str = ""`, `titoli: tuple[Titolo, ...] = ()`;
`user_message(title, tags, testo=None)`; `request_body(model, title, tags, testo=None)`; `parse_answer` reads
riassunto (spaces collapsed, cut at 200) and titoli (entries with bad ruolo/direzione dropped, symbols upper-cased,
duplicates dropped); MAX_TOKENS 450. Every FEWSHOT answer carries riassunto and titoli.

- [ ] Step 1: tests: schema requires riassunto and titoli; a 300-char riassunto is cut to 200; a titolo with ruolo
  «boh» is dropped; the text appears in the user message as «Testo:» only when given; every FEWSHOT example parses.
- [ ] Steps 2–5.

### Task 4: classify — verified titoli, corrente, three queues

**Files:** `newsllm/classify.py`, `newsllm/rules.py` (`verify_titoli`), `tests/integration/test_newsllm_classify.py`,
unit tests for `verify_titoli`.

**Interfaces — Produces:**
- `rules.verify_titoli(titoli, principale, tags, text, catalog) -> tuple[list[dict], int]`: the principale first
  (ruolo principale, the card's direzione), then each verified secondary once (`verify_symbol` on headline + text);
  returns (titoli, scartati).
- `classify.pending_news(session, version, *, mode: "giro"|"recupero"|"ripasso", now, limit)`; `queue_length`,
  `backlog_length` (arrears: no current row and no row of this version), `ripasso_length(session, version)` (a current
  row of another version, no row of this version).
- `classify_batch(sm, redis, *, mode, now, limit)` (the old `recent=` kept as an alias: True → giro, False → recupero).
- Storing an `ok` row sets it `corrente` and clears the flag on the news' other rows, in one transaction; then
  `fatti.assign` (Task 5).
- The text read from `news_testi` goes into the question.

- [ ] Step 1: tests `test_titoli_verified_and_dropped_counted`, `test_new_ok_row_becomes_current`,
  `test_old_version_stays_current_until_reread` (bump: the ripasso queue has it, arrears not),
  `test_error_in_ripasso_keeps_old_current`, `test_text_in_question`.
- [ ] Steps 2–5.

### Task 5: Facts grouping

**Files:** create `newsllm/fatti.py`; tests `tests/unit/newsllm/test_newsllm_fatti.py`,
`tests/integration/test_newsllm_fatti.py`.

**Interfaces — Produces:** `WINDOW = 48h`, `SAME_AT = 0.6`, `DOUBT_FROM = 0.3`, `MAX_DOUBTS = 3`;
`similarity(a, b) -> float` (Jaccard of normalized words of ≥3 letters or digits); `chiave(title) -> str`;
`async assign(session, news, simbolo, confirm) -> int` (fact id; existing membership kept); `confirm` an
`async (a: str, b: str) -> bool | None` (None: model not answering → not the same); `same_fact_body(model, a, b)` and
`parse_same(text) -> bool` for the confirmation question. A join updates n_fonti, prima_at/ultima_at, primo_news_id
(the earliest published).

- [ ] Step 1: tests: same normalized title 30 h apart → one fact, n_fonti 2, `come` titolo; same symbol, similarity
  ≥0.6 → same; band → model asked, yes joins / no new fact; another symbol → new fact; 49 h apart → new; older news
  joining makes it `primo`.
- [ ] Steps 2–5.

### Task 6: «Current» everywhere and the sentinel

**Files:** `newsllm/agenti.py`, `newsllm/alerts.py`, `admin/routes_gpu.py`, `podcast/fatti.py`; tests in
`tests/unit/newsllm/test_newsllm_agenti.py`, `tests/integration/test_newsllm_alerts.py`.

- `agenti.classificazione` adds riassunto, titoli, fatto_id, n_fonti; lookups filter `corrente`.
- Sentinel: candidates = this round's rows; a row whose fact already has a member with `avviso` set (or a member
  earlier in this round) is skipped; the principale as today; each secondary with direzione negativa on a final_grave
  row, held (qty ≠ 0) on a real-money account → alert `indiretto`. `render_alert(..., riassunto=None,
  indiretto_da=None)`: riassunto line, then «Titolo originale: …»; «🗞 REALE · notizia grave su X (indiretto, la
  notizia è su Y)». The feed row gets `riassunto`, `indiretto`.
- [ ] Step 1: tests `test_same_fact_alerts_once`, `test_secondary_negative_held_alerts_indirect`,
  `test_secondary_not_held_no_alert`, `test_render_alert_riassunto_then_title`.
- [ ] Steps 2–5.

### Task 7: Job — ripasso switch, night order, «Adesso»

**Files:** `newsllm/settings.py` (`ripasso` in SWITCH_NAMES, off), `newsllm/adesso.py` (lavoro `ripasso`),
`newsllm/job.py`, `admin/gpu_adesso.py`, `admin/routes_gpu.py` (SwitchesIn, `ripasso` block {fatte, da_fare,
ultima_notte}), tests `test_newsllm_job.py`, `test_gpu_adesso.py`, `test_gpu_routes.py`.

- Night tick: recupero (if on and arrears) else ripasso (if on); state `ripasso` {notte, classificate, errori,
  ultimo_at, finito}; ripasso rows never reach `sentinel_alerts`. `adesso` record `ripasso` with totale = remaining at
  the batch start + done tonight, fatti = done tonight.
- [ ] Step 1: tests `test_ripasso_off_by_default`, `test_night_runs_ripasso_after_arrears`,
  `test_ripasso_never_alerts`, `test_adesso_shows_ripasso`.
- [ ] Steps 2–5.

### Task 8: MCP news tools and agent docs

**Files:** `mcp/tools_market.py`, `mcp/tools_storico_dati.py`, `mcp/tools_datasources.py` (descriptions),
`tests/unit/test_mcp_catalog_frozen.py`, `tests/integration/test_mcp_news_classificate.py`,
`docs/paperclip-agents/10-appendice.md` (§C22), `06-news-analyst.md`.

- `get_news_history`: `symbol` also matches `c.simboli` of the current row; items deduped by fatto (first = newest
  kept, `n_fonti`); `get_news` deduped by fatto; `classificazione` carries riassunto, titoli, fatto_id, n_fonti.
- [ ] Step 1: tests `test_history_finds_secondary_symbol`, `test_history_dedups_fact`, fingerprint updated.
- [ ] Steps 2–5.

### Task 9: Podcast uses riassunto

**Files:** `podcast/copione.py` (Notizia `riassunto: str | None = None`; `riga_notizia` uses it), `podcast/fatti.py`
(reads current rows, one per fact), `podcast/narrazione.py` (item gets `riassunto`); tests `tests/unit/podcast/…`.

### Task 10: Sestante «notizie» export fields

**Files:** `storico/neurograph.py` (LEFT JOIN current row + member + fact), `tests/unit/...`/integration
`test_storico_neurograph.py`. Fields only when classified; `giudizio` {grave (final_grave), direzione, importanza}.
Note in the docstring: a day already confirmed is not sent again when re-read (the ripasso reaches Sestante only
for days sent after it).

### Task 11: GPU page web

**Files:** `web/src/api/hooks/gpu.ts`, `web/src/pages/ElaborazioniGpu.tsx`, `GpuAdesso.tsx` and tests: switch
«Ripasso dell'archivio» with confirmation, ripasso counts, riassunto under the title in the news list, `ripasso` in
«Adesso».

### Task 12: Full verification

- [ ] `uv run pytest tests/unit -q`, the integration tests touched, `cd web && npx vitest run`, `uv run ruff check`.
