# Raccolta per Neurograph — progetto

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
riempirebbe da solo il tetto del giorno), `quote` (nel percorso della cache passa solo la quota estesa pre/post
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
- Nel task ogni chiamata a Redis ha un timeout di 2 s; ogni errore è inghiottito, contato e scritto nel log al massimo
  ogni 5 minuti. Al massimo 500 task in attesa, oltre si scarta (contato).
- Limiti: risultato oltre 1 MB non tenuto; **tetto di 60 MB di risultati per giorno UTC** (il giorno deve stare in un
  file da 64 MB), oltre non si tiene (contato); lo stream Redis `neurograph:raccolta` è tagliato a circa 300.000 righe.
  I contatori (`neurograph:raccolta:scartati`) e i byte del giorno si vedono nella pagina.

## Invio notturno

Job del worker «neurograph raccolta» (`neurograph/raccolta_job.py`), ogni 5 minuti; invia solo dalle 00:40 alle 07:00
di Roma e solo con la chiave. Stesso contratto dell'invio notturno:

    POST {SMT_NEUROGRAPH_EXPORT_URL}/mercato/{AAAA-MM-GG}
    Authorization: Bearer <chiave>     Content-Type: application/x-ndjson
    X-SMT-Export-Id: smtrading:mercato:{giorno}:1     X-SMT-Rows: <n>

Una riga JSON per risultato: `{"id", "ts", "capacita", "fornitore", "classe", "chiave", "dati"}` — `id` è l'id dello
stream (unico, utile per togliere i doppi), `ts` l'ora UTC, `chiave` gli argomenti della richiesta (oggetto), `dati` il
risultato come oggetto JSON (la risposta CSV della BCE resta testo).

- Il giorno è il **giorno UTC dell'id dello stream** (orologio di Redis, che cresce soltanto): un giorno si manda 10
  minuti dopo la sua fine, e da allora non può più ricevere righe. Così un giorno parte sempre intero con versione 1.
- Al massimo 3 giorni per giro, il più vecchio prima. Confermato (200/201): le righe sono cancellate dallo stream e il
  giorno è segnato in `job_runs` (`neurograph mercato`, `AAAA-MM-GG:1`). Non riuscito: le righe restano e il giro dopo
  riprova lo stesso giorno con la stessa versione (se Neurograph l'aveva già salvato risponde 200 «già presente»:
  confermato). Una versione più alta non serve mai e sarebbe dannosa (sostituirebbe il giorno).
- Se un giorno supera comunque 64 MB (caso limite: il tetto di 60 MB è sui risultati), si tolgono le righe più grandi
  finché sta nel file; sono contate (`omessi_file_pieno`).
- Nessuna migrazione: lo stato sta in Redis e in `job_runs`.

## Volumi

Dipendono da quanto lavorano agenti e job: ogni mancato colpo della cache è una riga. Le barre sono la parte più
pesante (centinaia di barre per richiesta). Il tetto di 60 MB/giorno limita sia la memoria di Redis (lo stream tiene in
pratica uno o due giorni) sia il file. La pagina mostra i byte di oggi: se si tocca spesso il tetto, conviene escludere
un fornitore o una capacità, oppure concordare con Neurograph un file in più parti.

## Installazione (Matteo)

1. Rivedere e unire il ramo `raccolta-neurograph`. Nessuna migrazione, nessuna variabile nuova: usa
   `SMT_NEUROGRAPH_EXPORT_URL` e `SMT_NEUROGRAPH_EXPORT_KEY` già presenti.
2. Ricostruire e riavviare API e worker (il router e le fonti girano in entrambi) e ricostruire il portale (riquadro nuovo).
3. La raccolta parte **spenta**. Prima di accenderla, Luca deve aver attivato su Neurograph
   `POST /api/dati/smtrading/mercato/{giorno}` (stesso contratto, righe salvate così come sono).
4. Accenderla dalla pagina Neurograph → «Raccolta per Neurograph» (oppure `PUT /api/neurograph-raccolta {"on": true}`).
5. Verifica lato SMTrading: entro pochi minuti «In attesa di invio» cresce; `redis-cli XLEN neurograph:raccolta`.
6. Verifica lato Neurograph: la notte dopo (dalle 00:40) la pagina mostra «Ultimo invio … confermato»; nel log del
   worker `raccolta 2026-…: confirmed`; su Neurograph il file `mercato` del giorno con lo stesso numero di righe.
7. Per spegnere: interruttore nella pagina. Le righe già raccolte partono comunque la notte dopo; per buttarle:
   `redis-cli DEL neurograph:raccolta`.
