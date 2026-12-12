# Regista della scheda — one queue for the GPU (design, 12/12)

Owner: Matteo, decided 11/12. Code: `backend/src/smtrading/newsllm/regista.py` (its docstring is the reference).

## Problem

The home PC has one 16 GB GPU behind llama-swap: one model at a time; a request for another model unloads the current
one and loads the new one (1.4–45 s). Each SMTrading job may use its own model («Elaborazioni GPU» → modelli), and the
jobs live in different processes (worker, api, the bench's CLI in its own container). On the night of 11/12 a podcast
request swapped the bench's model out twice. With several models the card thrashes.

## Owner's decisions

- One queue of the LLM requests with priorities: notizie gravi > notizie > chat utente > documenti/call >
  riassunti/podcast/ripasso.
- Group the requests of the same model; change model only when it is worth it (the other use's queue is full, or its
  maximum wait is reached). «L'importante è avere un controllo serio di quando fare i cambi, al massimo slitterà
  qualcosa.»
- News at most ~2–3 minutes late; heavy work at night; few models, so swaps are rare.
- The models that spill onto the CPU use 4 of the 6 cores (llama-swap config).

## Design

- **Arbiter in Redis**, shared by every process: tickets (`regista:biglietti`), each with a heartbeat key (TTL 20 s,
  refreshed every 5 s while waiting and running: a crashed process's ticket expires and is purged), the card's state
  (`regista:scheda`: model, since, last activity), a short mutex for the decision, the bench's exclusive lease
  (`regista:banco`, TTL 60 s, refreshed), the last 50 switches and the count per day (Rome).
- **Every request takes a turn**: `LocalLlm.chat_timed` (every chat job: classification, fonti_eu, umore, riassunti,
  documenti, prima_dei_conti, conference_call, podcast) and the transcription client (`conferencecall.asr`, the
  whisper models are llama-swap models too). The job name travels in the connector's config (`lavoro`, set by
  `newsllm.settings.prepare`; the classification sets `recupero` / `ripasso` for the night's queues; fonti_eu sets its
  own). A request without a job is `altro` (lowest class) — still in the queue. A unit test fails if a hand-built
  `LocalLlm` has no job or a gateway-built one has no Redis.
- **Classes** (rank, max wait → a switch is due, give up):
  notizie_gravi (the classification round) 0, 45 s, 150 s; notizie (fonti_eu) 1, 90 s, 180 s; chat 2, 20 s, 90 s;
  documenti (documenti, conference_call, prima_dei_conti, umore) 3, 10 min, 15 min; fondo (riassunti, recupero,
  ripasso, altro) 4, 30 min, 40 min; podcast in fondo with 3 min / 8 min and a 10-minute deadline for its narration.
  News worst case ≈ 45 s wait + the other model's running requests + ≤45 s load ≈ 2.5 min.
- **Rules**: same-model requests are granted together; a switch is due when the loaded model is idle for 5 s
  («scheda libera»), or — only 60 s after the last switch (minimum dwell) — a request reached its max wait («attesa
  massima»), 3 requests wait for one model («coda piena»), or the best waiting request outranks everything the loaded
  model has («priorità»). A due switch grants nothing new to the loaded model; the switch happens when its running
  requests end. Lower-ranked requests of the loaded model are held while a better-ranked request of another model
  waits (after the dwell). A model unloaded by llama-swap's 10-minute ttl is no switch (no dwell, not counted).
- **Bench**: `modelli-valuta` and `newsllm-valuta` hold the exclusive lease for their whole run (after the running
  requests end, at most 5 min); a second bench exits 1. Meanwhile the classification and the other background jobs give
  up at once (the classification round stays due: retried at the next minute, never piling up); the podcast and the
  chat wait up to their deadline, then the podcast goes out with its templates (as with the model off), logged.
- **Give-up**: `Rinuncia` → `GpuOccupata` (an `LlmUnavailable`): each job's existing error path. The connector's health
  is not touched and the classification does not count it as «non raggiungibile».
- **Async only**: waits are `asyncio.sleep(0.5)` polls; a waiting worker job reports `job_tick` every 15 s.
- **Fail open**: any Redis failure lets the request go straight, as before, with one warning a minute; the CLI without
  Redis runs as before.
- **Observability**: `GET /api/elaborazioni-gpu/adesso` → `regista` (holder/bench, model on the card and since, running
  and waiting requests by job, last switches with the reason, switches today); the «Adesso» card on «Elaborazioni GPU»
  shows it as «Regista della scheda».

## llama-swap

`tools/windows/llm/config.yaml`: every model with `--n-cpu-moe` or `-ngl` below all layers gets `-t 4 -tb 4`
(generation and prompt threads). The owner regenerates `D:\llm\llama-swap\config.yaml` with `install.ps1` (same
arguments as last time) and restarts llama-swap.

## Not done / later

- A real «chat utente» caller does not exist yet: its class is ready (`chat`).
- The bench's own requests are not tickets (the lease covers them); the API's «Adesso» probe (`/running`, slots) never
  loads a model and stays outside the queue.
