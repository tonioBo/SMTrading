# Controllo del portale sui dati veri (04/12/2026)

Perché: un errore è rimasto nascosto per un giorno. Obiettivo: provare sui dati veri che ogni
pagina e ogni numero del portale sono giusti, trovare quello che si è rotto in silenzio e
correggerlo. Zona controllata: portale, schermo TV, coerenza dei numeri, Fiume dei flussi.

Come: tutto in **sola lettura** sulla produzione. Il server è stato caricato dentro il
contenitore `api` con l'identità dell'amministratore e chiamato solo con letture (GET), mai
scritture, ordini o modifiche in Paperclip. Le pagine sono state aperte in un browser vero
(Chromium) sul portale vero `https://192.168.30.7`; ogni chiamata `/api` del browser è stata
girata al server caricato in sola lettura, ogni altra (POST, PUT…) bloccata, il canale in tempo
reale `/ws` aperto ma muto. Ore 09:00–10:20.

## Esito in breve

| # | Cosa | Esito |
|---|---|---|
| 1 | Ogni indirizzo che il portale e la TV chiamano esiste nel server, con lo stesso metodo | **OK** (258 chiamate nel codice, nessuna senza indirizzo) |
| 1 | Ogni indirizzo letto sui dati veri (589 letture) | **OK** nessun errore 5xx; 2 lenti (sotto) |
| 2 | Numeri: Cruscotto, Obiettivi, TV, portafogli, strategie, diario, pagella | **OK**, differenze tutte spiegate (sotto) |
| 2 | Nome della campagna sulla TV | **KO → corretto** |
| 3 | Tutte le 36 pagine nel browser | **OK** nessun errore di pagina, nessuna lettura fallita; **KO → corretto**: 6 errori in console su ogni pagina (caratteri bloccati) |
| 4 | Fiume dei flussi: collegamenti disegnati contro quello che passa davvero | **KO → corretto**: 2 collegamenti disegnati che niente percorreva |
| 5 | Schermo TV con il link dello schermo, elenco schermate | **OK** |
| – | Pagina «Segnali» lenta | **KO** (16–17 s quando la copia di un minuto è scaduta), non corretto: vedi sotto |

## 1. Indirizzi chiamati dal portale

- **Controllato**: tutti i `"/api/…"` scritti in `web/src` (portale, pagina `/tv`, app della
  TV), confrontati con gli indirizzi del server (`create_app().openapi()`), metodo compreso
  (anche `method: on ? "PUT" : "DELETE"`).
- **Evidenza**: 258 chiamate (141 GET, 74 POST, 21 PUT, 12 PATCH, 10 DELETE): tutte hanno il
  loro indirizzo nel server.
- **Esito**: OK.
- **Nuovo controllo automatico**: `backend/tests/unit/test_web_routes_exist.py` fallisce se una
  pagina chiama un indirizzo che il server non ha (o con un metodo che non ha).

Letture vere (589 GET su ogni indirizzo di lettura, con gli id veri di 27 portafogli, 9 agenti,
1 campagna, istruzioni, collegamenti broker, regole, ricerche, operazioni, eventi del Fiume):

- 555 risposte 200. Le altre 34 erano mie domande sbagliate (parametri fuori elenco, es.
  `window=60` invece di 1/5/15/today; `POST /api/campaigns/templates` chiamato in GET) o
  `GET /api/reconciliation/{id}` per portafogli che la pagina non apre (archiviati / non
  collegati: la pagina apre solo quelli del suo elenco, e quelli rispondono tutti 200). Rifatte
  con i valori che usa il portale: tutte 200.
- Tempo mediano 0,01 s.
- **Lente (KO)**: `/api/signals` **16,2 s e 17,1 s** quando la copia di 60 s è scaduta (13
  strategie approvate, 96 titoli, le candele lette una strategia dopo l'altra, al massimo 4
  titoli insieme); dalla copia 0,03 s. La prima scheda aperta dopo ogni minuto aspetta 17 s.
  Non corretto ora: leggere più strategie insieme vuol dire più richieste al minuto ai fornitori,
  e durante la misura Alpaca ha già risposto «troppe richieste» (429, retrocesso per 2 minuti).
  Da decidere: tenere la copia calda dal worker o allungarla.
- `/api/markets/status` 6,3 s alla prima lettura (calendari di borsa non ancora caricati in
  questo processo; nel server vero li carica all'avvio), 3,6 s la seconda. Pagina Mercati:
  aperta in 9,5 s, quasi tutto in attesa di snapshot (5,2 s) e panoramica (5,0 s).

## 2. Numeri sullo stesso istante

Letti uno dopo l'altro alle 10:00:27 ora italiana (mercati europei aperti).

| Confronto | Numeri | Esito |
|---|---|---|
| Cruscotto «Totale» = somma dei portafogli | 63.024,68 € = 9.956,10 + 10.115,09 + 10.000 + 9.979,49 + 10.064,73 + 2.770,61 + 10.046,30 + 92,36 | OK |
| Cruscotto «di oggi» = somma | −1,14 € = 10,45 − 11,56 − 0,03 | OK |
| Totale degli obiettivi (Cruscotto) = i 3 portafogli della campagna | 30.090,52 € = 9.979,49 + 10.064,73 + 10.046,30 | OK |
| Obiettivi «Mensile +5%» = TV campagna | 30.089,43 € e 30.089,43 € (stessa rilevazione delle 09:56 ora italiana) | OK |
| Cruscotto 30.090,52 contro Obiettivi/TV 30.089,43 | 1,09 € di differenza = eToro 10.064,73 (adesso) contro 10.063,64 (rilevazione di 4 minuti prima); obiettivi e TV mostrano l'ora della rilevazione | OK, voluto |
| Parti dell'obiettivo = valore − partenza | −20,51 + 63,64 + 46,30 = 89,43 = 30.089,43 − 30.000 | OK |
| Valore di ogni portafoglio = liquidità + posizioni × prezzi | 8 portafogli su 8, differenza 0,00 € (es. Gemello eToro 2.188,85 + 7.926,24 = 10.115,09) | OK |
| Valore pagina portafoglio = valore sul Cruscotto | 8 su 8 uguali | OK |
| Registro contabile | `verify-balances` ok, nessun conto sbagliato; `verify-chain` ok su 337 registrazioni | OK |
| Strategie = Diario operazioni (stessa copia) | Alpaca −50,49 e −50,49; Moderato 33,13 e 33,13; Giornata −0,25 e −0,24 (somma di arrotondamenti al centesimo per operazione); eToro e Gemello si muovono di qualche decimo tra due copie lette a 37 s di distanza (prezzi diversi) | OK |
| Pagella (Risultati agenti) | squadra −20,70 € = guadagni realizzati −50,42 − 0,15 + 30,04 meno costi 0,15 | OK |
| Strategie contro guadagno del portafoglio | Alpaca −50,49 contro −20,51; Moderato 33,13 contro 46,30 | spiegato: il portafoglio tiene dollari in cassa (Alpaca 10.804,78 USD) che cambiano valore in euro col cambio; la pagina Strategie conta solo le operazioni |
| Andamento TV = Andamento sul Cruscotto | ritmo dell'obiettivo 642 € oggi su entrambi, stessi punti giorno per giorno | OK |
| Nome della campagna | TV «Campagna di dicembre» (dal file della roadmap), pagina Campagne «Campagna dicembre 2026» | **KO → corretto** |

Correzione: le schermate «Campagna e portafogli» e «Andamento della campagna» prendono il nome
della campagna attiva con le stesse date della roadmap (come la pagina Campagne); senza, quello
della roadmap. File: `backend/src/smtrading/tv/display.py`, prova in
`backend/tests/integration/test_tv_more_screens.py`.

## 3. Pagine nel browser

- **Controllato**: le 36 pagine di `web/src/routes.tsx` (con 4 portafogli, 1 operazione e 1
  agente veri per le pagine di dettaglio), sul portale vero, con Chromium. `/tv` provata a parte
  (punto 5), `/login` non serve.
- **Evidenza**: per ogni pagina 6–17 letture, tutte 200; nessun errore di pagina, nessun file
  mancante, nessuna scrittura tentata all'apertura.
- **KO → corretto**: 6 errori in console **su ogni pagina**: `Refused to load the font
  'data:font/woff2…'`. Le parti piccole dei caratteri Inter e JetBrains Mono finivano dentro il
  CSS come `data:`, che la regola di sicurezza del sito (font solo dal sito stesso) rifiuta.
  Effetto: rumore che nasconde gli errori veri, e i caratteri di quelle parti (lettere non
  latine) cadono su un carattere di riserva. Correzione: i caratteri sono sempre file
  (`web/vite.config.ts`); costruzione di prova: 0 `data:font` nel CSS.
- Avvisi nelle pagine, tutti veri e non errori del portale: connettore **BCE in errore**
  (ReadTimeout, ultimo controllo 09:55), **GDELT** «quota esaurita» (HTTP 429). Da guardare nella
  zona connettori.
- **Prove automatiche del portale (vitest)**: vedi in fondo.

## 4. Fiume dei flussi

- **Controllato**: 82 collegamenti della mappa contro 12.942 eventi veri degli ultimi 4 giorni
  (moviola a finestre di 24 h; gli impulsi al minuto restano 26 ore), più il codice che crea gli
  eventi.
- **Nessun evento fuori mappa**: ogni passo di ogni evento è su un collegamento disegnato.
- Collegamenti senza traffico nei 4 giorni, spiegati: arco tra agenti (vengono dagli scambi in
  Paperclip, non dalla moviola); Performance Auditor (nessuna chiamata); broker eToro demo,
  Alpaca reale, eToro reale (nessun ordine); Revolut X (nessun titolo cripto); Regole
  automatiche (spente fuori dalle prove); Sorveglianza → Motore e → Paperclip (nessun ordine di
  sistema né compito nei giorni letti); MCP → Storico (nessun agente ha mai chiamato
  `get_price_history` / `get_*_history`); Storico → Sestante (invio spento nella pagina
  Sestante, 0 invii); Sveglia → Telegram (le sveglie sono andate tutte al Portfolio Manager).
- **KO → corretto**: due collegamenti disegnati che **nessun evento poteva percorrere**:
  - **Prezzi → Gemelli**: i gemelli leggono le candele giornaliere chiuse, ma l'evento dei gemelli
    partiva dal Database. Ora ogni lettura conta un impulso «candele chiuse per i gemelli».
  - **Prezzi → Database** (controllo mensile della liquidità del catalogo): nessun evento. Ora
    l'esecuzione mensile conta un impulso.
  File: `flow/pulses.py`, `flow/events.py`, `twins/job.py`, `instruments/liquidity.py`.
- Percorsi nuovi richiesti: lettura della posta e della guida di Sestante e «Prova collegamento»
  dell'indirizzo (Portale → Sestante, 4 eventi veri), scritture dello storico dati (notizie, macro,
  sentiment… Fonti dati / Prezzi → Storico, 12 eventi veri): **presenti** e passano.
- **Nuovo controllo automatico** (`tests/unit/test_flow_map.py`): fallisce se un collegamento
  disegnato non è su nessun percorso che il codice degli eventi può creare.

## 5. Schermo TV

- **Controllato**: le letture `/api/tv-display/*` con il vero percorso del link dello schermo
  (intestazione `X-SMT-TV-Token` costruita in memoria dal link salvato, mai stampata), per l'unico
  schermo registrato (amministratore).
- **Evidenza**: senza link 401, link falso 401; con il link: `selection` 200 (6 schermate
  ammesse = le 6 del portale), `campaign` 0,06 s, `health` 1,9 s, `markets` 2,2 s, `orders`
  0,05 s, `campaign_chart` 0,19 s, `flow` (5 minuti e predefinito) 0,4 s: tutte 200.
- Elenco schermate uguale in server (`tv.service.SCREENS`), etichette del portale, pagina `/tv`
  e app installabile (`tvapp/TvApp.tsx`): 6 su 6. **Nuovo controllo automatico**:
  `backend/tests/unit/test_web_tv_screens.py`.
- Non verificato: la versione dell'app già installata sulla TV (serve collegarsi alla TV, e
  prima va chiesto a Matteo).

## Prove automatiche del portale (vitest)

- **Prima**: giro completo (100 file, 883 prove) con 2 fallite solo per il tempo, mentre alla
  macchina giravano anche le prove del server: «Settings › salva l'obiettivo settimanale» 5,3 s
  contro il limite di 5 s; «PortfolioDetail › portafoglio archiviato» banner trovato dopo 1,4 s
  contro l'attesa di 1 s. Da sole passano (59 su 59). I file più lenti: Markets 23 s, TvScreens
  22 s, Dashboard 20 s.
- **Correzione**: limite per prova 20 s e attesa di `findBy…`/`waitFor` 5 s
  (`web/vite.config.ts`, `web/src/test/setup.ts`); nessuna prova aspetta apposta che qualcosa
  non compaia, quindi non rallenta i giri buoni.
- **Dopo**: giro completo 100 file su 100, 883 prove su 883 (123 s). Server: 6.572 prove unità +
  integrazione toccate (liquidità, eventi del Fiume, gemelli, TV) passate.

## Correzioni (ramo `feat/controllo-portale`)

1. TV: nome della campagna come nel portale (`tv/display.py`).
2. Fiume: Prezzi → Gemelli e Prezzi → Database ora percorsi da impulsi veri.
3. Portale: caratteri come file, niente più 6 errori in console per pagina (`web/vite.config.ts`).
4. Tre controlli automatici nuovi: indirizzi chiamati dal portale, collegamenti del Fiume senza
   eventi, schermate TV uguali ovunque.
5. Prove del portale affidabili nel giro completo (tempi di attesa).

Nota sulla misura: la prova dei tempi della pagina Segnali (una lettura per strategia) ha fatto
rispondere ad Alpaca «troppe richieste» una volta (retrocesso fino alle 10:08, poi tornato da
solo). Nessun'altra conseguenza; non ripetuta.

## Da fare in produzione

- Mettere in linea ad agenti fermi (servono `api`, `worker` e `web`; anche `backup`, come sempre).
- Decidere sulla pagina Segnali lenta (copia calda dal worker o più lunga).
- Connettore BCE in errore da stamattina (zona connettori).
