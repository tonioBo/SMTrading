# Controllo ordini, broker, rischio, riconciliazione e avvisi (04/12/2026)

Controllo fatto la mattina del 04/12 (09:50–11:30) sui **dati veri** della produzione, solo in lettura:
query in sola lettura sul database (transazioni `READ ONLY`), letture dei broker solo attraverso la
riconciliazione di SMTrading (che lascia passare solo letture), anteprime degli ordini (nessun ordine
salvato, nessun invio). Nessuna scrittura su database, broker o Paperclip. Le correzioni sono solo nel
ramo `feat/controllo-ordini`, con i test; **non sono in linea**.

Legenda: **OK** funziona, **KO** difetto trovato, **NOTA** da sapere ma non è un guasto.

## In breve

| # | Cosa | Esito |
|---|------|-------|
| 1 | Posizioni, liquidità e ordini aperti SMTrading = broker (AGG, PRU, GIO, REA) | OK |
| 2 | Stop di protezione delle posizioni aperte | OK |
| 3 | Ordini degli ultimi 14 giorni: tutti chiusi, esecuzioni con commissioni, doppioni, tetti tolti, freni | OK (una NOTA) |
| 4 | REA reale: collegamento, conto, ordine valido accettato, ordine sbagliato rifiutato | **KO corretto** (ordine a importo con «gtc») |
| 5 | Messaggi Telegram (avvisi, esecuzioni, conto reale) | OK |
| 6 | Commissioni regolamentari del conto reale | **KO corretto** (mai registrate) |
| 7 | Mini-prova reale delle 15:37 | **Via libera, con una condizione** (vedi in fondo) |

## 1. SMTrading contro il broker

Controllato: l'ultima riconciliazione programmata (08:45 UTC, quella che legge conto, posizioni e
ordini aperti dal broker con il client che lascia passare solo letture) per ogni portafoglio collegato,
e lo storico di 7 giorni.

| Portafoglio | Broker | Posizioni | Liquidità nostra / al broker | Ordini aperti | Esito |
|---|---|---|---|---|---|
| AGG | Alpaca prova | nessuna da entrambe le parti | 10.804,78 / 99.943,97 USD | nessuno | OK (conto più grande del portafoglio: previsto) |
| PRU | eToro prova | EUNL.DE 15 = 15 | 8.786,06 / 97.935,38 USD | stop e obiettivo tenuti da SMTrading | OK |
| GIO | Alpaca prova 30k | nessuna | 2.999,73 / 29.978,40 USD | nessuno | OK (3k su conto 30k: previsto) |
| REA | Alpaca **reale** (conto cash) | nessuna | 100 / 105 USD | nessuno | OK (5 $ in più al broker, mai assegnati) |
| MOD | nessun broker (simulato) | AAPL 6,2 | — | stop e obiettivo simulati | OK |

- Storico 7 giorni: AGG 253 controlli, PRU 253, GIO 163, REA 4 — **tutti «ok»**, nessun «non
  verificabile», nessuna differenza confermata. Il controllo del monitor del conto reale
  (`reconciliations`) di REA: 12 righe, tutte senza differenze (ultima 08:41).
- Fotografie del valore (ogni 5 minuti): nessun buco oltre 11 minuti negli ultimi 10 giorni salvo due da
  15 minuti su PRU l'01/12 (messe in linea). Righe di apertura giornata presenti tutti i giorni per tutti.
  Le linee piatte trovate sono giuste: MOD fermo a 10.000 senza posizioni fino all'01/12; PRU il
  weekend; REA 92,36 € (100 $ di sola liquidità).
- **NOTA**: AGG non fa operazioni dal 23/11 (11 giorni senza ordini). Non è un guasto dei percorsi
  di denaro (riconciliazione ok, ordini dei giorni prima eseguiti), ma è da guardare lato agenti.

## 2. Stop di protezione

| Posizione | Stop | Obiettivo | Dove vive | Esito |
|---|---|---|---|---|
| PRU EUNL.DE 15 @ 125,67 | 120,27 (−4,3%) | 136,72 | SMTrading (eToro prende solo ordini a mercato: stop «sintetico» inviato a mercato allo scatto) | OK — prezzi EUNL.DE freschi stamattina (ultimo 08:55 UTC) |
| MOD AAPL 6,2 @ 346,29 | 329,20 (−4,9%) | 363,80 | simulato (MOD non ha broker) | OK |

- Sul conto Alpaca, stop e obiettivo di un bracket sono tenuti da SMTrading di proposito (Alpaca
  blocca le azioni per il primo ordine di vendita e non accetta OCO frazionari: difetto del 23/11 già
  corretto). Quindi «nessuno stop al broker» su Alpaca è il comportamento giusto.
- La sorveglianza delle protezioni (`protection_alarm`) gira (ultimo giro 08:53) e non ha nulla aperto.
- Gemelli: 11 posizioni sul gemello eToro senza stop — **solo gemelli, non toccato** (verranno tolti).

## 3. Ciclo di vita degli ordini (14 giorni)

- **Nessun ordine bloccato**: gli unici 5 aperti sono i 4 stop/obiettivi di PRU e MOD (giusti) e
  un acquisto AAPL del gemello Alpaca in coda per l'apertura USA di oggi (solo gemelli).
- **Nessun ordine «eseguito» senza esecuzione registrata.** Le 36 piccole differenze tra quantità
  eseguita e somma delle esecuzioni sono tutte su portafogli di prova archiviati (cripto: la commissione
  Alpaca presa nella moneta, previsto).
- Commissioni: Alpaca 0 (giusto per azioni), eToro 0 (listino 0% + cambio), prove cripto con
  commissione. OK.
- **Doppioni**: GIO il 03/12 alle 19:46 ha comprato due volte TSLA 0,9 (stessa proposta, 19 s di
  distanza); posizione poi chiusa (vendite 19:48 e 20:01). La guardia `DUPLICATE_PROPOSAL` (commit
  5168e95 del 03/12 sera) **è in linea** (verificato nel contenitore). OK.
- **Tetti tolti davvero**: nel codice non c'è più nessun controllo su operazioni di giornata, ordini
  reali all'ora, posizioni massime delle regole automatiche (restano solo nel simulatore storico, dove
  sono opzioni). Gli ultimi rifiuti «DAY_TRADE_LIMIT» sono del 27/11 su portafogli di prova archiviati.
  Nessun altro rifiuto anomalo: gli unici rifiuti dal 28/11 sono del gemello eToro (QDVG.DE senza
  prezzi, ogni giorno — solo gemelli).
- **Freni di rischio**: la perdita massima giornaliera si controlla dopo ogni esecuzione **e** a ogni
  giro della sorveglianza margini per ogni portafoglio con posizioni (`margin_sweep`), quindi scatta
  anche senza esecuzioni. Test eseguiti: `test_daily_loss`, `test_trading_halt`, `test_risk_checks`,
  `test_live_*`, `test_duplicate_proposal`, `test_synthetic_orders`, `test_protection_alarm`,
  `test_reconciliation`, `test_telegram_worker`, `test_order_service`, `test_brokers_*` (vedi in
  fondo). Nessun blocco attivo, nessun portafoglio in «solo riduzione».
- **NOTA** (non corretto, scelta di progetto): quando il broker rifiuta un ordine (es. AGG 23/11
  «insufficient qty available»), il codice salvato è `PROVIDER_UNAVAILABLE` con il messaggio del broker.
  Un agente che legge solo il codice può pensare a un broker irraggiungibile; il messaggio dice il vero
  motivo.

## 4. REA, il conto reale

- Collegamento «Alpaca Matteo real»: **armato** dal 03/12 22:23, nessun errore, conto letto ogni pochi
  minuti (ultima fotografia 08:56 UTC: conto cash, 105 $ disponibili, 0 posizioni, 0 ordini).
  Interruttore d'emergenza spento, nessun blocco. Nessun ordine reale ancora inviato: la mini-prova
  delle 15:37 sarà **il primo ordine reale** su questo conto.
- Ambiente: il finto broker di prova è **spento** in produzione (`live_fake_broker False`).
- Anteprima (il controllo pre-ordine, niente salvato) eseguita sulla produzione con REA:

| Ordine provato | Anteprima | Il broker lo accetterebbe |
|---|---|---|
| compra SPY 15 $ a importo, «day» | ok | sì |
| compra VOO 20 $ a importo, «day» | ok | sì |
| compra SPY 0,03 quote, «day» | ok | sì |
| **compra SPY 15 $ a importo, «gtc» (scelta predefinita del portale)** | **ok** | **no → l'ordine veniva rifiutato «Ordine non supportato dal broker collegato»** |
| compra SPY 500 $ | rifiutato: oltre 90 € per ordine | — |
| compra SPY 95 $ | rifiutato: oltre il 60% del valore | — |
| vendi SPY 0,02 senza posizione | rifiutato: niente vendite allo scoperto | — |

**KO 4a (corretto)**: sull'adattatore Alpaca reale un ordine a importo era accettato solo con durata
«day», mentre il portale e il motore usano «gtc» come predefinito; sul conto di prova lo stesso ordine
passa (viene mandato come «day»). L'anteprima non lo diceva. Correzione: l'adattatore reale accetta
l'ordine a importo a mercato con qualunque durata e lo manda come «day» (come quello di prova).
**KO 4b (corretto)**: l'anteprima ora fa anche il controllo «il broker collegato prende questo tipo di
ordine?» (solo configurazione, nessuna chiamata di rete), così un rifiuto si vede prima di premere.

- Conto cash e liquidità non ancora disponibile (T+1): la liquidità usabile al broker è
  `min(cash, buying_power)` di Alpaca, ricontrollata con una lettura fresca prima di ogni acquisto; per
  il portafoglio vale il minore tra la sua liquidità e quella del broker. Comprare con denaro già
  disponibile e rivendere lo stesso giorno non crea violazioni. **NOTA**: dopo la vendita di oggi il
  ricavato sarà disponibile lunedì 07/12; controllare dopo la vendita che Alpaca riporti
  `buying_power` sotto `cash` (la documentazione pubblica di Alpaca non lo dice in chiaro).

## 5. Telegram

- 7 giorni: **433 messaggi, tutti inviati**, 0 falliti, 0 fermi in coda, 0 ritentati; attesa media 1 s,
  massima 6 s. Nessuna attività in attesa di invio.
- Esecuzioni: ogni esecuzione dei portafogli visibili ha il suo «Ordine eseguito» (anche i due TSLA
  doppi del 03/12). Armamento del conto reale: messaggio critico inviato 03/12 22:23.
- Rifiuti: gli unici del periodo (gemello eToro) non vanno su Telegram per scelta (portafoglio nascosto).
- Blocchi, perdita giornaliera, differenze di riconciliazione: nessuno è accaduto nel periodo; i
  percorsi sono coperti dai test (`test_daily_loss`, `test_trading_halt`, `test_reconciliation`).

## 6. Commissioni regolamentari del conto reale

**KO (corretto)**: la lettura delle commissioni Alpaca addebitate a parte (REG/TAF sulle vendite, CAT,
pubblicate la notte dopo) saltava **tutti i collegamenti reali**. Dopo la vendita di oggi Alpaca
toglierà qualche centesimo dal conto reale e SMTrading non lo avrebbe mai registrato: la liquidità di
REA sarebbe scesa di centesimi a ogni vendita senza che nessuno lo vedesse (la riconciliazione tollera
fino a 0,1 % della liquidità, quindi niente avviso). Correzione: anche i collegamenti reali vengono
letti, attraverso il cancello del conto reale e con il client in sola lettura della riconciliazione
(nulla che non sia una lettura può uscire). Test nuovo: la commissione di un conto reale viene letta
solo con GET, registrata una volta sola e tolta dalla liquidità del portafoglio.

## 7. Mini-prova reale delle 15:37 — via libera con una condizione

Percorso controllato (codice e anteprima sulla produzione): ordine del proprietario → controlli di
rischio (90 € per ordine, 60% del valore, niente scoperto) → controlli del conto reale (armato,
interruttore d'emergenza, liquidità con lettura fresca del conto) → cancello del conto reale → Alpaca
`/v2/orders` con `notional` e `time_in_force: day`. SPY e VOO frazionabili, mercato aperto alle 15:37
(9:37 a New York, venerdì normale).

- **Condizione**: con il codice oggi in linea, l'acquisto a importo deve avere durata **«day»**. Con
  «gtc» (la scelta predefinita del modulo del portale) viene rifiutato all'invio, senza danni (nulla
  parte verso Alpaca), ma la prova fallisce. In alternativa: acquisto per **quantità** (es. 0,02 SPY),
  che passa anche con «gtc». La correzione di questo ramo toglie la condizione quando sarà in linea.
- La vendita: per quantità (la quantità eseguita), a mercato. Passa: il motore la limita alla posizione.
- Dal portale serve il codice a due fattori (TOTP) per ogni ordine reale.
- Dopo la prova: le commissioni regolamentari della vendita (pochi centesimi) arrivano stanotte e,
  finché la correzione del punto 6 non è in linea, **non** verranno registrate su REA.

## Correzioni nel ramo `feat/controllo-ordini` (da mettere in linea ad agenti fermi)

1. `brokers/live/alpaca_live.py`: ordine a importo a mercato accettato con qualunque durata, inviato
   come «day».
2. `engine/service.py` (`preview_order`): l'anteprima dice se il broker collegato non prende quel tipo
   di ordine.
3. `brokers/fee_activities.py`: commissioni regolamentari lette anche sui conti reali, in sola lettura.

Test: nuovi `test_preview_tells_the_broker_refusal_of_an_unsupported_shape`,
`test_a_real_money_link_fee_is_read_through_the_gate_and_booked`, aggiornato
`test_alpaca_live_notional_market_day_only`. Esito sul codice corretto: **696 test passati, 0 falliti**
(conto reale, cancello, rischio, perdita giornaliera, blocchi, doppioni, ordini sintetici,
protezioni, riconciliazione, Telegram, ordini, Alpaca, sincronizzazione broker: 258 + 347; ordini
dal portale, commissioni, adattatori reali, flusso completo, uscite Alpaca, roadmap: 78 + 13).

## Azioni in produzione

- Mettere in linea il ramo ad agenti fermi (ricreando anche `backup`).
- Per la prova delle 15:37 con il codice di oggi: ordine a importo con durata «day» (o per quantità).
- Dopo la vendita: guardare che `buying_power` di Alpaca non includa il ricavato non ancora disponibile.
- Lato agenti (non di questo controllo): AGG fermo dal 23/11.
