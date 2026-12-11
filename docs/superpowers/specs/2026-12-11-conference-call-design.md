# Uso n. 8 — Conference call sui risultati, trascritte e riassunte (progetto)

Data: 11/12/2026. Ramo `feat/uso8-conference-call`. Elenco delle idee: `docs/idee/2026-12-09-usi-scheda-video-16gb.md`,
voce 8 (approvata da Matteo fra gli usi 4–9). **Costruito ora, acceso solo dopo le prove dei modelli** (banco di prova
sul ramo `feat/banco-prova-modelli`): dopo il deploy tutto è spento e il modello del lavoro non è scelto.

## Intento

Dopo i risultati trimestrali di una società che seguiamo, la conference call dice cose che il comunicato non dice:
guidance cambiata, tono dei manager, domande scomode degli analisti. Il PC di casa la **trascrive** (modello di
riconoscimento vocale tipo Whisper sulla scheda) e il modello locale ne fa una **scheda in italiano** che gli agenti
leggono. Il modello prepara e segnala; **non decide e non fa ordini**: nessuna nuova strada verso ordini o rischio.

## Cosa produce

Per ogni call, una riga della tabella `conference_calls` (migrazione 0079, **da rinumerare al merge**) con:

- la **trascrizione** completa (testo), conservata per l'uso n. 7 e per i controlli;
- la **scheda** (JSON, testi in italiano):
  - `sintesi`: 2–3 frasi;
  - `guidance`: `[{voce, prima, ora, direzione: alzata|abbassata|confermata|nuova|ritirata, citazione, verificata}]`;
  - `numeri`: `[{voce, valore, citazione, verificato}]` — **verificato** solo se la citazione si trova davvero nella
    trascrizione (testo normalizzato) e un numero del valore compare nella citazione; i non verificati restano, marcati
    `false`, perché l'agente li tratti come non affidabili;
  - `tono`: `{giudizio: fiducioso|neutro|prudente|difensivo, perche}`;
  - `domande_analisti`: `[{tema, risposta_in_breve}]`;
  - `rischi`: `[testo]`;
  - `numeri_verificati` / `numeri_totali`, `modello`, `parti` (in quanti pezzi è stata letta la trascrizione).

## Da dove arriva la call (fonti)

| Fonte | Stato dopo il deploy | Perché è ammessa |
|---|---|---|
| **Manuale di Matteo**: URL di un audio, testo incollato o URL di una trascrizione (HTML, testo o PDF, es. un allegato 8-K o un PDF del sito IR) — API del portale `POST /api/conference-call` (admin) o CLI `conference-call` | sempre possibile; l'elaborazione parte solo con l'interruttore acceso | la sceglie il proprietario, che risponde dei termini del sito da cui la prende |
| **File audio** sul server (CLI `conference-call --file`, eseguita nel contenitore del worker) | come sopra | idem |
| **Richieste degli agenti** (`request_call_summary`: URL di audio o di trascrizione) | **spenta** (`richieste_agenti`) | molti siti IR vietano lo scaricamento automatico; l'agente non può verificarne i termini. Si accende solo se Matteo lo decide; le istruzioni dicono di usare solo link pubblicati per il download (es. SEC) |
| **SEC EDGAR** — 8-K recenti (item 2.02/7.01) con un allegato EX-99 che è una trascrizione | **spenta** (`sec_edgar`) | sec.gov «Accessing EDGAR data»: uso automatico ammesso con User-Agent che identifica il client (quello generico di progetto, `SMT_SEC_USER_AGENT`, nessun dato personale) e al massimo 10 richieste al secondo (si usa il connettore `sec_edgar` esistente, col suo passo e il suo limite). robots.txt di sec.gov non vieta `/Archives/`. Spenta comunque per prudenza: poche società depositano la trascrizione |
| Siti IR / webcast (Q4, Notified, Choruscall…) | **non costruita** | i termini vietano in genere lo scaricamento automatico e la registrazione dei webcast. Segnalato: decisione di Matteo |

Simboli per SEC EDGAR: quelli con un evento `earnings` nel calendario già salvato (`calendar_events`, kind
`earnings`) negli ultimi 5 giorni, al massimo 20 per giro, un giro all'ora; solo quotazioni USA (`sec_symbol`).
Riconoscimento della trascrizione: file `ex99*.htm|html|txt` dell'8-K (da `index.json` della cartella del deposito),
al massimo 3 MB, che contengono «transcript» nelle prime righe oppure almeno 3 volte «Operator».

Sicurezza degli URL (manuali e degli agenti): solo `https`, l'host deve risolvere a indirizzi pubblici (niente rete di
casa, VPN, loopback), al massimo 300 MB per un audio e 5 MB per un testo, nessun cookie, User-Agent generico
«SMTrading research bot».

## I due motori

1. **Riconoscimento vocale** (`conferencecall/asr.py`): client di un endpoint compatibile OpenAI
   `POST /v1/audio/transcriptions` (multipart: `file`, `model`, `response_format=json`, `language` facoltativo).
   Configurazione in `app_settings` `conferencecall.asr` = `{base_url, model, timeout_s}`; **senza `base_url` lo stato è
   «non disponibile»** e le call audio restano in coda (le trascrizioni già testo vanno avanti). Stato: `GET /health`
   (poi `/v1/models`), mai un'eccezione. Timeout predefinito 1800 s (un'ora di audio).
2. **Modello locale** (connettore `local_llm` esistente, llama-swap): lavoro nuovo `conference_call` nella scelta
   del modello per lavoro della pagina «Elaborazioni GPU». **Nessun modello predefinito**: senza scelta il lavoro non fa
   nulla e lo dice nello stato («modello non scelto»), mai il modello di un altro lavoro. Timeout per domanda 300 s.
   Trascrizioni lunghe: pezzi da ~12 000 caratteri (≈3 000 token) letti uno per uno (stesso schema JSON), poi una
   domanda di sintesi sulle schede parziali; la verifica dei numeri è sempre sulla trascrizione intera.

### Proposta di installazione del riconoscimento vocale sul PC Windows (non fatta: decide Matteo)

Opzione consigliata, **whisper.cpp dentro llama-swap**: llama-swap instrada già `/v1/audio/transcriptions` per il campo
`model`, così il riconoscimento vocale e i modelli linguistici si danno il cambio sulla scheda come oggi (uno alla volta).

1. Scaricare la build Windows CUDA di whisper.cpp (`whisper-server.exe`) in `C:\llm\whisper\` e il modello
   `ggml-large-v3-turbo.bin` (~1,6 GB; con la quantizzazione q5_0 ~0,6 GB) da Hugging Face (`ggerganov/whisper.cpp`).
2. Aggiungere a `tools/windows/llm/config.yaml` una voce come:
   ```yaml
   whisper-large-v3-turbo:
     cmd: C:\llm\whisper\whisper-server.exe --port ${PORT} -m C:\llm\whisper\ggml-large-v3-turbo.bin
          --inference-path /v1/audio/transcriptions --convert -l auto
     checkEndpoint: /health
     ttl: 600
   ```
   (`--convert` richiede `ffmpeg.exe` nel PATH: converte mp3/m4a in wav 16 kHz). Da verificare all'installazione la
   sintassi esatta della versione di llama-swap e di whisper.cpp in uso.
3. In SMTrading: `conferencecall.asr` = `{"base_url": "http://host.docker.internal:8091", "model":
   "whisper-large-v3-turbo"}` (API `PUT /api/conference-call/impostazioni`).

Alternativa: `speaches` (ex faster-whisper-server, Python/CTranslate2) su una porta sua, che parla già OpenAI; più
pesante da installare su Windows senza Docker. Memoria: large-v3-turbo ~2–3 GB di VRAM, convive con un 4B ma non con i
modelli grandi (llama-swap scarica l'altro).

## Quando gira

Lavoro del worker `ConferenceCallJob` (dietro il cancello d'avvio come gli altri), un passo ogni 120 s:

1. interruttore `conference_call` spento o interruttore generale `modello` spento → nulla, nessuna chiamata al PC;
2. modello del lavoro non scelto → stato «modello non scelto», nulla;
3. fonte `sec_edgar` accesa → al massimo un giro all'ora di ricerca (nuove righe in coda);
4. **una** call per passo: la più vecchia in coda. Audio → riconoscimento vocale (se disponibile; se no resta in
   coda) → trascrizione salvata subito (non si rifà se il riassunto fallisce) → riassunto → scheda verificata
   → `pronta`. Un errore lascia la riga in coda fino a 3 tentativi, poi `errore`.

Lo stato di salute dei lavori (`system_health`) lo conta come lavoro da 30 minuti (una call può richiedere mezz'ora di
trascrizione). Stato in `app_settings` `conferencecall.state`: `{stato: spento|modello_non_scelto|attivo, asr: {disponibile,
errore}, ultimo_giro_sec_at, ultima_call: {id, simbolo, esito, at}, in_coda}`.

## Uscite per gli agenti (MCP)

- `get_call_summary(symbol, period?)` — sola lettura. Ultima scheda pronta del simbolo (o del periodo), più le
  richieste ancora in coda. Senza scheda: `summary: null` e lo stato (non un errore). Nota fissa: «preparata da un
  modello locale; i numeri con `verified: false` non sono stati trovati nella trascrizione; contesto, mai un segnale
  d'ordine». Ruoli: News Analyst, Market Analyst, Portfolio Manager, Risk Manager, Quant Researcher.
- `request_call_summary(symbol, audio_url? | transcript_url?, period?, call_date?)` — mette in coda una call;
  **risponde «non attivo» finché `richieste_agenti` è spenta**; al massimo 10 richieste al giorno in tutto; nessuna
  scrittura su ordini o rischio. Ruoli: News Analyst, Market Analyst.

Funzione di lettura per l'uso n. 7 (previsione della sorpresa dalle call precedenti):
`smtrading.conferencecall.servizio.trascrizioni(session, symbol, *, limit=8) -> list[Trascrizione]`
(dalla più recente: `id, symbol, periodo, call_date, testo, fonte, origine, scheda`), e `trascrizione(session, id)`.

### Testo proposto per le istruzioni degli agenti (da pubblicare da Matteo/Claude, non in questo ramo)

> **Conference call (get_call_summary).** Dopo i risultati di un titolo in portafoglio o in osservazione, chiedi
> `get_call_summary(symbol)`. La scheda è preparata dal modello locale sulla trascrizione della call: guidance,
> numeri chiave, tono dei manager, domande degli analisti, rischi. Usa come fatti solo i numeri con `verified: true`;
> gli altri citali come «non verificati». È contesto per l'analisi, **mai un segnale d'ordine da solo**. Se manca,
> non inventarla: scrivi che la scheda non c'è.
>
> (Solo News Analyst e Market Analyst, quando Matteo accende le richieste degli agenti) **request_call_summary**:
> chiedila solo con un link a un audio o a una trascrizione pubblicati per essere scaricati (es. un allegato SEC);
> mai link di webcast che richiedono registrazione o il cui sito vieta lo scaricamento. Al massimo 10 al giorno.

## Interruttori e predefiniti

- `conference_call` in `newsllm.switches` (le chiavi mancanti sono spente) — spento; nel `PUT
  /api/elaborazioni-gpu/interruttori`.
- Modello del lavoro `conference_call` in `newsllm.modelli` — **non scelto** (nella pagina «Modelli» la voce
  «— nessuno —»); `None` riporta a non scelto.
- Fonti `conferencecall.fonti` = `{sec_edgar: false, richieste_agenti: false}`.
- ASR `conferencecall.asr` senza `base_url` → non disponibile.

## API del portale (`/api/conference-call`)

- `GET` (tutti gli utenti del portale): stato, impostazioni, ultime 50 call (senza trascrizione).
- `GET /{id}` : la call con scheda e trascrizione.
- `POST` (admin, registrato nell'audit): `{symbol, audio_url? | testo? | testo_url?, periodo?, data_call?}` → in coda.
- `PUT /impostazioni` (admin, audit): `{asr_url?, asr_model?, sec_edgar?, richieste_agenti?}`.

CLI (nel contenitore del worker): `python -m smtrading.cli conference-call --simbolo ACME (--file AUDIO |
--audio-url URL | --testo-url URL | --testo-file FILE) [--periodo 2026-Q3] [--data AAAA-MM-GG]`; `--file` è trascritto
subito dal riconoscimento vocale (errore se non configurato), il resto va in coda.

Interfaccia web: solo la voce nella scheda «Modelli» di «Elaborazioni GPU» (con «— nessuno —»). Interruttore e pagina
delle call da aggiungere all'accensione.

## Prove

- Unità: client ASR (server finto: risposta, errore, non configurato, stato), sicurezza URL, estrazione testo
  (HTML/PDF/testo), riconoscimento trascrizione SEC, prompt e lettura del JSON, divisione in pezzi, verifica dei numeri
  (in italiano e inglese: «3,2 miliardi» contro «$3.2 billion»), ruoli MCP.
- Integrazione (Postgres/Redis di prova, server LLM e ASR finti): il lavoro non fa nulla da spento o senza modello
  (nessuna chiamata), mai il modello di un altro lavoro; audio senza ASR resta in coda; testo → scheda pronta con
  numeri verificati; trascrizione conservata se il riassunto fallisce; tentativi; fonte SEC solo se accesa;
  `get_call_summary` e `request_call_summary` (spenta → errore); API del portale; `trascrizioni()`.
- Web: la scheda «Modelli» mostra «— nessuno —» per il lavoro non scelto.

## Decisioni aperte per Matteo

1. Installare whisper.cpp in llama-swap (proposta sopra) o un altro server di trascrizione.
2. Quale modello per il riassunto (dopo il banco di prova): servono contesto lungo e buon italiano.
3. Accendere `sec_edgar` e/o `richieste_agenti`.
4. Siti IR/webcast: restano fuori finché non si trova una fonte con termini che ammettono l'uso automatico.
5. Pagina web delle call e interruttore nell'interfaccia, all'accensione.
