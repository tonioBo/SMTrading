# Notizie lette da un modello locale — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
> Execution method chosen by the main session: **native** (one implementer, then one whole-branch review on opus).

**Goal:** a local LLM (Qwen3-4B on the Windows GPU, behind llama-swap) classifies every collected news item every 15 minutes; grave news on titles held on the real-money portfolios (REA, RIT) reach Matteo on Telegram; the classifications become the lab dataset `notizie_classificate`; an admin-only portal page «Elaborazioni GPU» shows and switches everything.

**Architecture:** a new package `smtrading.newsllm` (pure prompt/rules, a `local_llm` data-source connector, a worker job, the sentinel alerts) writes one row per news item and version into the new table `news_classifications` (migration 0073). The system sentinel watches the job's state for the «sentinella cieca» notice. The lab reads the table as a light set; the portal reads it through `/api/elaborazioni-gpu`. Every call to the model goes through the connector (gateway: rate limit, health, flow pulse) and ends fast when Windows does not answer.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy async, Alembic, httpx, pytest + testcontainers, React + TanStack Query + vitest; PowerShell 5 for the Windows script.

**Spec:** `docs/superpowers/specs/2026-12-08-notizie-modello-locale-design.md` (approved 08/12 «vai», «Scelte fatte da me» binding) + spike `…-prova.md` + the owner's additions of 08/12 evening relayed by the main session:
1. a dedicated **admin-only page «Elaborazioni GPU»** (own sidebar entry, `adminOnly`), built as cards so a future GPU job is one more card: model status (reachable, loaded/asleep, model and version, last answer), classification job (last run, queue, classified today, errors, s/news), sentinel (latest grave news, alerts sent, «sentinella cieca» state), backfill progress, filters on classified news;
2. **ON/OFF switches** on that page, with confirmation, audited, catalogued: master (= the `local_llm` connector's `enabled`), classification, sentinel alerts, nightly backfill; OFF = no work, no call to the model; **everything OFF after deploy**;
3. **«Fiume dei flussi»**: a node «Modello locale (GPU)» with its links (news → classification → sentinel/Telegram, lab dataset), pulses, display names;
4. **«Lavori notturni»**: the nightly backfill / re-classification listed with window, state and last result.

## Global Constraints

- Connector name `local_llm`, label «Modello locale», born **OFF**; config (all optional): `base_url` (default `http://host.docker.internal:8091`), `model` (default `qwen3-4b-instruct-2507`), `timeout_s` (default 60). Connect timeout 3 s.
- The model never decides trading: text of every alert ends «Informazione, non un ordine.»
- Round every **15 minutes** (`ROUND_S = 900`), at most **`ROUND_MAX = 60`** news per round, newest first, news first seen in the last **48 h**.
- Unreachable model / timeout / rate-limited: the round stops at the first failure, logs one `info` line, no exception out of the job, no ERROR log (the sentinel counts ERROR records).
- Alerts only for: (grave_modello OR grave_regola) AND verified symbol AND an open position (qty ≠ 0) in `real_money_portfolio_ids()` AND `published_at ≥ now − 24 h`; **at most one alert per symbol every 6 h**, later grave news of the same symbol go into one summary message at the next round; night silence is the sender's existing quiet hours (nothing to add).
- «Sentinella cieca»: model unreachable > **2 h** while NYSE or MTA is open → one notice, no reminders, one «di nuovo attiva» on return; nothing while both markets are closed.
- Lab: set `notizie_classificate`, `known_at = max(published_at, first_seen_at) + 15 min`, only the current version (prompt version + configured model).
- Backfill window **00:30–06:30 Europe/Rome**, `BACKFILL_BATCH = 15` news per worker tick (60 s), only when its switch is on.
- Agents get **no new MCP tool**; the frozen fingerprint changes only for the `run_lab_backtest` description (new set), with its dated note.
- Copy in Italian, code/comments in English (repo style). Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Never push, merge, deploy, run anything on Windows.

## Review Focus

1. **Windows off / Bitdefender kills llama-swap mid-round**: the round must stop at the first `ConnectError`/timeout in ≤ connect timeout, keep the rest of the queue, write `unreachable_since` once, never raise; pinned by `test_round_stops_at_first_failure_and_keeps_queue`.
2. **Wrong provider tag (Tesla downgrade tagged BNP.PA)**: model says TSLA, tag says BNP.PA → verified TSLA only if TSLA is in the catalog and cited; never BNP.PA; pinned by `test_verify_free_symbol_beats_wrong_tag` and `test_verify_rejects_invented_ticker_not_cited` (Ducommun → DUK refused).
3. **The same story from four sources** (4 BNP/Tesla headlines in one round): exactly one alert, the other three in the next round's summary; pinned by `test_one_alert_per_symbol_per_6h_rest_in_summary`.
4. **Backfill after a long shutdown**: news older than 24 h classified but never alerted; pinned by `test_no_alert_for_news_older_than_24h`.
5. **Model answer not valid JSON / wrong enum** (schema off after a llama-swap filter): an `errore` row, counted, not retried every round, never in the lab; pinned by `test_bad_answer_is_an_error_row`.

---

## File Structure

Backend (`backend/src/smtrading/`):
- `newsllm/__init__.py` — package doc.
- `newsllm/models.py` — `NewsClassification` ORM (table `news_classifications`).
- `newsllm/prompt.py` — PROMPT_VERSION, SYSTEM, FEWSHOT (round 2, free symbol), `TIPI`, `request_body`, `parse_answer`.
- `newsllm/rules.py` — `GRAVE_KW`, `rule_grave`, `name_core`, `cited`, `verify_symbol`.
- `newsllm/client.py` — `LocalLlm` data source (registered), `LlmUnavailable`.
- `newsllm/settings.py` — switches/state keys in `app_settings`, `current_version`, `load_switches`, `save_switches`, `load_state`, `save_state`.
- `newsllm/classify.py` — `pending_news`, `classify_batch` (one round or backfill batch).
- `newsllm/alerts.py` — `sentinel_alerts` (alerts + summary), `render_alert`, `render_summary`.
- `newsllm/job.py` — `NewsLlmJob` worker job.
- `admin/routes_gpu.py` — `/api/elaborazioni-gpu` (GET, GET /notizie, PUT /interruttori).
- `migrations/versions/0073_news_classifications.py`.
- Modify: `connectors/service.py`, `models.py`, `worker/main.py`, `admin/system_health.py`, `api/main.py`, `useractivity/catalog.py`, `sentinel/engine.py`, `sentinel/checks.py`, `sentinel/job.py`, `lab/data.py`, `lab/declaration.py`, `mcp/tools_lab.py`, `flow/map.py`, `flow/pulses.py`, `flow/events.py`, `telegram/outbox.py`, `nightjobs/jobs.py`, `datasources/__init__.py` (import), `lab/cage/smt_lab/data.py`, `docs/paperclip-agents/11-sperimentatore.md`.

Web (`web/src/`): `api/hooks/gpu.ts`, `pages/ElaborazioniGpu.tsx` (+ test), `routes.tsx`, `components/Sidebar.tsx`, `lib/health.ts`, `pages/Connectors.tsx` (field labels).

Windows (`tools/windows/llm/`): `config.yaml`, `install.ps1`, `README.md`.

---

### Task 1: Table, migration, connector row

**Files:** Create `newsllm/__init__.py`, `newsllm/models.py`, `migrations/versions/0073_news_classifications.py`; Modify `models.py`, `connectors/service.py`; Test `tests/integration/test_newsllm_migration.py`.

**Interfaces — Produces:** `NewsClassification` with columns
`id BigInteger pk`, `news_id BigInteger FK news_items.id ON DELETE CASCADE`, `version String(96)`, `model String(128)`, `esito String(8)` ('ok'|'errore'), `simbolo_modello String(32)?`, `simbolo String(32)?` (verified), `tipo String(32)?`, `direzione String(16)?`, `importanza SmallInteger?`, `grave_modello Boolean default false`, `grave_regola Boolean default false`, `motivo String(200)?`, `errore String(300)?`, `seconds Numeric?`, `classified_at timestamptz server_default now()`, `avviso String(16)?` ('inviato'|'in_riepilogo'|'riepilogato'), `avvisato_at timestamptz?`; `UniqueConstraint(news_id, version, name="uq_news_classifications_news_version")`, indexes `ix_news_classifications_classified_at(classified_at)`, `ix_news_classifications_version_simbolo(version, simbolo)`, CheckConstraints on esito and avviso. Migration 0073 (down 0072) creates it and inserts `connectors` row `('local_llm', false, 'unknown') ON CONFLICT DO NOTHING`; downgrade drops both.
`connectors.service.DATA_SOURCE_CONNECTORS` gains `"local_llm"`, `DATA_SOURCES_BORN_OFF` gains it.

- [ ] Step 1: test `test_migration_creates_table_and_connector_off` (alembic head == "0073"; `local_llm` row enabled false; inserting two rows with same (news_id, version) raises IntegrityError). Run it alone, see FAIL.
- [ ] Step 2: implement model + migration + seed lists; run the test, PASS; run `tests/integration/test_migrations*.py` (autogenerate comparison) one file at a time, PASS.
- [ ] Step 3: commit `feat(newsllm): news_classifications table and local_llm connector row (0073)`.

### Task 2: Prompt and rules (pure)

**Files:** Create `newsllm/prompt.py`, `newsllm/rules.py`; Test `tests/unit/newsllm/test_prompt.py`, `tests/unit/newsllm/test_rules.py`.

**Interfaces — Produces:**
- `PROMPT_VERSION = "r2-libero-1"`; `TIPI` (11, spike order); `DIREZIONI = ("positiva","negativa","neutra")`.
- `request_body(model: str, title: str, tags: list[str]) -> dict` — `/v1/chat/completions` body: `model`, `messages` = system + 10 few-shot pairs + user, `temperature 0`, `max_tokens 150`, `response_format {"type":"json_schema","json_schema":{"name":"scheda","schema":SCHEMA}}`. Few-shot = spike `classify2.py` round 2 with the symbol **free**: system says «simbolo: il ticker della società di cui parla principalmente la notizia (borse europee col suffisso, es. UCG.MI, BNP.PA); null se non parla di una società. Le etichette della fonte possono essere sbagliate»; the Delta/AIR.PA example answers `"simbolo": "DAL"`; user message `Titolo: …\nEtichette della fonte: A, B` (or `nessuna`). Schema: `simbolo {"type":["string","null"],"maxLength":16}`, the rest as the spike.
- `Card` (frozen dataclass): `motivo, simbolo, tipo, direzione, grave, importanza`.
- `parse_answer(text: str) -> Card` raising `ValueError` on bad JSON / enum / importanza ∉ {1,2,3} / motivo cut to 200.
- `rule_grave(title: str, card: Card, verified: str | None) -> bool` — spike `GRAVE_KW` plus soft keywords `warning|slash\w*|plunge\w*|tumbl\w*` **only with** `direzione == "negativa"`; true also when negativa + verified + tipo ∈ {stime_guidance, capitale_dividendi, legale_regolatorio}.
- `verify_symbol(model_symbol: str | None, tags: list[str], title: str, catalog: dict[str, str]) -> str | None` — `catalog` maps candidate symbol → instrument name. Order: (1) symbol in tags → it; (2) a tag whose base (before `.`) equals the symbol → the tag (keeps `.MI`); (3) the symbol, else symbol+`.MI`, present in `catalog` and `cited(title, sym, name)` → it; else None.
- `name_core(name: str) -> str` (lowercase, punctuation out, corporate suffixes out: inc, corp, corporation, co, company, ltd, plc, spa, s p a, nv, sa, ag, se, group, holding(s), class a/b/c, the); `cited(title, symbol, name) -> bool`: base ticker as a whole word, case-sensitive, length ≥ 2 (≥ 3 for all-letter tickers that are English words in `COMMON_WORDS`: A, ON, IT, ALL, ARE, NOW, CAR, BIG, LOW, OPEN, …), or the whole name core as a phrase, or its first word when ≥ 4 letters and not in `GENERIC_WORDS` (bank, first, american, general, united, national, global, international, energy, capital, financial, health, digital, new, power, royal).

- [ ] Step 1: tests (all with spike titles):
  - `test_body_has_free_symbol_schema_and_ten_examples` (`len(messages) == 22`, schema simbolo type list, `model` passed).
  - `test_parse_answer_valid_and_invalid` (valid card; `"importanza": 4` → ValueError; not JSON → ValueError).
  - `test_rule_grave_keywords` (`"BNP Paribas cuts Tesla to Underperform"` → True; `"Stellantis taglia le stime 2026"` → True; `"BNP Paribas Sends Brutal Warning on Tesla Stock"` negativa → True, neutra → False; `"Coca-Cola sponsors youth soccer"` → False).
  - `test_verify_free_symbol_beats_wrong_tag` (TSLA, tags ["BNP.PA"], title Tesla…, catalog {"TSLA": "Tesla, Inc."} → "TSLA").
  - `test_verify_rejects_invented_ticker_not_cited` (DUK, title «Ducommun: 3 Key Takeaways…», catalog {"DUK": "Duke Energy Corporation"} → None).
  - `test_verify_keeps_mi_suffix` (STLA, tags ["STLA.MI"] → "STLA.MI"; ISP, no tags, catalog {"ISP.MI": "Intesa Sanpaolo"}, title «Intesa Sanpaolo …» → "ISP.MI").
  - `test_verify_not_in_catalog_nor_tags` → None; `test_cited_generic_first_word_not_enough` («Bank of America Corporation» vs «Bank stocks fall» → False; vs «Bank of America raises…» → True).
- [ ] Step 2: run, FAIL. Step 3: implement. Step 4: run, PASS. Step 5: commit `feat(newsllm): round-2 prompt with free symbol, grave rule and symbol check`.

### Task 3: The `local_llm` connector

**Files:** Create `newsllm/client.py`; Modify `datasources/__init__.py` (import `smtrading.newsllm.client` for registration), `flow/map.py` (`DATA_SOURCE_LABELS["local_llm"] = "Modello locale"`), `web/src/pages/Connectors.tsx` (`FIELD_LABELS.local_llm`); Test `tests/unit/newsllm/test_client.py`, update guard tests if they assert hubs.

**Interfaces — Produces:**
- `class LlmUnavailable(SourceError)`.
- `@register class LocalLlm(DataSource)`: `name="local_llm"`, `label="Modello locale"`, description «Modello linguistico sul PC di casa (GPU, llama-swap): legge e classifica le notizie; acceso dalla pagina Elaborazioni GPU», `capabilities={"lettura notizie"}`, `optional_config_fields=("base_url","model","timeout_s")`, `default_rate_limit_per_min=60`.
  - properties `base_url`, `model`, `timeout_s` (config or defaults; a bad `timeout_s` → default).
  - `async chat(body: dict) -> tuple[str, float]` — POST `{base}/v1/chat/completions`, `httpx.Timeout(timeout_s, connect=3.0)`, `admit()` first; returns (content, seconds). Any `httpx.HTTPError`, status ≥ 400, missing `choices[0].message.content` → sets `outcome=(False, short)` and raises `LlmUnavailable` (plain Italian, no URL).
  - `async running() -> dict` — GET `{base}/running` (2 s total, not counted as a request): `{"raggiungibile": True, "caricato": bool|None}`; `caricato` = any item of `body["running"]` whose `model`/`name` equals `self.model`; unknown shape → None. Failure → `{"raggiungibile": False, "caricato": None, "errore": "…"}` (no raise).
  - `async health_check()` — GET `{base}/health` (llama-swap answers without loading the model).
  - Never uses `DataSource._get` (no «raccolta» copy to Sestante).

- [ ] Step 1: tests with `httpx.MockTransport`: `test_chat_returns_content_and_seconds`, `test_chat_connect_error_is_unavailable_fast` (transport raises `httpx.ConnectError` → `LlmUnavailable`, outcome False), `test_running_loaded_and_asleep` (`{"running":[{"model":"qwen3-4b-instruct-2507","state":"ready"}]}` → caricato True; `{"running":[]}` → False), `test_running_unreachable_never_raises`, `test_defaults_and_bad_timeout`.
- [ ] Step 2–4: FAIL, implement, PASS; run `tests/unit/test_flow_map.py tests/unit/test_flow_connector_nodes.py tests/unit/test_flow_families.py` (guards: label present, `DATA_SOURCE_CONNECTORS == DATA_SOURCES`).
- [ ] Step 5: commit `feat(newsllm): local_llm connector (llama-swap, off by default)`.

### Task 4: Switches, state, version

**Files:** Create `newsllm/settings.py`; Test `tests/integration/test_newsllm_settings.py`.

**Interfaces — Produces:**
- `SWITCHES_KEY = "newsllm.switches"`, `STATE_KEY = "newsllm.state"`, `SWITCH_NAMES = ("classificazione", "sentinella", "recupero")`.
- `async load_switches(session) -> dict[str, bool]` — `{"modello": connector.enabled, **{n: bool(stored.get(n, False))}}` (missing row → all False).
- `async save_switches(session, changes: dict[str, bool]) -> dict[str, bool]` — `modello` sets the connector's `enabled` (`update_connector`), others upsert the JSON.
- `async model_config(session) -> tuple[str, str, float]` (base_url, model, timeout_s) from the connector config with defaults.
- `def version_of(model: str) -> str` = `f"{PROMPT_VERSION}|{model}"`; `async current_version(session) -> str`.
- `async load_state(session) -> dict` / `async save_state(session, state: dict)` (upsert; plain JSON).

- [ ] Steps: test `test_switches_default_off_and_master_is_connector` (fresh DB: all False; save modello True → connector enabled; save classificazione True → stored, others still False), `test_current_version_follows_configured_model`; FAIL → implement → PASS → commit `feat(newsllm): switches and state in app_settings`.

### Task 5: Classification round

**Files:** Create `newsllm/classify.py`; Modify `flow/pulses.py` (`NEWS_LLM = "news_llm"`); Test `tests/integration/test_newsllm_classify.py`.

**Interfaces — Consumes:** Tasks 1–4. **Produces:**
- `async pending_news(session, version: str, *, recent: bool, now: datetime, limit: int) -> list[NewsRow]` — no row of `version`; `recent=True`: `first_seen_at >= now - 48h`; `False`: older; order `published_at desc, id desc`.
- `async queue_length(session, version, now) -> int` (recent only).
- `@dataclass BatchResult: classified: int, errors: int, unreachable: bool, error: str | None, seconds: list[float], rows: list[int]` (ids of new `ok` rows).
- `async classify_batch(sessionmaker, redis, *, recent: bool, now: datetime, limit: int) -> BatchResult` — opens the connector through `gateway.prepare_source` / `use_source` (disabled → `unreachable=False, error="spento"`, nothing done); for each news: `request_body` → `chat` → `parse_answer` (ValueError → `errore` row) → catalog lookup (`select Instrument.symbol, Instrument.name where symbol in {S, S+".MI"}`) → `verify_symbol` → `rule_grave` → insert row (`ON CONFLICT (news_id, version) DO NOTHING`), one commit per news. First `LlmUnavailable`/`SMTError` from the gateway → stop, `unreachable=True`, `error=str`. Adds `pulses.add(redis, NEWS_LLM, "nuove"|"recupero", ok=…, n=classified)` once at the end when > 0 or on failure.

- [ ] Step 1: tests (fake transport via `gateway.client_factory` monkeypatched to an `httpx.AsyncClient(transport=MockTransport)`; seed news rows and instruments):
  - `test_round_classifies_newest_first_and_writes_rows` (3 news, limit 2 → the 2 newest; fields stored; `simbolo` verified; `seconds` set).
  - `test_round_stops_at_first_failure_and_keeps_queue` (first call ok, second ConnectError → classified 1, unreachable True, third news still pending; no exception).
  - `test_bad_answer_is_an_error_row` (content `"non json"` → esito errore, errors 1, the news not pending any more).
  - `test_connector_off_makes_no_call` (transport counting calls == 0).
  - `test_backfill_takes_only_older_news` (recent=False ignores news seen < 48 h ago).
- [ ] Steps 2–5: FAIL → implement → PASS → commit `feat(newsllm): classification round through the local_llm connector`.

### Task 6: Sentinel alerts on the real-money holdings

**Files:** Create `newsllm/alerts.py`; Modify `telegram/outbox.py` (`ORIGINS` + `"gpu"`); Test `tests/integration/test_newsllm_alerts.py`, `tests/unit/newsllm/test_alert_text.py`.

**Interfaces — Produces:**
- `ALERT_EVERY = timedelta(hours=6)`, `MAX_AGE = timedelta(hours=24)`, `SOURCE = "system:gpu"`.
- `async sentinel_alerts(session, row_ids: list[int], *, now, tz) -> dict` → `{"avvisi": n, "riepilogo": m}`: first sends the pending summary (rows `avviso='in_riepilogo'` → one message `render_summary`, rows → `riepilogato`); then for the given rows that are grave, verified, `published_at >= now - MAX_AGE`, held (Position qty ≠ 0, portfolio in `real_money_portfolio_ids()`): grouped by symbol, if the symbol has an `inviato` row with `avvisato_at >= now - ALERT_EVERY` → all `in_riepilogo`; else the newest gets one alert (`inviato`, `avvisato_at=now`) and the rest of the group `in_riepilogo`. Messages via `enqueue(…, source=SOURCE, category=LIVE_CATEGORY, level="warning")`.
- `render_alert(news, row, holdings: list[tuple[str, Decimal, Decimal | None]], tz) -> str` — exact layout:
  ```
  🗞 REALE · notizia grave su {SIMBOLO}
  {titolo ≤ 300}
  {PORTAFOGLIO}: {qty} in posizione, {±x,y}% (or «risultato non disponibile»)
  Tipo: {tipo con spazi} · {motivo}
  {link}
  Informazione, non un ordine.
  ```
  result % = `(mark − avg) / avg × 100 × sign(qty)` from `marketdata.cache.read_quote` + `valuation.service.mark_price` (no provider call; missing quote → None).
- `render_summary(items) -> str` — «🗞 Altre notizie gravi già segnalate (ultime 6 ore):» + one line per news `• {SIMBOLO}: {titolo ≤ 160}`, cut under 3800 chars.

- [ ] Step 1: tests: `test_alert_for_grave_news_on_real_holding` (REA real link fixture: one outbox row, category live, source system:gpu, text contains «Informazione, non un ordine.»), `test_one_alert_per_symbol_per_6h_rest_in_summary` (4 grave TSLA rows → 1 alert, 3 `in_riepilogo`; next call → 1 summary with 3 lines), `test_no_alert_for_news_older_than_24h`, `test_no_alert_without_verified_symbol_or_not_held_or_paper_portfolio`, `test_render_alert_layout`.
- [ ] Steps 2–5: FAIL → implement → PASS → commit `feat(newsllm): grave-news alerts on the real-money holdings`.

### Task 7: The worker job

**Files:** Create `newsllm/job.py`; Modify `worker/main.py`, `admin/system_health.py` (`JOB_INTERVALS["notizie modello locale"] = 60`, in `GATED_JOBS`), `web/src/lib/health.ts` (label «Notizie: modello locale (GPU)»); Test `tests/integration/test_newsllm_job.py`, update `tests/unit/test_system_health.py` if it enumerates jobs.

**Interfaces — Produces:** `class NewsLlmJob(sessionmaker, redis, *, clock=…, tz=None, check_s=CHECK_S)` with `run()` (loop: `tick`, `job_tick`, sleep; never raises) and `async tick() -> dict | None`:
1. switches; master off → return None (no call).
2. probe `running()` (through `prepare_source`/`use_source`) → state `modello {raggiungibile, caricato, controllato_at}`; reachable → `unreachable_since = None`, unreachable → set once.
3. classificazione on and `now − last_round_at ≥ ROUND_S` → `classify_batch(recent=True, limit=ROUND_MAX)`; state `ultimo_giro {at, classificate, errori, secondi_medi, esito}`, `last_round_at`; answers → `ultima_risposta=now`, `unreachable_since=None`; failure → `unreachable_since` kept/set, `ultimo_errore`. If sentinella on → `sentinel_alerts(new ok ids)`; counts into state `avvisi_oggi`.
4. recupero on and Rome time in [00:30, 06:30) and the last round did not fail → `classify_batch(recent=False, limit=BACKFILL_BATCH)`; state `recupero {notte (Rome date), classificate, errori, ultimo_at, finito (nothing left)}`.
5. save state. Constants: `CHECK_S = 60`, `ROUND_S = 900`, `ROUND_MAX = 60`, `BACKFILL_BATCH = 15`, `BACKFILL_FROM, BACKFILL_TO = time(0, 30), time(6, 30)`.

- [ ] Step 1: tests (clock injected, fake transport): `test_master_off_no_call`, `test_round_every_15_minutes` (tick at t0 rounds, t0+5 min no round, t0+15 min rounds), `test_unreachable_sets_since_once_and_clears_on_answer`, `test_backfill_only_in_window_and_when_on`, `test_alerts_only_when_sentinel_on`.
- [ ] Steps 2–5: FAIL → implement + register `supervise("notizie modello locale", lambda: gated(gate, lambda: NewsLlmJob(sessionmaker, redis).run()))` → PASS (+ `tests/unit/test_system_health.py`) → commit `feat(newsllm): 15-minute worker job with nightly backfill`.

### Task 8: «Sentinella cieca»

**Files:** Modify `sentinel/engine.py` (Finding `remind: bool = True`, `resolved_title: str | None = None`; KIND_LABELS `"newsllm": "Sentinella notizie"`), `sentinel/checks.py` (`newsllm_findings`), `sentinel/job.py` (guarded check «notizie», kinds `("newsllm",)`); Test `tests/unit/test_sentinel_engine.py` (+), `tests/unit/test_sentinel_newsllm.py`.

**Interfaces — Produces:**
- engine: an open entry stores `remind` and `resolved_title`; no reminder when `remind` is False; the resolved line is `🟢 {resolved_title} (ferma per {ago})` when set.
- `BLIND_AFTER = timedelta(hours=2)`; `newsllm_findings(switches: dict, state: dict, markets_open: bool, now, tz) -> list[Finding] | None`: master or classificazione off → `[]`; `unreachable_since` None → `[]`; unreachable but markets closed → `None` (not covered: an open notice stays, none starts); unreachable ≥ 2 h and a market open → `[Finding(key="newsllm:cieca", kind="newsllm", title=f"sentinella notizie ferma: modello locale non raggiungibile da {HH:MM}", level="warning", remind=False, resolved_title="Sentinella notizie di nuovo attiva")]`; < 2 h → `[]`.
- `markets_open(now)` = `market_status("NYSE", now).is_open or market_status("MTA", now).is_open`.

- [ ] Step 1: tests: `test_no_reminder_when_remind_false`, `test_resolved_title_line`, `test_blind_after_2h_market_open`, `test_blind_not_started_market_closed_and_kept_open`, `test_back_active_resolves`, `test_switched_off_resolves_nothing_started`.
- [ ] Steps 2–5 → commit `feat(sentinel): «sentinella cieca» notice for the local model`.

### Task 9: Lab dataset `notizie_classificate`

**Files:** Modify `lab/data.py`, `lab/declaration.py` (SETS + `"notizie_classificate"`), `lab/cage/smt_lab/data.py` (LIGHT), `mcp/tools_lab.py` (description), `tests/unit/test_mcp_catalog_frozen.py` (new fingerprint + dated note), `docs/paperclip-agents/11-sperimentatore.md`; Test `tests/integration/test_lab_job_data.py` (+ case), `tests/unit/test_lab_declaration.py`, `lab/cage/tests/test_cage.py` if it lists sets.

**Interfaces — Produces:** `news_class_known_at(published_at, first_seen_at) -> datetime` = `max(...) + timedelta(minutes=15)`; `_NEWSCLASS_WHERE` = join `news_items n` / `news_classifications c` on `c.news_id = n.id`, `c.version = :v`, `c.esito = 'ok'`, `n.published_at` in `[a, b)`, and (`c.simbolo = ANY(:u)` OR `n.symbols && :u` OR `c.simbolo IS NULL`); `:v` = `newsllm.settings.current_version(session)`. Columns: `published_at, title, source, provider, symbols, simbolo, simbolo_modello, tipo, direzione, importanza, grave_modello, grave_regola, grave (or), motivo, versione, known_at`.

- [ ] Step 1: tests: `test_news_class_known_at` (published 10:00, seen 10:05 → 10:20; backfill seen months later → seen + 15 min), integration `test_notizie_classificate_only_current_version` (two versions stored, only the current one in the parquet, known_at as above), declaration accepts the set.
- [ ] Steps 2–5 → update fingerprint on purpose (note: «08/12/2026 (spec notizie-modello-locale): run_lab_backtest describes the set notizie_classificate; no new tool, schema unchanged») → commit `feat(lab): notizie_classificate dataset`.

### Task 10: Admin API «Elaborazioni GPU»

**Files:** Create `admin/routes_gpu.py`; Modify `api/main.py`, `useractivity/catalog.py` (`"system.gpu_switches": "Elaborazioni GPU: interruttori"`, `("PUT", "/api/elaborazioni-gpu/interruttori")`); Test `tests/integration/test_gpu_routes.py`.

**Interfaces — Produces** (router prefix `/api/elaborazioni-gpu`, `require_admin`):
- `GET ""` → `{interruttori: {modello, classificazione, sentinella, recupero}, modello: {indirizzo, nome, versione, raggiungibile, caricato, controllato_at, ultima_risposta, irraggiungibile_da, ultimo_errore}, classificazione: {ultimo_giro, in_coda, oggi, errori_oggi, gravi_oggi, secondi_per_notizia, ogni_minuti: 15, massimo_per_giro: 60}, sentinella: {cieca: "attiva"|"ferma"|"spenta", da, avvisi_oggi, ultime_gravi: [NewsDto ×10]}, recupero: {fatte, da_fare, finestra: "00:30–06:30", ultima_notte}}` — counts of today in Rome time for the current version; nothing calls the model.
- `GET "/notizie"` query `tipo?, direzione?, grave? (bool), simbolo?, limit (1–200, default 50), prima_di? (id)` → `{items: [NewsDto], prossimo: id|null}`; `NewsDto = {id, news_id, titolo, link, fonte, pubblicata, simbolo, simbolo_modello, etichette, tipo, direzione, importanza, grave_modello, grave_regola, motivo, avviso, classificata}`; bad tipo/direzione → 422 via `_invalid`.
- `PUT "/interruttori"` body `{modello?, classificazione?, sentinella?, recupero?}` (StrictBool, at least one) → as GET; `write_audit(method="admin:elaborazioni_gpu", params={"by": email, **changes})`.

- [ ] Step 1: tests: `test_get_defaults_all_off`, `test_put_switches_audited_and_master_drives_connector`, `test_list_filters_and_paging`, `test_non_admin_forbidden`, the catalog coverage test (`tests/unit/test_catalog.py` / route coverage) passes.
- [ ] Steps 2–5 → commit `feat(admin): Elaborazioni GPU API with switches`.

### Task 11: «Fiume dei flussi»

**Files:** Modify `flow/map.py` (STATIC_NODES `"gpu": {"label": "Modello locale (GPU)", "kind": "core", "column": 3, description}`; STATIC_LINKS `("sp","gpu")`, `("gpu","tg")`; `connector_hub("local_llm") == "gpu"`, `CONNECTOR_HUBS` + gpu), `flow/events.py` (`NEWS_LLM` pulse → path `["gpu","sp"]`, hop «classificate: N notizie» / «recupero: N notizie classificate» / «modello non raggiungibile»), `web` nothing if columns are generic; Test `tests/unit/test_flow_map.py` (+ node/links/origin), `tests/unit/test_flow_connector_nodes.py` (hub of local_llm is gpu, others ds).

- [ ] Steps: tests `test_gpu_node_links_and_origin`, `test_news_llm_pulse_event`; FAIL → implement → PASS (all `tests/unit/test_flow_*.py`) → commit `feat(flow): Modello locale (GPU) node on the river`.

### Task 12: «Lavori notturni»

**Files:** Modify `nightjobs/jobs.py` (Job `notizie_recupero`, «Notizie: recupero col modello locale», PROGRAMMA, «ogni notte 00:30–06:30», «Classifica col modello locale le notizie passate (e tutto l'archivio quando cambia la versione)», traccia «app_settings «newsllm.state» (recupero)», plan = None when the master or `recupero` switch is off (`off_reason="spento nella pagina Elaborazioni GPU"`), check from state `recupero`: night's `classificate` > 0 or `finito` → OK with quantità «N classificate, M da fare»; nothing that night → pending/ERRORE «nessuna notizia classificata (modello non raggiungibile?)»); Test `tests/integration/test_lavori_notturni.py` (+ case).

- [ ] Steps: test `test_notizie_recupero_off_and_ok`; FAIL → implement → PASS → commit `feat(nightjobs): nightly news backfill on «Lavori notturni»`.

### Task 13: Portal page «Elaborazioni GPU»

**Files:** Create `web/src/api/hooks/gpu.ts`, `web/src/pages/ElaborazioniGpu.tsx`, `web/src/pages/ElaborazioniGpu.test.tsx`; Modify `routes.tsx` (`/elaborazioni-gpu`), `components/Sidebar.tsx` (Sistema group, icon `Cpu`, `adminOnly: true`), `pages/Connectors.tsx` (labels base_url «Indirizzo (llama-swap)», model «Nome del modello», timeout_s «Tempo massimo per risposta (s)»).

**Interfaces — Produces:** hooks `useGpu()` (refetch 30 s), `useGpuNews(filters)`, `useSaveGpuSwitches()`; page = header + master switch card + a `GPU_JOBS` array of cards (`{key, title, render}`: «Modello locale», «Lettura delle notizie», «Sentinella sui conti reali», «Recupero notturno») + «Notizie classificate» table with filters tipo / direzione / solo gravi / simbolo and «Altre» paging. Every switch opens `ConfirmDialog` («Accendere …?» / «Spegnere …?») before the PUT; job switches disabled while the master is off.

- [ ] Step 1: vitest: renders the cards from a mocked GET (all off), toggling the master opens the confirm and sends `{modello: true}` only after «Conferma», filters change the query string, sidebar item hidden for non-admin (existing Sidebar test pattern).
- [ ] Steps 2–5: FAIL → implement → `npm run build` + `npx vitest run src/pages/ElaborazioniGpu.test.tsx` PASS → commit `feat(web): Elaborazioni GPU page`.

### Task 14: Windows files

**Files:** Create `tools/windows/llm/config.yaml`, `tools/windows/llm/install.ps1`, `tools/windows/llm/README.md`.

- `config.yaml`: `healthCheckTimeout: 120`, `logLevel: info`, `startPort: 10001`, model `qwen3-4b-instruct-2507` with `cmd: D:\llm\llama.cpp-b13082\llama-server.exe -m D:\llm\models\qwen3-4b-instruct-2507-q4_k_m-unsloth.gguf -ngl 99 -c 4096 -fa on -ctk q8_0 -ctv q8_0 -ub 256 -np 1 --no-webui --host 127.0.0.1 --port ${PORT}`, `ttl: 600`, `checkEndpoint: /health`.
- `install.ps1` (PowerShell 5, `-ErrorAction Stop`, idempotent): version `280`, asset `llama-swap_280_windows_amd64.zip`, pinned SHA-256 `1ae52ba9677996de6397e32adafaaf4eaad7e114730f461bf06997ab2cef8b2c` (GitHub digest of the asset) **and** the line of `llama-swap_280_checksums.txt` must agree; download into `D:\llm\download\llama-swap\` (own folder), expand into `D:\llm\llama-swap\`, copy `config.yaml` next to it, check the llama-server binary and the model exist (warn, no download), `llama-swap.exe -config … -validate` if supported, register the scheduled task «SMTrading llama-swap» at logon of the current user, hidden (`-WindowStyle Hidden` via `powershell.exe` wrapper or the task's `Hidden` setting), restart on failure, start it once, `Invoke-WebRequest http://127.0.0.1:8091/health`.
- `README.md`: what/why, one-time run by the main session, Bitdefender exceptions Matteo adds (Antivirus exclusions: `D:\llm\llama-swap\llama-swap.exe` and `D:\llm`; Advanced Threat Defense exceptions: `llama-swap.exe`, `llama-server.exe`), checks, uninstall, then the go-live order (connector address, page switches).

- [ ] Step: write; `pwsh` not available → review by reading; commit `docs(windows): llama-swap config and install script for the local model`.

### Task 15: Verification and review

- [ ] Integration files of this branch one at a time; full unit suite `uv run pytest tests/unit -q > /tmp/…/unit.txt 2>&1`; `uv run ruff check .`; `lab/cage` tests; web `npm run build` and `npx vitest run`.
- [ ] Fresh reviewer (opus) on the whole branch diff vs main with the spec; fix Critical/Important with tests; commit.
