# Raccolta per Neurograph (oggi Sestante) — progetto

Data: 02/12/2026 · Ramo `raccolta-neurograph` · Da rivedere e installare da Matteo (accordo con Luca).

## Perché

Neurograph fa ricerca sui mercati (forchette di rischio, regime, regole automatiche) e oggi si procura i dati da sé.
SMTrading scarica già ogni giorno barre, notizie, fondamentali, calendari e cambi dai suoi connettori, e i dati macro
dalle fonti libere (BCE, FRED, ForexFactory, SEC EDGAR). La raccolta manda a Neurograph **una copia di quello che
SMTrading ha già scaricato**, senza nessuna chiamata in più ai fornitori. Regola del progetto rispettata: SMTrading
chiama Neurograph, mai il contrario.

## Cosa si manda

- **Router dei dati di mercato** (`marketdata/router.py`, `_fetch`): ogni risultato nuovo di un fornitore, subito dopo
  la scrittura in cache. Solo i mancati colpi della cache (una riga per chiamata vera al fornitore; le chiamate uguali
  in contemporanea sono già unite dal single-flight). Per riga: il fornitore che ha risposto, la capacità, la classe
  dello strumento, gli argomenti della richiesta (simbolo/i, timeframe, intervallo…) e il risultato **identico al testo
  messo in cache**.
- **Fonti libere** (`datasources/base.py`, `DataSource._get`): ogni risposta riuscita, capacità `fonti`, fornitore = nome
  della fonte. Gli argomenti sono l'URL senza query e i parametri **senza quelli segreti** (ogni nome che contiene
  key/token/secret/password/signature/auth: es. `api_key` di FRED); se il valore segreto compare nel corpo è sostituito
  da `••••`. Le intestazioni (lo user agent di SEC con l'indirizzo) non sono mai lette.

Capacità scelte di default: `bars` (le barre sopra il minuto: 5m, 15m, 1h, giornaliere, settimanali), `news`,
`fundamentals`, `calendar`, `fx`, `fonti`. Spente di default ma attivabili: `bars1m` (le barre al minuto: il job
notturno «neurograph barre1m» le manda già a Neurograph, e il suo recupero di anni di storia passa dal router e
riempirebbe da solo lo stream e gli invii), `quote` (nel percorso della cache passa solo la quota estesa pre/post
mercato), `search`, `screener`. Quale delle due vale per le barre lo decide il timeframe della richiesta; la riga
porta `capacita` = `bars1m` per quelle al minuto.

## Cosa NON si manda

- le quote ordinarie (prendono un altro percorso del router, molto frequente: mai inoltrate);
- i flussi in streaming (tick e barre in tempo reale) e il `get_day_change` della mappa dei settori;
- le chiamate Yahoo della pagina Mercati (`marketsportal`), che non passano dal router;
- i risultati letti dalla cache, i risultati vuoti (`[]`, `{}`, `null`), i fallimenti;
- nulla di agenti, ordini, portafogli: quelli hanno già il loro invio notturno.

## Impostazione

`app_settings["neurograph_raccolta"]` = `{"on": false, "capacita": [...], "fornitori_esclusi": []}`.
Pagina **Neurograph** del portale (solo admin), riquadro «Raccolta per Neurograph»: interruttore, caselle dei dati,
fornitori esclusi, stato. API: `GET/PUT /api/neurograph-raccolta`, `GET /api/neurograph-raccolta/stato`; ogni PUT va nel
registro di audit (`admin:neurograph_raccolta`).

Il router gira in più processi (API con l'MCP, worker) senza sessione del database: l'impostazione **efficace** è copiata in
Redis (`neurograph:raccolta:impostazioni`), scritta dal PUT e riscritta dal job del worker a ogni giro (5 minuti). È
accesa solo se l'impostazione è accesa **e** c'è `SMT_NEUROGRAPH_EXPORT_KEY` (senza destinazione non si raccoglie). Ogni
processo la rilegge al massimo una volta al minuto.

## Come non disturba le chiamate

- Il router chiama `tee_soon`, che non fa I/O: con la raccolta spenta (impostazione in memoria) ritorna subito, accesa
  crea un task in sottofondo. Il risultato restituito, la cache e la gestione degli errori non cambiano.
- Nel task ogni chiamata a Redis ha un timeout di 2 s; ogni errore è inghiottito, contato (`errori`) e scritto nel log
  al massimo ogni 5 minuti.
- **Nessun tetto sui dati**: nessun limite di dimensione per risultato, nessun limite al giorno, lo stream Redis
  `neurograph:raccolta` non viene tagliato. Resta piccolo perché il job lo manda di continuo.
- L'unico limite rimasto è di sicurezza: al massimo 500 copie in attesa di essere scritte in Redis. Oltre, la copia non
  si tiene ed è contata (`coda_piena`), visibile nella pagina tra le righe «non tenute».

## Invio continuo, a pezzi

Job del worker «neurograph raccolta» (`neurograph/raccolta_job.py`), ogni 5 minuti a qualsiasi ora, con la chiave e la
raccolta accesa. Un giro legge lo stream in ordine di id, fino all'ultimo id presente all'inizio del giro, e lo taglia
in **pezzi**: righe consecutive dello stesso giorno UTC (il giorno dell'id dello stream: orologio di Redis, che cresce
soltanto), fino a circa 48 MB di corpo ciascuno (una sola riga più grande va in un pezzo da sola). Contratto
(concordato con Neurograph):

    POST {SMT_NEUROGRAPH_EXPORT_URL}/mercato/{AAAA-MM-GG}
    Authorization: Bearer <chiave>     Content-Type: application/x-ndjson
    X-SMT-Export-Id: smtrading:mercato:{giorno}:{pezzo}     X-SMT-Rows: <n>

- `{pezzo}` = i millisecondi dell'id dello stream della prima riga del pezzo seguiti dal suo numero di sequenza su 3
  cifre: `1764633600123-0` → `1764633600123000`. Una sequenza da 1000 in su vale 999 (caso rarissimo: più di mille
  righe nello stesso millisecondo); un'eventuale collisione è innocua per la regola qui sotto.
- Neurograph tiene ogni pezzo a parte (`mercato/{giorno}/{pezzo}.jsonl`). Lo stesso pezzo con le stesse righe o meno:
  200 «già presente»; con più righe: sostituisce quello salvato. Un pezzo rimandato può solo crescere (le righe si
  aggiungono in ordine di id), quindi riprovare è sempre sicuro.
- Risposte come per gli altri invii: 201 nuovo, 200 presente o sostituito, 400 formato, 401/403 chiave.
- Dopo un 200/201 si cancellano dallo stream **esattamente** le righe di quel pezzo. Altrimenti restano: il resto di quel
  giorno aspetta il giro dopo (gli altri giorni proseguono); Neurograph irraggiungibile o chiave rifiutata chiudono il
  giro. Niente versioni, niente `job_runs`, nessuna migrazione.
- Stato per la pagina, in Redis: l'ultimo pezzo inviato (giorno, pezzo, righe, byte, risposta HTTP, ora), i pezzi e i
  byte inviati oggi, la lunghezza dello stream.

Una riga JSON per risultato: `{"id", "ts", "capacita", "fornitore", "classe", "chiave", "dati"}` — `id` è l'id dello
stream (unico, utile per togliere i doppi), `ts` l'ora UTC, `chiave` gli argomenti della richiesta (oggetto), `dati` il
risultato come oggetto JSON (la risposta CSV della BCE resta testo).

Neurograph archivia anche i file ricevuti sul suo NAS.

## Volumi

Dipendono da quanto lavorano agenti e job: ogni mancato colpo della cache è una riga. Le barre sono la parte più
pesante (centinaia di barre per richiesta). Senza tetti, tutto va a Neurograph; la memoria di Redis resta bassa finché
gli invii riescono (lo stream tiene circa cinque minuti di raccolta). Se Neurograph resta irraggiungibile a lungo lo
stream cresce senza limite: la pagina mostra le righe in attesa e la più vecchia, da guardare in quel caso (per
svuotarlo: spegnere la raccolta e `redis-cli DEL neurograph:raccolta`).

## Installazione (Matteo)

1. Rivedere e unire il ramo `raccolta-neurograph`. Nessuna migrazione, nessuna variabile nuova: usa
   `SMT_NEUROGRAPH_EXPORT_URL` e `SMT_NEUROGRAPH_EXPORT_KEY` già presenti.
2. Ricostruire e riavviare API e worker (il router e le fonti girano in entrambi) e ricostruire il portale (riquadro nuovo).
3. La raccolta parte **spenta**. Prima di accenderla, Luca deve aver attivato su Neurograph
   `POST /api/dati/smtrading/mercato/{giorno}` con i pezzi (contratto qui sopra).
4. Accenderla dalla pagina Neurograph → «Raccolta per Neurograph» (oppure `PUT /api/neurograph-raccolta {"on": true}`).
5. Verifica lato SMTrading: entro cinque minuti «Ultimo invio … confermato» e «Inviati oggi» crescono; le righe in
   attesa restano poche (`redis-cli XLEN neurograph:raccolta`); nel log del worker `raccolta … part …: confirmed`.
6. Verifica lato Neurograph: i file `mercato/{giorno}/{pezzo}.jsonl`, con il numero di righe di `X-SMT-Rows`.
7. Per spegnere: interruttore nella pagina. Da spenta non si raccoglie e non si invia: le righe rimaste aspettano la
   riaccensione; per buttarle: `redis-cli DEL neurograph:raccolta`.
