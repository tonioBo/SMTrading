# Controllo dati — 04/12/2026 (area C: fonti, prezzi, lavori del worker, storico, invii a Sestante, backup)

Controllo fatto sui dati veri di produzione tra le 08:50 e le 09:40 UTC del 04/12, **in sola lettura**: nessuna
scrittura nel database, nessun ordine, niente su Paperclip. Le prove di ripristino sono state fatte in due contenitori
usa e getta (rete spenta), poi cancellati. Le correzioni sono nel ramo `feat/controllo-dati`, con le prove, **non in
linea**.

Legenda: **OK** funziona e ci sono le prove; **KO** non funziona o perde dati; **ATTENZIONE** funziona oggi ma si
romperà o costa troppo; **SPENTO** fermo per scelta.

## Riassunto

| # | Cosa | Esito | Correzione |
|---|------|-------|------------|
| 1 | Ordine in coda di QDVG.DE (Gemello eToro) rifiutato «prezzo non aggiornato» a ogni apertura di Xetra, 5 giorni di fila | **KO** | sì, nel ramo |
| 2 | BCE (connettore `ecb`) «in errore» per ReadTimeout: il portale risponde in 14–26 s, il limite era 15 s | **KO** | sì, nel ramo |
| 2b | Pagina «Segnali» (`/api/signals`): 16–17 s a ogni scadenza della cache di 60 s | **KO** | sì, nel ramo |
| 3 | Minuti europei dello storico: Yahoo tiene 30 giorni, le notti vanno tutte alle richieste USA → si perde un giorno di storia europea per notte | **KO** | sì, nel ramo |
| 4 | Backup notturno: con lo storico il file passa da 62 MB a 663 MB in un giorno (1,36 GB alle 08:28); a regime ~10 GB al giorno × 42 copie × 2 destinazioni (una è OneDrive/SharePoint) | **ATTENZIONE** | decisione di Matteo |
| 5 | Minuti dello storico fuori dalle partizioni: 20 milioni di righe (2,3 GB, 07/2022–10/2025) e i giornalieri prima del 2015 (3,9 milioni) finiscono nella partizione «di riserva» | **ATTENZIONE** | operazione sul database, da pianificare |
| 6 | Storico dei minuti del catalogo non seguito: si riempie solo all'indietro, i giorni dopo l'avvio non arrivano mai | **ATTENZIONE** | da decidere |
| 7 | Alpaca: ~90 richieste di prezzo al minuto a mercato USA chiuso, 4 risposte 429 in 25 minuti | **ATTENZIONE** | da indagare |
| 8 | Registri dei contenitori: si perdono a ogni messa in linea (oggi alle 08:50), quindi niente prova dagli ultimi 3 giorni nei log | **ATTENZIONE** | proposta |
| 9 | Twelve Data in priorità per azioni europee ma il piano non le include (404 «Grow plan») | **ATTENZIONE** | cambio di priorità dal portale |
| 10 | Storico a Sestante (`storico_sends` vuota) e «raccolta» | **SPENTO** | da accendere dalla pagina Sestante, se si vuole |
| — | Tutto il resto (sotto) | **OK** | — |

## 1. Lavori del worker

**Controllato:** i 40 lavori avviati da `worker/main.py`, il loro stato in Redis (`worker:jobs`), le tracce nel
database (`job_runs`, tabelle che scrivono, `app_settings`), i log dal riavvio delle 08:50.

**Limite della prova:** i contenitori sono stati ricreati alle 08:50 UTC (messa in linea): `docker compose logs --since
72h` dà solo 13 righe. La prova delle 72 ore viene quindi dal database. Vedi punto 8.

**Esito: OK.** Nessun lavoro in crash (0 riavvii su 40), nessuno fermo:

| Lavoro | Prova dell'ultima uscita |
|---|---|
| job scheduler (interessi, azioni societarie, istantanee, riconciliazione) | `interest` 04/12 00:00, `corporate` 04/12 06:00, `equity_snapshots` 6.347 righe in 72 h, ultima 09:11 |
| broker reconciliation | `reconciliation_job.last_run_at` 08:45, `reconciliations` ultima 09:11 |
| riepiloghi Telegram, pre-apertura, digest | `telegram.daily` 03/12, `telegram.preopen` e `telegram.digest` 04/12; `telegram_outbox` 63 inviati in 72 h, 0 falliti |
| twins + riepilogo | `twins.evaluate` 03/12 21:32, `twins.recap` 03/12 |
| intraday | `intraday_bar` 03/12 20:46, `intraday_summary` 03/12 |
| market screener | 04/12 00:37 (crypto), `market_screen_rows` 3.783 |
| backtest / research runner | `backtests` 115 e `research_runs` 60 in 72 h |
| invii notturni a Sestante | vedi punto 4 |
| storico prezzi / storico dati | vedi punto 3 |
| hand-off watchdog, protection alarm | stato in `app_settings` aggiornato alle 08:53 |
| weekly report | ultimo venerdì 27/11, il prossimo oggi 17:30 |

Fermi per scelta: `autorules_brake` (regole automatiche spente fuori dalle prove, decisione del 30/11),
`benchmark_snapshots` vuota perché non esiste un obiettivo «batti l'indice».

Avvisi dal riavvio: 2 × «polling eu_equity … no provider available» (QDVG.DE: vedi punto 2 sotto), 4 × Alpaca 429
(punto 7).

## 2. Fonti dati e prezzi

**Controllato:** ogni fornitore e ogni fonte chiamati una volta dentro il contenitore `api`, senza cache e senza
scrivere nulla (sessione di sola lettura), confrontati con lo stato salvato in `connectors`.

| Connettore | Salvato | Risposta vera | Esito |
|---|---|---|---|
| alpaca, binance, kraken, revolutx, coingecko, etoro, yahoo, finnhub, frankfurter | ok | prezzo arrivato (Alpaca AAPL vecchio di 12 h: mercato chiuso, giusto) | OK |
| twelvedata | ok | EURUSD ok (32 s); SAP.DE, SXR8.DE, QDVG.DE → 404 «disponibile dal piano Grow» | OK per i cambi, vedi punto 9 |
| fred, eurostat, cboe, cftc, feargreed, forexfactory, polymarket, sec_edgar, finra | ok | risposta piena | OK |
| ecb | **error / ReadTimeout** | risposta piena ma in 15,7 s; misurati gruppo per gruppo: HICP 25,9 s e 13,7 s, IRS 6–7 s, FM 8 s, più raffiche di 503 | **KO → corretto** |
| gdelt | limited / HTTP 429 | non chiamato apposta (rispetto della pausa dopo il 429) | da riguardare al giro delle 10:36 UTC |
| kalshi | spento | — | spento per scelta (termini d'uso) |

**Quote Twelve Data:** contatore del giorno 1.782 il 02/12, 744 il 03/12, 389 alle 09:00 del 04/12 su 800: la
retrocessione a ritmo funziona, ma parte del consumo sono richieste per azioni europee che il piano rifiuta.

**Freschezza dei prezzi (09:00 UTC, Xetra aperta, USA chiusi):** crypto 3 s (Kraken), azioni europee 67–169 s
(eToro, sotto la soglia di 1.200 s), USA ultimo prezzo della chiusura (giusto). Cambi: nessun simbolo seguito, il
cambio di valutazione arriva da Frankfurter (riferimento BCE del giorno, voluto).

### KO 1 — QDVG.DE rifiutato a ogni apertura

**Prova:** cinque ordini di acquisto del «Gemello · Portafoglio eToro», messi a mercato chiuso, tutti rifiutati
`STALE_QUOTE` «no quote newer than 1200s since the market opened» alle 08:10 UTC (30/11, 01/12, 02/12, 03/12, 04/12).
QDVG.DE ha prezzo **solo da Yahoo**: eToro non lo ha, Twelve Data lo rifiuta (piano), Finnhub no. Yahoo dà Xetra con
**15 minuti di ritardo** (misurato: SAP.DE 905–944 s, QDVG.DE 993 s). La regola R15 rifiutava l'ordine 10 minuti dopo
l'apertura: a quell'ora il primo prezzo dopo l'apertura non può ancora esserci. Il gemello quindi non compra mai
QDVG.DE e diverge dal conto vero.

**Correzione** (`engine/processor.py`, commit `a27a205`): se un prezzo c'è ma è vecchio, i 10 minuti partono dopo la
soglia della classe (Europa 1.200 s → rifiuto dopo 30 minuti; USA 120 s → 12 minuti). Senza nessun prezzo resta come
prima. Prove: `test_queued_eu_order_waits_for_a_late_provider_after_the_open`,
`test_queued_eu_order_rejected_after_threshold_and_grace`; tutte le 43 prove del processore passano.
È un cambio della regola R15: **va visto da Matteo prima della messa in linea.**

### KO 2 — BCE in errore

**Correzione** (`datasources/base.py`, `ecb.py`, commit `889327c`): ogni fonte può avere il suo tempo massimo; la BCE
ha 45 s. Gli strumenti degli agenti non aspettano di più (il loro limite di 8 s resta, la lettura continua in
sottofondo e riempie la cache). Prova: `test_ecb_waits_longer_than_the_other_sources`.
In più (commit `7963096`) una connessione che cade subito (sotto 5 s: reset, rifiutata) si ritenta come un 503;
un timeout no, perché ha già usato i suoi 45 s e la lettura del riscaldamento ha 60 s in tutto. Prova:
`test_ecb_quick_connection_error_tried_again`; 97 prove delle fonti passano. Il controllo di salute legge già il gruppo
più leggero (€STR, una serie).

**Perché è tornato «in errore» alle 09:55 (ora di Roma):** in produzione gira ancora il limite di 15 s; il
riscaldamento delle :55 legge i cinque gruppi e almeno uno supera i 15 s. **Verifica dal vivo** del codice del ramo
contro il vero portale BCE (senza cache, senza database), 6 cicli lettura completa + controllo di salute a 45 s di
distanza: tutte le letture complete e tutte le serie presenti, in **13,1 / 26,7 / 20,9 / 23,9 / 17,1 / 23,3 s**: con
il limite di 15 s cinque su sei sarebbero fallite. Il connettore resterà «ok» solo dopo la messa in linea.

### /api/signals lento (segnalato dal controllo del portale)

**Prova:** la pagina «Segnali» impiegava 16–17 s ogni volta che la cache di 60 s scadeva (una volta ha anche causato un
429 di Alpaca). **Correzione** (`admin/routes_signals.py`, commit `fed66de`): la risposta resta in Redis 15 minuti;
dopo 60 s viene data subito e ricalcolata **una volta** in sottofondo. Solo una cache vuota fa aspettare. Nessuna
richiesta in più ai fornitori: si ricalcola solo quando qualcuno apre la pagina, come prima. Prova:
`test_stale_answer_served_at_once_and_refreshed_in_background` (tre schede con risposta vecchia: risposta immediata,
un solo ricalcolo); 7 prove dei segnali e 10 di Mercati/Esplora passano.

## 3. Storico

**Prezzi (OK, con i KO 3, 5, 6):**
- Flusso Alpaca in uso: **SIP** (`storico:lavoro.flusso = "sip"`), ultima passata 06:28 UTC: 300 richieste, 1.026.142
  barre, 0 errori.
- `price_backfill`: giornalieri **finiti** per tutti i 4.882 strumenti (Alpaca dal 2016, Yahoo fino al 1986).
  Minuti: 299 finiti, 794 a metà, **3.789 mai iniziati** (2.533 USA, 1.209 Europa, 47 crypto).
- Barre scritte: 75,7 milioni di minuti nella notte del 04/12 (`storico:righe`). Database 12 GB; ~117 byte per barra
  al minuto con indice, in linea con la stima (140). Spazio: 777 GB liberi sul disco di Docker, 638 GB su D:.

**KO 3 — minuti europei persi:** le 211 righe europee iniziate sono ferme al 26/11 dal 03/12 02:19, le 1.209 non
sono mai partite. Ogni passata dà tutte le 300 richieste ai lotti USA (Alpaca) e le righe una alla volta (Yahoo) non
arrivano mai. Yahoo tiene 29–30 giorni di minuti: ogni notte di attesa è un giorno europeo perso per sempre. Minuti
europei nel database: ~3.000 al giorno dal 05/11 al 25/11 (solo i simboli seguiti), ~64.000 dal 26/11 al 02/12.
**Correzione** (`storico/backfill.py`, commit `b5a4571`): le righe di un fornitore che tiene solo i minuti recenti
(e le righe europee non ancora partite) hanno il 25% delle richieste di ogni passata, prima dei lotti USA. Stima:
~7.000 richieste Yahoo → circa una notte. Prova: `test_european_minutes_get_their_share_before_the_us_batches`;
18 prove dello storico passano.

**ATTENZIONE 5 — partizione di riserva:** `bars_1m` ha partizioni mensili solo per 13 mesi (`BACK_MONTHS_1M`), ma i
simboli seguiti vanno indietro 5 anni: 20,3 milioni di righe (2,3 GB, 07/2022–10/2025) sono in `bars_1m_default`, e
crescerà. Idem `bars_1d_default` (1986–2014, 3,9 milioni). Funziona, ma una sola tabella enorme non si può
svuotare per mese e rallenta la manutenzione. Non si può correggere solo nel codice: le partizioni mancanti non si
creano finché quelle righe sono nella riserva. **Da fare (con agenti fermi):** spostare le righe in partizioni nuove
(staccare la riserva, creare i mesi/anni, reinserire), poi allargare la finestra in `storico/partitions.py`.

**ATTENZIONE 6 — minuti del catalogo solo all'indietro:** una riga di minuti parte dal giorno in cui inizia e va
indietro; la «rinfrescata serale» rifà solo i giornalieri. Per i ~4.800 simboli non seguiti, i minuti dei giorni dopo
l'avvio non arrivano mai (gli invii `1m` a Sestante avranno solo i simboli seguiti). Va deciso se serve un
aggiornamento serale dei minuti.

**Dati dello storico (nuovi da stamattina): OK.**

| Tabella | Righe | Prova |
|---|---|---|
| `news_items` | 476 (Alpaca 390, RSS 56, Finnhub 20, Yahoo 10) | prima 07:36, ultima 08:37 UTC; nessun doppione per titolo |
| `macro_observations` | 79 (FRED 11 serie, BCE 16, Eurostat 12) | aggiornate 07:40–07:55 |
| `sentiment_points` | 47 (Fear & Greed 30, VIX 10, CFTC 7) | 07:40 |
| `prediction_quotes` | 466 per le ore 07 e 08 (Polymarket, 4 temi) | nessun doppione per mercato/ora |
| `calendar_events` | 306 (ForexFactory 106, SEC 200) | i «doppi» trovati sono atti diversi dello stesso giorno |
| `macro_backfill` | 0 | giusto: parte stanotte 01:00–06:00 |

GDELT: nessuna notizia e nessun «tono» oggi perché alle 07:36 ha risposto 429 (limite per indirizzo); il lavoro
riprova ogni 3 ore. Da guardare al prossimo giro.

## 4. Invii notturni a Sestante

**Esito: OK** per quello che è acceso.
- Export notturno (decisioni, ordini, esecuzioni): `neurograph_export_nights` **ok** tutte le notti dal 28/11 al
  04/12; `neurograph_exports` tutti `confirmed`, nessun `failed` o `rejected`.
- `barre1m`: un invio per giorno (01/12, 02/12, 03/12, alle 00:25 UTC). `portafoglio`: 03/12 alle 00:04, con il
  recupero 23/11–01/12 fatto il 02/12.
- Storico (`storico_sends`) e «raccolta»: **SPENTI** (nessuna impostazione salvata, predefinito spento). Nessun
  giorno è stato saltato: semplicemente non c'è nulla da inviare finché non si accendono dalla pagina Sestante.
- Indirizzo: tutti i lettori passano da `neurograph/indirizzo.risolvi` (strumenti, export, barre, portafoglio,
  raccolta, storico, posta, salute del Fiume); nessuno legge più l'indirizzo direttamente dall'env. Indirizzo non
  ancora salvato dal portale → valori dell'env. Sestante risponde (guida HTTP 200 in 0,02 s).

## 5. Backup e prova di ripristino

**Esito: OK.**
- Backup programmati ogni notte alle 03:30 dal 20/11, tutti `ok`, copia in `/mnt/d/Backups/SMTrading` e nella
  cartella OneDrive; sha256 ricalcolato = quello salvato (SMTrading e Paperclip del 04/12).
- Paperclip: copia ogni notte dal 03/12 (49,5 MB e 55,9 MB).
- **Ripristino vero** in un Postgres 16 usa e getta: `smtrading-20261204-0330.dump` (663 MB) ripristinato in 100 s,
  migrazione `0063` (produzione `0064`, quella di stamattina). Conteggi uguali alla produzione: portafogli 35,
  ordini 400, esecuzioni 257, posizioni 39, conti 138, strumenti 4.883, agenti 9, connettori 23, barre giornaliere
  15.085.682, `price_backfill` 9.764, istantanee prima delle 02:30 24.611. Differenze attese: decisioni/registrazioni
  scritte dopo le 02:30, minuti scritti dallo storico dopo il backup, `price_ticks` escluse per scelta (copia mensile).
- **Ripristino Paperclip** in un Postgres 18 usa e getta: conteggi uguali alla produzione (aziende 3, agenti 18,
  routine 18, issue 778, heartbeat 884, costi 880, budget 2).
- Prova di ripristino automatica della domenica: l'ultima programmata (29/11) è fallita per versione dello schema,
  quella manuale dopo è ok; la prossima è domenica 06/12 04:00.

**ATTENZIONE 4 — dimensione dei backup.** Il backup notturno contiene tutte le barre: 62 MB il 03/12, 663 MB il 04/12,
1,36 GB la copia pre-deploy delle 08:28. Con lo storico completo (~70–80 GB di database) ogni file sarà ~10 GB:
con 30 giornalieri + 12 mensili sono ~400 GB per destinazione, e la seconda destinazione è una cartella OneDrive di
SharePoint («Founders»). Anche il tempo cresce (187 s oggi, limite 3.600 s) e la prova della domenica ripristina tutto
dentro il Postgres di produzione. Anche le copie «pre-…» manuali non sono toccate dalla pulizia (oggi 12 file).
**Da decidere (Matteo):** togliere i dati di `bars_1m`/`bars_1d` dal backup notturno (si possono riscaricare) e farne
una copia a parte settimanale o mensile, come già per `price_ticks`.

## 6. Disco e Postgres

**Esito: OK**, con due suggerimenti.
- Disco: Docker 777 GB liberi su 1 TB (C:), D: 638 GB liberi. Docker tiene 69 GB di immagini e 20 GB di cache di
  build recuperabili.
- Postgres: 13 connessioni su 100, nessuna query lunga, 0 deadlock, cache 97,9%, bloat trascurabile (una sola tabella
  sopra 10.000 righe morte, 2,9%, ripulita alle 01:44).
- Suggerimento: Postgres gira con i valori di fabbrica (`shared_buffers` 128 MB, `maintenance_work_mem` 64 MB,
  `max_wal_size` 1 GB) su una macchina da 39 GB con un database che arriverà a ~80 GB: alzarli (es. 4 GB, 1 GB, 4 GB)
  alla prossima messa in linea.

## 7–9. Altre attenzioni

- **Alpaca a mercato chiuso:** ~6.300 richieste l'ora tra le 07 e le 09 UTC (92 richieste di prezzo nel minuto
  controllato) con la borsa USA chiusa, e 4 risposte 429 in 25 minuti (gestite: retrocessione di un minuto). Da
  capire chi chiede i prezzi USA così spesso fuori orario.
- **Registri persi a ogni messa in linea:** `docker compose up` ricrea i contenitori e i log precedenti spariscono.
  Proposta: un volume di log o `json-file` con rotazione e un file per giorno, così un errore silenzioso resta visibile
  anche dopo un deploy.
- **Twelve Data per le azioni europee:** nel piano attuale non ci sono; toglierlo dalle priorità `eu_equity`
  (prezzo e barre) dalla pagina dei fornitori evita richieste sprecate sulla quota di 800 al giorno.

## Azioni in produzione

1. Messa in linea del ramo `feat/controllo-dati` (ad agenti fermi): R15 (QDVG.DE), BCE 45 s e ritentativi, quota
   europea dello storico, «Segnali» senza attese. Dopo, controllare che `connectors.ecb` resti «ok» per qualche
   riscaldamento (:55). Il cambio di R15 va approvato da Matteo.
2. Decisione su backup senza barre (punto 4) **prima** che lo storico arrivi a regime (pochi giorni).
3. Spostamento delle righe dalle partizioni di riserva (punto 5), ad agenti fermi.
4. Facoltativo: togliere Twelve Data dalle priorità europee; accendere storico/raccolta per Sestante se voluto;
   parametri Postgres; log persistenti.
