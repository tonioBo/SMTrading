# Fiume dei flussi: TV contro portale (04/12/2026)

Richiesta di Matteo del 04/12: «controllami il fiume di flussi della tv, non mi pare identico
come flussi a quello sul portale». Controllo fatto sul codice e sui dati veri (sola lettura,
nel contenitore `api`).

## Come sono fatti i due

- **Portale** (`web/src/pages/FlowRiver.tsx`): legge sette indirizzi separati: mappa (ogni
  minuto), riepilogo della finestra scelta (ogni 10 s, di partenza 1 minuto), eventi (ogni 2 s),
  sveglie e stato degli agenti da Paperclip (ogni 30 s), scambi tra agenti da Paperclip (ogni
  30 s), salute dei nodi (ogni 15 s), fonti dei prezzi (solo con la lente aperta).
- **TV** (`web/src/tv/FlowScreen.tsx`, la stessa pagina sia nel browser `/tv` sia nell'app
  «SMTrading TV» della Samsung): un solo indirizzo, `/api/tv-display/flow`, letto ogni 3 s.
- **App della TV**: non disegna da sola. È un'app web Tizen che contiene la stessa pagina della
  TV (copiata nel pacchetto da `scripts/tv-app.sh build`). Disegna con lo stesso
  `RiverCanvas.ts` del portale. Quindi il confronto riguarda solo i dati che le arrivano e come
  li passa al disegno.

## Differenze trovate (prima della correzione)

| Cosa | Portale | TV prima | Uguale? |
|---|---|---|---|
| Nodi (agenti, MCP, Prezzi, Fonti dati, Sestante, Storico prezzi, Telegram, broker, Paperclip, Portale, Schermo TV…) | mappa del server | stessa mappa | sì (52 e 52) |
| Nastro «Fonti» in basso (Polymarket, Kalshi spento, fornitori di prezzi…) | dalla mappa | dalla stessa mappa | sì |
| Collegamenti tra agenti (chi ha parlato con chi in Paperclip) | presenti | **mancavano**: la TV chiedeva la mappa senza gli scambi | **no** (80 contro 72: mancavano 8 collegamenti agente ↔ agente) |
| Scie degli scambi tra agenti (compito, risposta, commento, passaggio) | impulsi sul collegamento agente ↔ agente | **nessuna** | **no** (68 scambi nelle ultime 26 ore mai disegnati sulla TV) |
| Sveglie di Paperclip verso gli agenti | impulsi Paperclip → agente | **nessuna** | **no** (500 sveglie lette da Paperclip, nessuna sulla TV) |
| Stato degli agenti (lavora, dorme, in pausa, errore) | anello sul nodo | **nessuno** | **no** (9 agenti con stato) |
| Eventi del database (chiamate MCP, ordini, prezzi, connettori, storico prezzi letto/scritto, Telegram, letture TV, portale) | stessi eventi | stessi eventi | sì (100 e 100) |
| Quanti eventi per lettura | fino a 500 | fino a 300 | quasi (conta solo nei momenti di traffico altissimo) |
| Larghezza delle correnti e impulsi «di fondo» | finestra di 1 minuto (il primo bottone) | finestra di 5 minuti | **no** |
| Conteggio degli scambi tra agenti nella larghezza delle correnti | sì | **no** (il riepilogo della TV non li riceveva) | **no** |
| Salute dei nodi (anelli colorati) | sì | sì | sì |
| Lettura | eventi ogni 2 s | tutto ogni 3 s | quasi (gli impulsi arrivavano un po' più raggruppati) |
| Animazione a riposo | stesso disegno (`RiverCanvas`) | stesso disegno | sì |
| Elenco delle chiamate e grafico piccolo | presenti | tolti (richiesta di Matteo del 02/12) | voluto, resta così |
| Moviola, lente, schede al passaggio del mouse, filtri | presenti | assenti (la TV non ha comandi) | voluto |

Numeri veri della prova «prima» (04/12 ore 07:17, mercati chiusi, agenti fermi dalle 22:41 del
03/12): nodi 52 / 52, collegamenti 80 / 72, eventi 100 / 100, correnti nel riepilogo 5 (1
minuto, portale) contro 7 (5 minuti, TV), stati degli agenti 0 sulla TV.

## Cosa è cambiato

- Nuovo `backend/src/smtrading/flow/live.py`: la ricetta unica del Fiume dal vivo (mappa con i
  collegamenti tra agenti, riepilogo della finestra con gli scambi tra agenti, sveglie e scambi
  degli ultimi 15 minuti come impulsi, stato degli agenti). La usano sia le pagine del portale
  (`admin/routes_flow.py`) sia lo schermo TV (`tv/display.py`): niente codice doppio.
- `GET /api/tv-display/flow` (sempre e solo con il link della TV, solo amministratori) ora dà
  anche `window`, `agents` (stato di ogni agente) e, dentro `events`, le sveglie e gli scambi tra
  agenti; accetta `window=1|5|15`. Senza `window` resta 5 minuti, così l'app già installata
  continua a disegnare giusto finché non viene reinstallata. Legge fino a 500 eventi come il
  portale. Nessun dato nuovo inventato: tutto viene da database e Paperclip, come nel portale.
- `web/src/tv/FlowScreen.tsx`: chiede la finestra di 1 minuto del portale, legge ogni 2 s,
  passa al disegno lo stato degli agenti; lo stato degli agenti si calcola con la stessa
  funzione del portale (`agentStatesOf` in `RiverCanvas.ts`).

## Dopo la correzione

Stessa prova sui dati veri (04/12 ore 07:27), con il codice nuovo caricato in memoria nel
contenitore `api` (nulla scritto):

| | Portale | TV |
|---|---|---|
| Nodi | 52 | 52 |
| Collegamenti | 80 | 80 (anche gli 8 tra agenti) |
| Eventi (database + sveglie e scambi degli ultimi 15 minuti) | 104 | 104, gli stessi |
| Correnti nel riepilogo (1 minuto) | 5 | 5, le stesse |
| Contatori in alto | uguali | uguali |
| Stato degli agenti | 9 | 9 |

Alle 07:27 non c'erano sveglie né scambi negli ultimi 15 minuti (ultimi alle 22:41 del 03/12):
la prova automatica `test_tv_screen_draws_the_portal_flows` controlla che con una sveglia e degli
scambi veri di Paperclip (simulato) la TV riceva gli stessi impulsi del portale.

## Da fare

- Mettere in linea (agenti fermi): la pagina `/tv` nel browser si aggiorna da sola.
- **App della TV: va reinstallata** (`scripts/tv-app.sh install <indirizzo TV>`, con l'ok di
  Matteo) per avere finestra di 1 minuto, stato degli agenti e lettura ogni 2 s. Anche senza
  reinstallarla, dopo la messa in linea riceve già i collegamenti tra agenti, le sveglie e le
  scie degli scambi (vengono dal server).
