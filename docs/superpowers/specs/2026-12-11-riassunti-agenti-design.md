# Uso 4 · Riassunti per gli agenti (modello locale) — progetto

Data: 11/12/2026 · ramo `feat/uso4-riassunti-agenti` · idea n. 4 di `docs/idee/2026-12-09-usi-scheda-video-16gb.md`
(approvata da Matteo: si costruisce adesso, si accende solo dopo il banco prova dei modelli).

## Intento

Gli agenti Claude, a ogni ciclo, leggono liste di notizie grezze (`get_news` con 20 elementi per chiamata, il News
Analyst ogni 2 ore, il Market Analyst nei due briefing, PM e RM prima delle proposte). Il modello locale le
**pre-digerisce**: per ogni simbolo in posizione un riassunto breve e strutturato, in italiano, che l'agente legge al
posto della lista. Meno caratteri letti = meno abbonamento consumato. Il modello prepara e segnala, **non decide mai**:
nessuna scrittura su ordini o rischio, solo una lettura in più per gli agenti.

## Cosa produce

Per simbolo e per finestra, un riassunto (JSON) con:

- `testo`: al massimo ~600 caratteri, italiano, scritto dal modello;
- `punti`: al massimo 5 fatti, ciascuno con le fonti (`n3` → id della notizia, `e1` → evento);
- `tono`: positivo | negativo | misto | neutro (opinione del modello);
- parti scritte **dal codice, mai dal modello**: `gravi` (le notizie che la sentinella legge come gravi, con titolo,
  fonte, ora e link copiati dal database), `conteggi` (notizie, gravi, positive, negative), `mercato` (ultima
  chiusura, precedente, variazione % a 1 e 5 giorni da `bars_1d`, ultimo prezzo dalla cache delle quotazioni),
  `eventi` (utili e documenti SEC del simbolo, da `calendar_events`, 7 giorni indietro e 14 avanti);
- `misura`: caratteri (e token stimati, caratteri/4) di ciò che l'agente avrebbe letto con `get_news` +
  `get_events_history` sugli stessi elementi, contro i caratteri del riassunto; `risparmio_pct`.

Senza notizie né eventi nella finestra il riassunto è fatto dal codice («Nessuna notizia nel periodo»), senza
chiamare il modello.

### Verifica (il riassunto si scarta se non passa)

1. JSON leggibile con `testo`, `punti`, `tono` validi; ogni fonte citata esiste negli input; almeno una fonte per punto.
2. **Numeri**: ogni numero del testo e dei punti deve comparire negli input (stesso valore, con virgola o punto, con
   o senza separatore delle migliaia, segno ignorato). Un numero inventato o calcolato dal modello → scartato.
3. **Simboli e sigle**: ogni parola tutta maiuscola (2–6 caratteri, anche `ENI.MI`) deve comparire negli input o fra
   le sigle comuni (USA, UE, BCE, FED, CEO, PIL, ETF, EPS, SEC, FDA, …).
4. Testo non vuoto e non oltre 2× la lunghezza prevista.

Scartato → il riassunto precedente di quella finestra si cancella (meglio «mancante» che vecchio: l'agente torna a
`get_news`), il motivo va nello stato, e gli stessi input non si riprovano per 6 ore.

## Quando gira

Lavoro del worker «riassunti modello locale» (ogni 60 s, dietro il cancello d'avvio come gli altri):

- **giorno**: una volta al giorno dalle 07:30 di Roma (prima della scansione del News Analyst delle 08:30 e del
  briefing delle 08:45), ultime 24 ore;
- **intraday**: dalle 09:00 alle 22:00 di Roma, al massimo un rifacimento all'ora per simbolo e solo se gli input sono
  cambiati (impronta degli id di notizie/eventi e dell'ultima chiusura), da mezzanotte di Roma a ora.

Universo (decisione di Matteo dell'11/12), al massimo 60 simboli, in quest'ordine di priorità: i simboli in
posizione nei portafogli non archiviati, poi quelli delle proposte aperte (decisioni `proposal` degli ultimi 3 giorni
senza esito che le chiude, `approvata`/`respinta`, e senza `approval` o `veto` con lo stesso `details.ref`), poi
quelli delle watchlist degli agenti: sono ciò che gli agenti leggono prima di entrare. Al massimo 4 riassunti per giro di
60 s (il modello lavora qualche secondo a riassunto; la classificazione resta libera di girare).

## Interruttore e modello (spenti all'arrivo)

- Interruttore `riassunti` in `newsllm.switches` (pagina «Elaborazioni GPU»), **spento** di base; serve anche
  l'interruttore generale `modello`.
- Modello del lavoro `riassunti` in `newsllm.modelli`: **non scelto** di base (il «?» di Matteo). Senza modello il
  lavoro non fa nulla e lo dice nello stato («nessun modello scelto per i riassunti»): **mai** il modello di un altro
  lavoro o quello del connettore. Sulla pagina, nella scheda «Modelli», la voce «Riassunti per gli agenti» con
  l'opzione «nessuno (spento)».
- Stato in `app_settings` `newsllm.riassunti.state`: `stato` (spento | senza_modello | attivo), `motivo`,
  `ultimo_giro` {at, fatti, scartati, errore}, `oggi` {giorno, fatti, scartati, caratteri_prima, caratteri_dopo},
  `ultimi_scarti` (al massimo 10, con motivo).

Dove stanno i riassunti: Redis `riassunti:<giorno|intraday>:<SIMBOLO>` (30 h / 12 h). Nessuna migrazione.

## Uscita per gli agenti (MCP, sola lettura)

`get_digest(symbols?, finestra="giorno"|"intraday")`: senza `symbols` lo stesso insieme del lavoro ristretto
all'agente (posizioni dei suoi portafogli, poi le loro proposte aperte, poi le sue watchlist), al massimo 60. Risponde `{finestra, riassunti: [...], mancanti: [simboli senza riassunto], stato, nota}`.
Ogni risposta conta in Redis (`riassunti:serviti:<data>`: chiamate, riassunti, caratteri_prima, caratteri_dopo) il
risparmio **effettivo** (quanto avrebbero letto e quanto hanno letto).

Ruoli: Portfolio Manager, Risk Manager, Market Analyst, News Analyst (chi oggi legge `get_news`).

Portale: `GET /api/elaborazioni-gpu/riassunti` (stato, risparmio servito negli ultimi 7 giorni). Nessuna nuova
pagina: i numeri per mostrare il risparmio sono lì.

## Fonti

Solo dati che SMTrading ha già: `news_items` + `news_classifications` (notizie già raccolte dai fornitori e lette dal
modello), `calendar_events` (utili dai fornitori, documenti SEC EDGAR già raccolti dallo «storico dati»),
`bars_1d` e la cache delle quotazioni. **Nessuna fonte nuova**, nessuna richiesta esterna: niente da verificare su
termini o robots.

## Testo proposto per le istruzioni degli agenti (da pubblicare dal responsabile, non in questo ramo)

Per News Analyst (scansione rapida, punto 3) e Market Analyst (§C24, sezione «Notizie e documenti»), PM e RM:

> **Riassunti del modello locale** (`get_digest`, sola lettura). Prima di `get_news`, chiama `get_digest` sui simboli
> (`finestra: "intraday"` nelle scansioni del giorno, `"giorno"` al mattino). Per ogni simbolo hai: testo breve,
> punti con le fonti, `gravi` (copiate dal database, complete) ed `eventi`. Se un simbolo è in `mancanti`, o
> `stato` non è `attivo`, o ti serve il dettaglio di una notizia, usa `get_news` come sempre. Il riassunto è
> l'opinione del modello locale, non una fonte: i numeri sono verificati contro le notizie, ma prima di agire su un
> fatto apri la notizia (link in `gravi` o con `get_news`). Mai un segnale d'ordine.

## Test

- unità (senza DB): verifica dei numeri (virgola/punto, migliaia, segno, numeri inventati), delle sigle, del JSON
  (fonti inesistenti, tono non valido, testo vuoto o troppo lungo), costruzione degli input e della misura;
- integrazione (Postgres + Redis di prova, server del modello finto con `httpx.MockTransport`):
  interruttore spento → nulla; modello non scelto → nessuna chiamata e stato «senza_modello»; riassunto buono →
  in Redis con misura; numero inventato → scartato e precedente cancellato, stessi input non riprovati; nessuna
  notizia → riassunto del codice senza chiamata; intraday rifatto solo se gli input cambiano;
- impostazioni e pagina GPU: interruttore spento di base, modello `None` di base, scelta e ritorno a «nessuno»;
- MCP: `get_digest` legge, conta il servito, `mancanti`; ruoli (`test_mcp_roles.py`) ed esempio;
- web: la scheda «Modelli» mostra «nessuno (spento)» per i riassunti.

## Decisioni aperte per Matteo

- Quale modello (dopo il banco prova): il compito chiede di copiare numeri senza inventarli; i modelli 9B–14B sono i
  candidati naturali. Se diverso dal modello della classificazione, llama-swap cambia modello a ogni passaggio
  (qualche secondo): valutare di usare lo stesso.
- Pubblicazione del testo per gli agenti (sopra) dopo l'accensione.
