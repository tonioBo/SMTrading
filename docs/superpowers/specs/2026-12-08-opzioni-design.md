# Opzioni su Alpaca: integrazione costruita e spenta

Data: 08/12/2026. Stato: **approvata da Matteo l'08/12 per le fasi 0–2**, con le decisioni della sezione
«Decisioni (08/12)», che prevalgono sul resto del testo; le domande 5–8 restano aperte. Piano:
`docs/superpowers/plans/2026-12-08-opzioni.md`.
Fase 1 (simulata, compiti 1–16 del piano) costruita l'08/12 sul ramo `feat/opzioni-fase1`, tutta spenta;
l'accensione segue la lista nel README («Opzioni (spente)» → «Messa in funzione»).

Decisione di Matteo dell'08/12: «per le opzioni per ora sviluppa l'integrazione ma teniamola spenta». Quindi
tutto quello che segue si costruisce, si prova nei test e resta **spento**: nessun portafoglio, nessun agente,
nessun conto vede un'opzione finché una persona non accende l'interruttore (e, per il denaro vero, un secondo
interruttore separato).

Contesto. L'08/12 abbiamo guardato `alpacahq/options-wheel` (un esempio dimostrativo della «ruota»: put coperte
da contanti, poi call coperte): utile per le idee, non per il codice. eToro non ha opzioni quotate; Alpaca sì:
opzioni su azioni ed ETF USA, conto di prova e reale, livelli di autorizzazione 1–3, ordini a mercato e a
limite, catene e istantanee con greche dall'API dati `v1beta1/options`, simboli OCC tipo `AAPL250117C00150000`.
Il conto reale Alpaca è piccolo e **di tipo cash**: niente margine, niente vendite allo scoperto «nude».

## In breve

- Nuova classe `us_option`. Un contratto è uno strumento come gli altri (riga in `instruments`, simbolo OCC),
  con una riga in più in `option_contracts` (sottostante, scadenza, strike, call/put, moltiplicatore).
- **Quantità in «azioni equivalenti»**: 1 contratto = `qty` 100, `lot_size` 100, prezzo = premio per azione
  (come lo quota il mercato). Così registro, posizioni, valutazione, controlli e commissioni percentuali
  funzionano senza toccare le ~30 moltiplicazioni `qty × prezzo` del codice; agenti e portale vedono e scrivono
  **contratti** (`qty / 100`).
- Fase 1: dati (catene, prezzi, greche, IV), strumento, ordini **simulati** di acquisto (apertura) e vendita
  (chiusura) di call e put, scadenza simulata, rischio, commissioni, portale, strumenti MCP nascosti. Tutto
  dietro l'interruttore.
- Fase 2: copia sul conto di prova Alpaca. Fase 3: call coperte e put coperte da contanti (vendita con
  garanzia), con il loro interruttore. Fase 4: conto reale, solo se e quando Matteo lo decide.
- Mai: opzioni vendute senza copertura, strategie a margine, spread a più gambe, opzioni su eToro o Trading 212.

## Cosa c'è oggi (i punti del codice che le opzioni toccano)

- `instruments/models.py`: `AssetClass` = `us_equity | eu_equity | crypto | forex` (salvata come testo, nessun
  vincolo nel database: aggiungere un valore non richiede migrazione dei dati). `lot_size`, `tick_size`,
  `shortable`, `market`, `provider_symbols`.
- `risk/models.py` `RiskProfile`: `allowed_asset_classes` **vuoto = tutte le classi** (il profilo Default e i
  portafogli della campagna hanno l'elenco vuoto). Una classe nuova sarebbe quindi ammessa da sola: per le
  opzioni la regola deve essere diversa (sotto, §1).
- `risk/settings.py`: soglie per classe (`DEFAULT_STALE_QUOTE_S`, `DEFAULT_SPREAD_BPS`), interruttori in
  `app_settings` (`{"on": bool}`), kill switch in `system_state`.
- `risk/checks.py` `_run`: whitelist, forma dell'ordine, stima del prezzo, valutazione del portafoglio (una
  quotazione vecchia di **qualsiasi** posizione blocca gli ordini che non riducono), short, limiti.
- `engine/pricing.py`: prezzi di esecuzione su bid/ask; un lato mancante viene **sintetizzato** dall'ultimo
  prezzo con lo spread di default; il «libro fantasma» del fornitore `alpaca` (IEX) troppo largo viene
  ignorato e si usa l'ultimo prezzo. Entrambe le regole sono sbagliate per le opzioni (§5).
- `marketdata/`: router per (classe, capacità) con priorità, cache Redis, quote orarie/giornaliere e limiti al
  minuto per connettore; fornitore `alpaca` a 200 richieste/minuto (condivise con lo storico dei prezzi);
  `quality.py` segna «sospetti» i salti di prezzo.
- `fees/`: regola = fisso per ordine + percentuale (+ scaglioni, minimo, massimo, cambio); preset per broker
  (`broker_presets.py`). Non esiste un costo «per contratto».
- `brokers/alpaca_core.py`: `supported_asset_classes = {us_equity, crypto}`; quantità, posizioni e ordini
  aperti letti e scritti in unità del broker; `fee_activities.py` registra le commissioni regolamentari che
  Alpaca addebita a parte (attività `FEE`).
- `corporate/actions.py`: dividendi e frazionamenti applicati ai portafogli simulati.
- `mcp/`: strumenti per ruolo (`roles.py`, `NO_ROLE`), impronta del catalogo (`catalog.py`) congelata da
  `tests/unit/test_mcp_catalog_frozen.py`: un cambio del catalogo rinfresca le sessioni di tutti gli agenti.
- `web/src/components/OrderForm.tsx`: un solo modulo d'ordine per tutte le classi.

## Obiettivi

1. Poter comprare (apertura) e vendere (chiusura) call e put su azioni ed ETF USA in un portafoglio
   **simulato**, con prezzi veri di Alpaca, commissioni giuste, scadenza gestita e limiti di rischio propri.
2. Poi copiare gli stessi ordini sul **conto di prova Alpaca** e allineare scadenze, esercizi e assegnazioni.
3. Poi, con un interruttore a parte, **call coperte** (dalle azioni già in portafoglio) e **put coperte da
   contanti** (contanti accantonati), la base della «ruota».
4. Tutto **spento** di default, accendibile a livelli: sistema, profilo di rischio, portafoglio; il denaro
   vero ha un interruttore suo.
5. Con l'interruttore spento il sistema è **identico a oggi**: stesso catalogo MCP (stessa impronta), stessi
   controlli, nessuna chiamata ai dati delle opzioni.

## Cosa non facciamo (non-obiettivi)

- **Opzioni vendute senza copertura** (call nude, put senza contanti accantonati): mai.
- **Margine**: il premio si paga solo con contanti; niente leva sulle opzioni, il valore delle opzioni non fa
  da garanzia per altro.
- **Spread e ordini a più gambe** (livello 3 di Alpaca, ordini `mleg`): non ora.
- **Opzioni su eToro** (non esistono) e su **Trading 212** (non le ha nell'API).
- Opzioni su **indici** (SPX, NDX: regolate in contanti, europee): non ora; solo azioni ed ETF.
- **Esercizio anticipato** chiesto da noi: mai nelle fasi 1–3 (chiudiamo vendendo).
- Opzioni nel **backtest**, nel Laboratorio, nelle regole automatiche e negli strumenti di Sestante: non ora
  (Alpaca ha lo storico delle opzioni solo da febbraio 2024; un backtest serio richiede dati a pagamento).
- Opzioni **0DTE** (che scadono oggi) e ordini fuori dall'orario normale (Alpaca li offre sul reale dal
  04/12/2026): esclusi in apertura, vedi §8.

## 1. L'interruttore

Quattro livelli, tutti **spenti** di default; servono tutti accesi perché un ordine su un'opzione passi.

| Livello | Dove | Default | Chi lo accende |
|---|---|---|---|
| Sistema | `app_settings` chiave `options` = `{"on": false, "live_on": false, "short_covered_on": false}` | spento | admin, dal portale (Impostazioni), con conferma e riga nel registro attività |
| Profilo di rischio | `risk_profiles.options_enabled` + limiti `options_*` (§8) | spento | admin, pagina Rischio |
| Portafoglio | `portfolios.options_enabled` | spento | admin, impostazioni del portafoglio |
| Denaro vero | `options.live_on` | spento | solo con decisione di Matteo (fase 4) |

Regole:
- `us_option` **non** è compresa nell'elenco vuoto `allowed_asset_classes` («tutte»): è ammessa solo se i tre
  interruttori (sistema, profilo, portafoglio) sono accesi. Scriverla in `allowed_asset_classes` non basta.
- Interruttore di sistema spento: nessun dato delle opzioni chiesto ad Alpaca (connettore `alpaca_options`
  anche lui disattivato di default), nessuno strumento `us_option` creato, pagine e campi del portale nascosti,
  strumenti MCP delle opzioni **assenti** dal catalogo, `place_order` su un simbolo OCC risponde «opzioni non
  attive».
- Spegnere dopo averle usate: le posizioni aperte restano, valutate e chiudibili (si può solo **vendere per
  chiudere**, come in «sola riduzione»); il lavoro della scadenza (§6) continua a girare finché c'è una
  posizione. Nessuna apertura nuova.
- Kill switch, blocchi di trading e «sola riduzione» valgono per le opzioni come per tutto il resto.
- L'interruttore è letto con una cache di al più 30 secondi; l'impronta del catalogo MCP dipende dal suo
  stato (§11).

## 2. Dati: catene, prezzi, greche, volatilità implicita

Fonte: Alpaca.
- **Elenco dei contratti** (API di trading, `GET /v2/options/contracts`, filtri per sottostante, scadenza,
  tipo, strike): simbolo, scadenza, strike, tipo, stile, moltiplicatore, negoziabile, interesse aperto,
  chiusura del giorno prima, consegna (`show_deliverables=true`) e `ppind` (contratto del programma «penny»).
  Pagine da 1.000 righe (`next_page_token`): AAPL fra 7 e 45 giorni ne ha più di 1.000, quindi si filtra
  anche per fascia di strike e si leggono le pagine. Letto **una volta per sottostante e per giorno** (cache 12 ore); il
  dettaglio di un contratto (`GET /v2/options/contracts/{simbolo}`) quando serve crearne lo strumento.
- **Istantanee della catena** (API dati, `GET /v1beta1/options/snapshots/{sottostante}` con filtri di scadenza,
  tipo e strike): ultimo prezzo, bid/ask con dimensioni, barre del giorno e del minuto, greche (delta, gamma,
  theta, vega, rho), volatilità implicita. Anche qui pagine da 1.000; nella prova solo 475 contratti su 1.000
  avevano greche e volatilità (mancano sui contratti molto nel denaro o senza scambi).
  Cache 60 secondi per (sottostante, scadenza, tipo, fascia di strike).
- **Prezzi dei contratti tenuti o negli ordini aperti** (`/v1beta1/options/quotes/latest` e
  `/trades/latest`, fino a 100 simboli per richiesta): passano dal router come le altre quotazioni, classe
  `us_option`, capacità `quote`, unico fornitore `alpaca_options`.
- **Feed**: il piano gratuito dà il feed `indicative` (scambi in ritardo di 15 minuti; quotazioni «indicative»,
  derivate e non il libro OPRA vero: confermato dalla documentazione e dalla prova dell'08/12); il feed vero
  `opra` oggi risponde 403 «OPRA agreement is not signed» e richiede l'abbonamento a pagamento (probabilmente
  lo stesso, Algo Trader Plus, da confermare quando si decide; darebbe anche i prezzi delle azioni in tempo
  reale chiesti dalla voce di roadmap
  «Lavoro in giornata con prezzi in tempo reale»). Il connettore ha il campo `feed` (`indicative` di default).
  Con `indicative` ogni esecuzione simulata e ogni valutazione porta l'avviso «prezzo indicativo».
- **Greche mancanti** (contratti senza scambi, feed indicativo): calcolate da noi con Black-Scholes
  (`options/greeks.py`, funzione pura: prezzo del sottostante, strike, giorni, tasso, volatilità), solo per
  mostrarle e per il delta del rischio, mai per eseguire.
- **Consumo**: connettore separato `alpaca_options` con limite suo (default **30 richieste/minuto**) e quote
  orarie/giornaliere come gli altri; le stesse chiavi del connettore `alpaca`. Alpaca conta 200 richieste al
  minuto **per conto** su tutte le API dati: il portale mostra la somma dei due limiti e avvisa sopra 200. La
  catena si chiede solo su richiesta (portale, agente), mai in un ciclo; un lavoro di fondo legge solo le
  quotazioni dei contratti tenuti o negli ordini aperti, a lotti di 100.

## 3. Il modello dello strumento

- Classe `AssetClass.us_option = "us_option"`.
- Simbolo canonico = simbolo OCC compatto come lo scrive Alpaca: radice (1–6 caratteri) + `AAMMGG` + `C|P` +
  strike × 1000 su 8 cifre. `AAPL250117C00150000` = call AAPL, scadenza 17/01/2025, strike 150. Parser e
  formattatore puri in `options/occ.py` (radici con cifre come `BRKB`/`BRK.B` e contratti «aggiustati» tipo
  `AAPL1…` compresi: la radice non è sempre il sottostante, il sottostante viene dal contratto di Alpaca).
  Alpaca usa proprio questo formato (`AAPL261216C00270000`, nome «AAPL Dec 16 2026 270 Call»).
- Riga in `instruments`: `asset_class = us_option`, `market` = mercato del sottostante (`NYSE`/`NASDAQ`, stesso
  calendario; niente orari estesi), `currency = USD`, `lot_size = 100`, `tick_size = 0.01`, `shortable =
  false`, `name` in italiano «AAPL call 150 · 17/01/2025», `source = auto`, `active = false` dopo la scadenza.
  Scatti di prezzo: Alpaca non li dà; `ppind = true` (programma «penny») → 0,01 $ sotto i 3 $ e 0,05 $ sopra
  (SPY, QQQ, IWM 0,01 $ sempre), `ppind = false` → 0,05 $ sotto i 3 $ e 0,10 $ sopra. Il limite si arrotonda
  allo scatto valido (in acquisto verso il basso, in vendita verso l'alto: mai peggio di quanto chiesto).
  Creata solo quando serve (un ordine, una posizione, un preferito): mai tutto il listino (centinaia di migliaia
  di contratti).
- Tabella nuova `option_contracts` (chiave `symbol` → `instruments.symbol`): `underlying` (→
  `instruments.symbol`), `root`, `expiry` (data), `strike`, `right` (`call|put`), `style`
  (`american|european`), `multiplier` (100), `standard` (false per i contratti aggiustati dopo frazionamenti o
  fusioni: consegna diversa da 100 azioni, letta da `deliverables`), `penny` (da `ppind`), `broker_id` (id del
  contratto Alpaca), `open_interest`, `oi_date`, `updated_at`.
- **Quantità**: `qty` = contratti × 100 («azioni equivalenti»); prezzo = premio per azione. Valore =
  `qty × prezzo` come per le azioni. Il broker e le persone parlano in contratti: la conversione è ai bordi
  (adattatore Alpaca, strumenti MCP, portale, report).

## 4. Ordini

Fasi 1–2 (solo lato lungo):
- **Comprare per aprire** (`buy_to_open`): `side = buy`, la posizione è ≥ 0.
- **Vendere per chiudere** (`sell_to_close`): `side = sell`, sempre `reduce_only` (mai sotto zero).
- Tipo: **a limite** per aprire. Per chiudere: a limite, oppure «a mercato» solo se c'è un bid e lo spread è
  entro il limite del profilo; nel simulatore e verso Alpaca un ordine «a mercato» di chiusura diventa un
  limite al bid (mai un ordine a mercato vero su un libro largo).
- Durata: solo `day` (Alpaca: tipi «market» e «limit», durata `day`, quantità intera, niente orari estesi né
  nozionale; documentazione letta l'08/12). Niente `gtc`,
  `valid_until`, stop, trailing, bracket, OCO, nozionale, frazioni: rifiutati con un messaggio chiaro.
- Quantità in contratti interi (multipli di 100 di `qty`), al massimo `options_max_contracts_order`.

Fase 3 (interruttore `options.short_covered_on` + profilo `options_short_covered`):
- **Vendere per aprire** (`sell_to_open`) solo come **call coperta** (azioni del sottostante tenute ≥ 100 ×
  contratti, non già impegnate) o **put coperta da contanti** (USD accantonati = strike × 100 × contratti, più
  le commissioni). **Comprare per chiudere** (`buy_to_close`) sempre ammesso.
- La garanzia si scrive in `option_collateral` (portafoglio, opzione, tipo `shares|cash`, quantità/importo):
  le azioni impegnate non si possono vendere, i contanti accantonati non contano come potere d'acquisto,
  finché l'opzione è aperta.

## 5. Esecuzioni simulate

Stesso motore (`engine/`), con tre regole proprie della classe:
- **Mai un lato sintetizzato**: senza ask non si compra, senza bid non si vende (l'ordine resta aperto fino
  alla fine della seduta e poi scade). Le opzioni lontane dal prezzo spesso non hanno bid: inventarlo
  dall'ultimo scambio sarebbe un prezzo falso.
- **Nessun «libro fantasma»**: il fornitore `alpaca_options` non è in `GHOST_BOOK_PROVIDERS`; uno spread largo è
  normale per le opzioni e si esegue sul lato del libro.
- Limite in acquisto eseguito quando ask ≤ limite, al prezzo dell'ask (mai meglio del libro); in vendita
  quando bid ≥ limite, al bid. Slittamento del portafoglio applicato come per le azioni. Nessuna esecuzione
  parziale; nessun controllo della dimensione del libro nella fase 1 (il tetto di contratti per ordine lo
  sostituisce).
- Esecuzione solo in seduta regolare (09:30–16:00 di New York; le chiusure anticipate del calendario valgono).
- Con il feed `indicative` l'esecuzione porta la nota «prezzo indicativo» (fill e registro attività).

## 6. Scadenza, esercizio, assegnazione

Regola base: **chiudiamo prima della scadenza**, così nel caso normale non c'è mai esercizio né consegna di
azioni (che sul conto cash piccolo non sarebbe nemmeno pagabile: 100 azioni × strike).

- **Regole di Alpaca il giorno della scadenza** (documentazione, 08/12): dalle 15:30 di New York non accetta più
  ordini che aprono o aumentano posizioni; una lunga nel denaro viene esercitata se ci sono potere d'acquisto
  (call) o azioni (put), altrimenti **Alpaca la vende lui** mentre è ancora nel denaro; alla pari o fuori dal
  denaro di norma scade, ma qualcuna appena fuori può essere venduta; le vendute coperte nel denaro vengono
  assegnate dopo la chiusura. Le richieste di esercizio fuori seduta sono rifiutate; «non esercitare» (DNE)
  solo il giorno della scadenza.
- **Chiusura prima della scadenza** (lavoro del worker ogni 5 minuti in seduta): `options_close_days_before`
  giorni di borsa prima della scadenza (default 1: il giorno prima), dalle 15:00 di New York, per ogni
  posizione lunga aperta manda «vendere per chiudere» a limite al bid (sorgente `system`, notifica). Senza bid
  riprova ogni 5 minuti fino alle 15:55. Si può chiudere prima a mano o dall'agente.
- **Alla scadenza** (dopo le 16:30 di New York del giorno di scadenza), per ciò che resta:
  - fuori dal denaro (OTM) → **scade senza valore**: posizione a 0, perdita del premio, evento `expire`;
  - nel denaro (ITM di almeno 0,01 $, regola OCC «exercise by exception»), simulato:
    - call lunga: se i contanti bastano, **esercizio**: si comprano 100 × contratti azioni allo strike;
      altrimenti **regolazione al valore intrinseco** (solo simulata, con l'avviso «sul conto vero Alpaca
      l'avrebbe venduta prima o l'avrebbe esercitata»);
    - put lunga: se le azioni ci sono, esercizio (vendita allo strike); altrimenti regolazione al valore
      intrinseco, stesso avviso.
  - fase 3, opzioni vendute nel denaro → **assegnazione**: call coperta = le azioni impegnate escono allo
    strike; put coperta = si comprano le azioni allo strike con i contanti accantonati. Assegnazione anticipata
    simulata in un solo caso classico: call coperta nel denaro il giorno prima dello stacco di un dividendo con
    valore temporale minore del dividendo.
- Ogni evento è una riga di `option_events` (portafoglio, simbolo, tipo `close_before|expire|exercise|assign|
  cash_settle`, contratti, strike, prezzo del sottostante, sorgente `sim|broker`, id dell'attività Alpaca) e
  scritture nel registro con il suo motivo; notifica e riga nel registro attività.
- **Broker** (fase 2): Alpaca gestisce scadenza, esercizio e assegnazione da sé e li comunica come attività
  non di scambio: `OPEXP` (scadenza), `OPEXC` (esercizio), `OPASN` (assegnazione), più `OPTRD`, lo scambio di
  azioni abbinato a esercizio e assegnazione (codici della documentazione; il filtro con questi quattro tipi è
  accettato dall'API, il conto di prova non ne ha ancora). SMTrading le legge (come le
  commissioni `FEE` di oggi), le riporta nel registro come `option_events` con sorgente `broker` e la
  riconciliazione controlla. Se Alpaca chiude da sé una posizione il giorno di scadenza (conto senza potere
  d'acquisto per l'esercizio), l'ordine non nostro viene adottato come già si fa per le chiusure del broker.
- **Eventi societari sul sottostante** (frazionamento, fusione, dividendo straordinario): i contratti vengono
  «aggiustati» (moltiplicatore o consegna diversi, simbolo nuovo). SMTrading non li simula: segna il contratto
  `standard = false` (aggiornamento giornaliero da Alpaca), rifiuta le aperture nuove su di esso, avvisa
  l'admin per le posizioni aperte; il frazionamento simulato non tocca le opzioni.

## 7. Valutazione

- Prezzo di valutazione di un'opzione lunga: **metà fra bid e ask** se lo spread è al massimo il 50 % della
  metà; altrimenti il **bid** (prudente); senza bid, il valore intrinseco (al minimo 0). Mai più dell'ask.
  (Fase 3, opzioni vendute: la metà, o l'**ask** se lo spread è largo.)
- Il controllo «qualità» dei prezzi (`quality.py`) per le opzioni guarda solo libri incrociati, prezzi ≤ 0 e
  libri sotto il valore intrinseco; i salti del 30–50 % sono normali e non rendono «sospetta» la quotazione.
- **Quotazione vecchia** di un'opzione (soglia `stale_quote_s` di classe, default 900 s; fuori seduta
  l'ultima valutazione della chiusura non è «vecchia»): blocca solo gli ordini **su opzioni** di quel
  portafoglio, non quelli sulle azioni (oggi una quotazione vecchia di qualsiasi posizione blocca tutto).
- Esposizione: valore di mercato delle opzioni (premio × 100) nel totale; nel rischio si mostra anche il delta
  in azioni equivalenti (delta × qty). Le opzioni non fanno da garanzia per la leva del portafoglio.

## 8. Regole di rischio

Nuovi campi del profilo (tutti con un default prudente, modificabili dalla pagina Rischio):

| Campo | Default | Cosa fa |
|---|---|---|
| `options_enabled` | false | interruttore del profilo |
| `options_max_premium_trade_eur` | 200 € | premio + commissioni di un ordine d'apertura |
| `options_max_pct` | 5 % | valore di tutte le opzioni del portafoglio sul patrimonio, dopo l'ordine |
| `options_max_contracts_order` | 5 | contratti per ordine |
| `options_min_dte` / `options_max_dte` | 7 / 120 giorni | giorni alla scadenza ammessi per aprire |
| `options_max_spread_pct` | 15 % | spread massimo (sulla metà) per aprire o per chiudere «a mercato» |
| `options_close_days_before` | 1 | giorni di borsa prima della scadenza in cui si chiude (§6) |
| `options_short_covered` | false | fase 3: call coperte e put coperte da contanti |

E sempre, senza campo:
- premio e commissioni pagati con **contanti disponibili** (in USD o convertiti), mai a prestito, anche se il
  portafoglio ha leva;
- nessuna vendita sotto zero se non coperta (fase 3) → `SHORT_NOT_ALLOWED` «vendita allo scoperto di opzioni
  non ammessa»;
- nessuna apertura su contratti `standard = false`, non negoziabili per Alpaca, o il giorno della scadenza;
- `max_order_notional_eur`, `max_position_pct`, perdita giornaliera e blocchi del profilo valgono come oggi
  (sul premio).

## 9. Commissioni

- Alpaca (listino ufficiale «Alpaca Brokerage Fee Schedule», rivisto il 17/11/2026,
  files.alpaca.markets/disclosures/library/BrokFeeSched.pdf, letto l'08/12): **nessuna commissione** sulle
  opzioni su azioni ed ETF per i clienti al dettaglio (0,50 $ a contratto solo sulle opzioni su indici, escluse
  qui; commissioni anche per chi supera 390 ordini di opzioni al giorno in media, «professional»). Costi girati:
  ORF **0,015 $** a contratto (acquisti e vendite), compensazione OCC **0,025 $** a contratto (acquisti e
  vendite), CAT 0,000003 $ per azione equivalente (= 0,0003 $ a contratto, acquisti e vendite), FINRA TAF
  **0 $** sulle opzioni, SEC 0,0000206 × controvalore solo sulle vendite. Totale ≈ **0,04 $ a contratto per
  lato** più la SEC sulle vendite (0,05 $ su una vendita di 1 contratto a 2,35 $).
- Preset: `per_lot` = 0,0403 $ (ORF + OCC + CAT), entrambi i lati; la SEC sulle vendite (pochi centesimi) non
  entra nel preset: arriva vera dal broker sul conto di prova e reale, come oggi per le azioni.
- Modello: nuova colonna `fee_rules.per_lot` (importo per lotto dello strumento: per le opzioni = per
  contratto), `fee = fisso + per_lot × qty / lot_size + nozionale × pct`. Nuova voce del preset Alpaca per la
  classe `us_option`.
- Sul broker le commissioni vere arrivano come oggi (esecuzioni e attività `FEE`).

## 10. Broker

- **Alpaca paper** (fase 2): `supported_asset_classes` comprende `us_option` solo con l'interruttore di sistema
  acceso. Ordine: simbolo OCC, `qty` = contratti (`qty / 100`), `type = limit`, `time_in_force = day`, niente
  `notional`; esecuzioni, posizioni e ordini aperti riconvertiti ×100. Negoziabilità dal contratto Alpaca
  (`tradable`, `status`). Prima di mandare: livello opzioni del conto (`options_approved_level`,
  `options_trading_level` da `GET /v2/account`) ≥ 2 per comprare, ≥ 1 per le vendite coperte. Il conto di prova
  ha livello **3** (approvato e in uso) ed è un conto **a margine** (`multiplier` 2): non riproduce i limiti del
  conto reale cash, quindi i nostri controlli (solo contanti, niente scoperto) valgono anche lì.
- **Alpaca reale** (fase 4): stesso codice, in più `options.live_on`, il cancello del reale di oggi e un tetto
  di premio reale nel profilo. Il conto è cash. Che livello Alpaca conceda a un conto cash la documentazione
  non lo dice e il conto reale non è stato letto nella prova (solo chiavi del conto di prova, per scelta):
  si controlla in fase 4 con `GET /v2/account` in sola lettura e, se serve, chiedendo l'autorizzazione.
- **eToro, Trading 212**: `us_option` non supportata; un portafoglio collegato a loro non può accendere le
  opzioni (il portale lo spiega).

## 11. Strumenti MCP per gli agenti

Nuovi strumenti (modulo `mcp/tools_options.py`), **assenti dal catalogo** con l'interruttore di sistema
spento:
- `get_option_expirations(underlying)` → scadenze con giorni alla scadenza;
- `get_option_chain(underlying, expiry, right?, strikes_around?)` → righe compatte: simbolo, strike, bid, ask,
  metà, spread %, IV, delta, theta, interesse aperto, avviso «prezzo indicativo»;
- `preview_option_order(portfolio_id, symbol, contracts, action, limit_price)` → premio totale, commissioni,
  perdita massima, pareggio, giorni alla scadenza, controlli di rischio;
- `place_option_order(...)` stessi argomenti + `decision_id`; `action` = `buy_to_open|sell_to_close` (fase 3
  anche `sell_to_open|buy_to_close`).
Poi:
- `place_order`/`preview_order` con un simbolo OCC rispondono «per le opzioni usa place_option_order» (o
  «opzioni non attive» a interruttore spento); `close_position` su un'opzione manda una vendita a limite al
  bid; `get_positions` mostra per le opzioni `contracts`, `expiry`, `strike`, `right`, `dte`.
- **Ruoli**: gli strumenti nuovi stanno in `NO_ROLE` finché Matteo non decide quali agenti li hanno.
- **Impronta del catalogo**: con l'interruttore spento i nuovi strumenti non sono elencati, quindi
  l'impronta resta **quella di oggi** (`FROZEN_FINGERPRINT` invariato, controllato da un test); accenderlo
  cambia l'impronta e rinfresca le sessioni degli agenti, come un rilascio con strumenti nuovi.
- Istruzioni degli agenti (`docs/paperclip-agents/`): una sezione «Opzioni» scritta in fase 4, con le
  regole (solo acquisto, premio massimo, chiusura prima della scadenza), mai prima che gli strumenti siano
  dati a un ruolo.

## 12. Portale web

Tutto nascosto con l'interruttore spento, tranne l'interruttore stesso.
- **Impostazioni**: sezione «Opzioni» con l'interruttore di sistema (conferma, spiegazione, stato del conto
  reale sempre spento in fase 1–3), l'interruttore delle vendite coperte (fase 3).
- **Rischio**: i campi `options_*` del profilo. **Impostazioni del portafoglio**: «Opzioni ammesse».
- **Catena delle opzioni** (Mercati → scheda «Opzioni» di un titolo): scadenze in schede, tabella call |
  strike | put con bid, ask, IV, delta, interesse aperto; le righe nel denaro evidenziate; il prezzo del
  sottostante in alto; clic su un prezzo → modulo d'ordine.
- **Modulo d'ordine, modo opzione**: si attiva quando lo strumento è `us_option`: contratti, azione
  (apri/chiudi), limite obbligatorio per aprire, riepilogo «premio 2,35 × 100 × 2 = 470 $», perdita massima,
  pareggio, giorni alla scadenza, avviso se lo spread è largo o il prezzo è indicativo.
- **Posizioni, dettaglio portafoglio, registro**: contratti invece della quantità, «scade tra N giorni»,
  eventi di scadenza ed esercizio con il loro nome.

## 13. TV, report, Telegram

- TV: nessuno schermo nuovo; nelle posizioni le opzioni come «2 contr. AAPL call 150 · 17/01».
- Report giornaliero: una riga «Opzioni» solo se ci sono posizioni (valore, premio a rischio, prossima
  scadenza).
- Telegram: notifiche di chiusura prima della scadenza, scadenza, esercizio/assegnazione (con il vocabolario
  italiano), solo se l'evento succede.

## 14. Test

- Puri: `options/occ.py` (simboli veri, radici con cifre, aggiustati, errori), `options/greeks.py` (valori di
  riferimento Black-Scholes, parità put-call), prezzi di esecuzione e valutazione (`never_synthesizes_side`,
  `mark_bid_when_wide`), commissioni per contratto.
- Integrazione (database di prova): interruttori (ognuno dei quattro spento blocca; elenco vuoto delle classi
  non ammette `us_option`), ciclo completo simulato (apertura, valutazione, chiusura prima della scadenza,
  scadenza OTM, esercizio ITM con e senza contanti), quotazione vecchia di un'opzione che non blocca le azioni.
- MCP: con l'interruttore spento l'impronta è `FROZEN_FINGERPRINT` e gli strumenti nuovi non esistono; acceso,
  compaiono solo per gli agenti senza ruolo (fino alla decisione).
- Broker (fase 2): adattatore finto (`brokers/live/fake.py`) per conversione contratti/qty, attività di
  scadenza e assegnazione, riconciliazione; poi una prova guidata sul conto di prova con 1 contratto.
- Portale: vitest del modulo in modo opzione e della catena.

## 15. Messa in opera

1. **Fase 0** — prova in sola lettura con le chiavi del conto di prova (compito 0): fatta l'08/12, esito nella
   sezione «Esito della prova (08/12)».
2. **Fase 1** — dati, strumento, ordini simulati, scadenza simulata, rischio, commissioni, portale, MCP
   nascosto. In linea **spento**. Matteo può accenderlo per un solo portafoglio simulato di prova con un
   profilo piccolo.
3. **Fase 2** — conto di prova Alpaca: copia degli ordini, scadenze ed esercizi del broker, riconciliazione,
   prova guidata.
4. **Fase 3** — call coperte e put coperte da contanti (simulato e conto di prova), interruttore a parte.
5. **Fase 4** — solo su decisione di Matteo: conto reale, ruoli degli agenti, istruzioni.

Ogni fase si mette in linea ad agenti fermi, come gli altri rilasci.

## 16. Punti delicati

- **«Azioni equivalenti»**: un errore di conversione ai bordi (Alpaca, MCP, portale) moltiplica o divide per
  100 un ordine vero. Test su ogni bordo e un controllo nell'adattatore: `qty % 100 == 0` e contratti ≤ tetto,
  altrimenti l'ordine non parte.
- **Lati sintetizzati e libro fantasma**: le regole generali di `pricing.py` creerebbero prezzi falsi (§5).
- **Quotazione vecchia che blocca tutto**: senza la regola del §7 un'opzione illiquida fermerebbe gli ordini
  sulle azioni dello stesso portafoglio.
- **Feed indicativo**: esecuzioni simulate su prezzi non veri; i risultati simulati sulle opzioni sono
  ottimisti o pessimisti senza saperlo finché non c'è il feed OPRA.
- **Elenco vuoto = tutte le classi**: senza la regola del §1 le opzioni sarebbero ammesse da subito in ogni
  profilo con l'elenco vuoto.
- **Scadenza**: un lavoro che non gira (worker fermo) il giorno prima della scadenza lascia la posizione
  all'esercizio simulato o, sul broker, ad Alpaca. Il lavoro recupera al riavvio e una notifica avvisa.

## Esito della prova (08/12)

Prova in sola lettura (compito 0, `backend/src/smtrading/devtools/options_probe.py`) l'08/12 alle 14:50 circa
(ora italiana, prima dell'apertura di New York), con le chiavi del collegamento Alpaca **di prova**, solo
richieste GET, nessun ordine; più la documentazione Alpaca e il listino dei costi.

- **Conto di prova**: attivo, livello opzioni approvato e in uso **3**, potere d'acquisto opzioni ~30.000 $,
  conto a margine (`multiplier` 2).
- **Contratti** (`/v2/options/contracts`, 100–430 ms): AAPL e SPY con 1.000 righe e altre pagine fra 7 e 45
  giorni; scadenze anche giornaliere (SPY) e non solo il venerdì; tutti `american`, `multiplier` e `size` 100,
  consegna 100 azioni regolate T+1; `open_interest` e `close_price` a volte vuoti (contratti nuovi), altrove
  presenti (data del giorno di borsa prima). Nessun contratto aggiustato trovato fra AAPL, TSLA, NVDA, GOOGL,
  AMZN, WMT, AVGO (prima pagina): il caso si prova nei test con dati finti.
- **Istantanee** (`/v1beta1/options/snapshots/AAPL`, feed `indicative`, ~640 ms per 1.000): quotazioni con
  dimensioni e borsa, ultimo scambio, barre; greche e IV su 475 contratti su 1.000. Feed `opra`: **403**
  «OPRA agreement is not signed».
- **Quotazioni** (`/quotes/latest`, 100 simboli): una sola richiesta, 100 risposte, ~110 ms. **Ultimi scambi**:
  68 su 100 (gli altri non hanno scambi): l'ultimo prezzo spesso manca o è di ieri, non va usato da solo.
- **Attività** (`OPEXP,OPASN,OPEXC,OPTRD`): filtro accettato (200), nessuna attività sul conto di prova.
- **Regole degli ordini** (documentazione): «market» e «limit», `day`, quantità intera, niente orari estesi;
  giorno di scadenza come al §6.
- **Costi**: listino del 17/11/2026, vedi §9.
- **Conseguenze**: §2 (pagine, greche mancanti frequenti), §3 (scatti di prezzo da `ppind`, colonna `penny`),
  §4 (tipi e durata confermati), §6 (regole del giorno di scadenza, codici delle attività), §9 (cifre), §10
  (conto di prova a margine e livello 3; livello del conto reale ancora da leggere in fase 4).

## Scelte del costruttore (decise qui, si possono cambiare)

1. Quantità in azioni equivalenti (`lot_size` 100, prezzo per azione), contratti solo ai bordi.
2. Quattro interruttori (sistema, profilo, portafoglio, reale), tutti spenti; `us_option` esclusa dall'elenco
   vuoto delle classi.
3. Connettore dati separato `alpaca_options` (spento, 30 richieste/minuto), feed `indicative` di default.
4. Strumenti creati su richiesta, mai tutto il listino; `option_contracts` per i dati del contratto.
5. Solo limite per aprire, solo `day`, nessun ordine condizionato; «a mercato» di chiusura = limite al bid.
6. Nessun lato sintetizzato, nessun libro fantasma, valutazione alla metà o al bid.
7. Chiusura automatica il giorno di borsa prima della scadenza dalle 15:00 di New York; esercizio simulato solo
   per ciò che resta.
8. Contratti aggiustati: niente aperture, solo avviso.
9. Commissioni per contratto con la colonna `per_lot`.
10. Strumenti MCP dedicati, assenti a interruttore spento, in `NO_ROLE`; impronta invariata a interruttore
    spento.
11. Limiti di default del profilo nella tabella del §8.

## Decisioni (08/12)

Risposte di Matteo dell'08/12 alle domande 1–4 qui sotto; prevalgono sul resto del testo.

1. **Prezzi: feed gratuito di Alpaca** per ora. L'abbonamento si decide più avanti, comunque **prima** di
   qualsiasi conto reale (fase 4).
2. **Portafoglio di prova della fase 1: nuovo**, «Opzioni prova», simulato, **10.000 €**, **fuori dai totali**
   (`in_totals = false`). Si crea solo quando la fase 1 viene messa in linea (non prima, non dal codice della
   fase 1), con un profilo di rischio proprio che ammette le opzioni con i limiti di default.
3. **Limiti di default confermati**: 200 € di premio per ordine, 5 % del patrimonio, 5 contratti per ordine,
   7–120 giorni alla scadenza, spread massimo 15 %.
4. **Chiusura automatica il giorno di borsa prima della scadenza, dalle 15:00 di New York**
   (`options_close_days_before = 1`).

**Ancora aperte**: le domande 5–8 (fase 3, ruoli degli agenti, conto reale, orari estesi).

## Decisioni aperte per Matteo

Le domande 1–4 hanno avuto risposta l'08/12 (sezione sopra); restano aperte la 5, la 6, la 7 e la 8.

1. **Feed dei prezzi**: restare sul feed gratuito `indicative` (prezzi non veri, simulazione approssimata) o
   prendere l'abbonamento OPRA di Alpaca (Algo Trader Plus, che porterebbe anche i prezzi delle azioni in tempo
   reale)? Si può decidere più avanti: il codice funziona con entrambi.
2. **Chi accende e dove**: per la prova della fase 1, un portafoglio simulato nuovo («Opzioni prova», quanto
   capitale?) o uno esistente?
3. **Limiti di default** del §8 (200 € di premio per ordine, 5 % del patrimonio, 5 contratti, 7–120 giorni,
   spread 15 %): vanno bene?
4. **Quando chiudere** prima della scadenza: il giorno prima (proposta) o la mattina della scadenza?
5. **Fase 3** (call coperte e put coperte da contanti): la vuoi costruire subito dopo la fase 2, o solo dopo
   aver visto la fase 1–2 accese per un po'?
6. **Agenti**: quali ruoli avranno gli strumenti delle opzioni quando le accenderai (proposta: Portfolio
   Manager e Risk Manager in lettura e anteprima, Execution Supervisor per gli ordini), e se le opzioni
   entrano nelle strategie o restano solo decisioni manuali/discrezionali.
7. **Conto reale** (fase 4): chiedere ad Alpaca l'autorizzazione alle opzioni sul conto reale (livello 1–2) e
   con che tetto di premio reale.
8. **Orari estesi** delle opzioni (Alpaca sul reale dal 04/12/2026): esclusi per ora; li vuoi in futuro?
