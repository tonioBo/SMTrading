# SMTrading MCP per Paperclip

SMTrading espone un server MCP (nome `SMTrading`) via HTTP streamable su `/mcp`.
Ogni agente ha un token personale; i permessi sono per portafoglio (`read` o `trade`).

## 1. Recuperare il token

Il token in chiaro viene mostrato **una sola volta**, quando il servizio `migrate` esegue il
seed e crea l'agente `paperclip-demo` (permesso `trade` sul portafoglio "Demo"):

```bash
docker compose logs migrate | grep "token agente"
```

Il token compare nei log **solo al primo avvio**, quando l'agente viene creato: i seed
successivi non lo ristampano (e i log del container possono essere stati ruotati o
cancellati). Formato: `smt_<prefix>_<secret>`.

Se il token e' andato perso, dalla web app: **Agenti → Rigenera token** sull'agente; il
nuovo token e' mostrato una sola volta e il vecchio smette di funzionare. In alternativa, da
CLI:

```bash
docker compose exec api python -m smtrading.cli agent rotate paperclip-demo
```

Altri comandi agenti della CLI (output JSON; i token non sono mai salvati in chiaro):

```bash
docker compose exec api python -m smtrading.cli agent list
docker compose exec api python -m smtrading.cli agent create NOME --portfolio Demo --permission trade
docker compose exec api python -m smtrading.cli agent deactivate NOME
```

Dopo `rotate` o `deactivate` il vecchio token viene rifiutato subito dal processo che ha
eseguito il comando; gli altri processi lo rifiutano al piu' entro 60 secondi (cache dei
token). Un token sbagliato ripresentato viene rifiutato senza ricalcolare l'hash per 60
secondi.

## 2. Collegare Paperclip alla rete

```bash
scripts/connect-paperclip.sh            # container "paperclip" (default)
scripts/connect-paperclip.sh altro-nome
```

Lo script esegue `docker network connect smtrading-net <container>` ed e' idempotente:
se il container e' gia' sulla rete non fa nulla.

## 3. Configurare il server MCP in Paperclip

In Paperclip: **Connectors → Connect your own MCP server**.

- URL: `http://api:8000/mcp` (oppure `http://smtrading-api-1:8000/mcp`)
- **Advanced → authentication header**: `Authorization: Bearer <token>`
- **Permissions**: *Just agents I pick*, scegliendo gli agenti che devono usarlo
- Azioni di scrittura (ordini, watchlist, alert, backtest, ...): **Allowed** solo per
  l'agente che deve fare trading; per gli altri lasciale non consentite
- Dopo ogni aggiornamento di SMTrading che aggiunge o cambia metodi: **Refresh actions**

Configurazione equivalente per client MCP generici:

```json
{
  "mcpServers": {
    "smtrading": {
      "type": "http",
      "url": "http://api:8000/mcp",
      "headers": { "Authorization": "Bearer smt_xxxxxxxx_..." }
    }
  }
}
```

Verifica rapida dal host:

```bash
docker compose exec api python -m smtrading.mcp.smoke --url http://localhost:8000/mcp --token <token>
```

Senza token (o con un token non valido) il server risponde HTTP 401 con
`{"code":"FORBIDDEN","message":"invalid token"}`.

La porta 8000 e' pubblicata solo su `127.0.0.1` dell'host (accesso locale); Paperclip
raggiunge l'API attraverso la rete docker `smtrading-net`.

Se per la verifica si e' creato un agente dedicato (es. `smoke-agent`), disattivarlo quando
non serve piu':

```bash
docker compose exec api python -m smtrading.cli agent deactivate smoke-agent
```

### Nuovi strumenti: sessioni degli agenti ripartite da sole

Un agente Paperclip tiene la sua sessione (e l'elenco degli strumenti ricevuto) tra un
giro e l'altro. Quando una nuova versione di SMTrading cambia gli strumenti MCP (nomi,
descrizioni o parametri), il worker se ne accorge (impronta sha256 del catalogo) e, se la
lettura Paperclip e' configurata e attiva, azzera la sessione di ogni agente dell'azienda
che non sta lavorando (`POST /api/agents/{id}/runtime-state/reset-session`, l'unica
scrittura verso Paperclip). Gli agenti in esecuzione vengono ripresi ai controlli
successivi (ogni 5 minuti); a lavoro finito arriva un solo messaggio Telegram «Strumenti
degli agenti aggiornati: sessioni ripartite per N agenti». Alla prima installazione
l'impronta viene solo memorizzata. Errori e agenti in attesa compaiono nello stato
Paperclip del portale; un azzeramento che fallisce viene ritentato al massimo 3 volte.

### Nuovi strumenti: profili strumenti degli agenti in Paperclip

Paperclip tiene, per ogni agente, un catalogo degli strumenti del suo collegamento
SMTrading e un profilo d'accesso (di base: vietato) con le voci del catalogo che l'agente
puo' usare. Il catalogo si rilegge solo su richiesta: fino al 03/12 era fermo al 20/11 e
gli strumenti aggiunti dopo erano invisibili agli agenti (0 chiamate). Per questo, quando
l'impronta del catalogo cambia, **prima** di azzerare le sessioni il worker, per ogni
agente con un ruolo (gli agenti senza ruolo non vengono toccati):

1. trova i suoi profili legati a un collegamento verso SMTrading
   (`GET /api/companies/{C}/tools/profiles/effective/agents/{agentId}`, `metadata.connectionId`):
   quelli il cui collegamento ha l'indirizzo MCP di SMTrading visto da Paperclip
   (`SMT_PAPERCLIP_MCP_URL`, di base `http://api:8000/mcp`, da `GET …/tools/connections`),
   tolti i collegamenti che una regola «block» attiva chiude a quell'agente
   (`GET …/tools/policies`, l'isolamento degli agenti). Il 04/12 il News Analyst aveva due
   profili verso SMTrading, uno su un collegamento chiuso per lui: l'allineamento lavorava
   su quello e non segnalava nulla, mentre al profilo in uso mancavano cinque strumenti.
   Se collegamenti o regole non si leggono, resta la scelta di prima (un solo profilo).
   Poi rilegge il catalogo di ogni collegamento
   (`POST /api/tool-connections/{connectionId}/catalog/refresh`, una volta per collegamento e giro);
2. legge gli strumenti nuovi in attesa (`GET /api/tool-profiles/{profileId}/new-tools`) e
   li decide in una volta (`POST /api/tool-profiles/{profileId}/new-tools/review`):
   `allow` per quelli del ruolo (`ROLE_TOOLS`), `keep_blocked` per gli altri;
3. rilegge i profili e controlla che ogni strumento del ruolo sia una voce `include`.

Senza cambi in corso, **ogni ora** il worker rifà il controllo del punto 3 su tutti gli
agenti, solo in lettura: a un agente a cui manca uno strumento del ruolo fa i punti 1-2,
poi (se non sta lavorando) gli azzera la sessione e manda un avviso Telegram «Strumenti
degli agenti riallineati in Paperclip». Quello che non riesce ad abilitare resta in
«Salute del sistema» con un solo avviso finche' l'elenco non cambia.

Gli strumenti del ruolo ancora non abilitati (per esempio uno gia' bloccato prima, che
non e' piu' «nuovo») finiscono nel log, nello stato Paperclip del portale, in «Salute del
sistema» (attenzione) e in un solo avviso Telegram a fine giro, con «Da fare: abilitarli
nel profilo strumenti dell'agente in Paperclip». E' idempotente (si decidono solo gli
strumenti in attesa, ogni agente una volta per cambio di catalogo); l'errore di un agente
non ferma gli altri ne' gli azzeramenti e viene ritentato al massimo 3 volte finche' il
cambio e' in corso. A mano lo stesso lavoro lo fa lo script di allineamento usato il 03/12.

Ogni 5 minuti il worker legge anche i collegamenti strumenti dell'azienda
(`GET /api/companies/{C}/tools/connections`): uno con `healthStatus` «error» riceve una
sola rilettura del catalogo (il 03/12 e' bastata) e un solo avviso Telegram per episodio
(«errore risolto» se la rilettura lo ha sistemato); finche' resta in errore «Salute del
sistema» segna problema nella lettura di Paperclip con il testo di `lastError` (solo nel
portale, mai su Telegram). Le scritture permesse oltre all'azzeramento delle sessioni sono
solo queste due (rilettura del catalogo, decisione sugli strumenti nuovi); il client le
rifiuta in ogni altro caso.

### Strumenti per ruolo

Ogni agente Paperclip vede (`tools/list`) e usa solo gli strumenti del suo ruolo (decisione
del 02/12). L'elenco per ruolo ha una sola fonte, `backend/src/smtrading/mcp/roles.py`
(`ROLE_TOOLS`), costruita dagli elenchi «Tool:» delle istruzioni (meno i «Vietato»), dagli
strumenti che le regole comuni chiedono a tutti (`get_instructions_appendix`,
`list_portfolios`, `get_portfolio`, `get_risk_limits`, `get_goals`, `get_trading_halt`,
`get_market_status`, `get_activity_feed`, `get_triggered_alerts`, `get_decisions`,
`log_decision`) e da quelli usati davvero nei 14 giorni al 02/12 quando il ruolo non li
vieta (CEO: `get_bars`, `get_instrument`; Quant: `preview_order`). L'agente e' riconosciuto
dal nome (`CEO SMTrading`, `Portfolio Manager`, `Risk Manager`, `Execution Supervisor`,
`Market Analyst`, `News Analyst`, `Quant Researcher`, `Performance Auditor`, `Notifier`,
`Sperimentatore`; anche solo `CEO`; maiuscole indifferenti): un agente con un altro nome
(l'agente demo, uno di prova) vede tutti gli strumenti, come prima. Chiamare uno strumento fuori dal ruolo da'
`FORBIDDEN` «<strumento> is not available to your role (<ruolo>)» con
`details: {tool, role}`, registrato nell'audit. Portale e amministratori non passano dal
server MCP: nulla cambia per loro. La pagina *Agenti* del portale mostra, in sola lettura,
gli strumenti di ogni ruolo e gli agenti senza ruolo. L'impronta del catalogo comprende
anche la mappa dei ruoli (un'impronta sola per tutti: un cambio della mappa fa ripartire le
sessioni come un nuovo strumento). Un nuovo strumento va aggiunto a un ruolo in `roles.py`
(lo controlla `tests/unit/test_mcp_roles.py`) e ha un esempio in `mcp/examples.py`.

### Argomenti tolleranti ed errori con l'esempio

SMTrading accetta le forme equivalenti che gli agenti scrivono piu' spesso (decisione del
02/12), senza allentare i controlli di rischio ne' la validazione degli ordini (un valore
ambiguo resta rifiutato):

- un simbolo solo, `symbol`, dove lo strumento vuole `symbols` (diventa `[symbol]`), `symbols` con un solo
  simbolo dove vuole `symbol`; una stringa dove serve un elenco (`"AAPL, MSFT"`);
- il nome `portfolio` o `portfolio_code` al posto di `portfolio_id`; in `portfolio_id` anche il
  **codice** del portafoglio (`AGG`, maiuscole indifferenti) o il nome esatto, se
  corrisponde a uno solo dei portafogli dell'agente; altrimenti `INVALID_ORDER` con
  l'elenco dei suoi portafogli (`codice = id`, anche in `details.your_portfolios`);
- numeri scritti come stringhe, anche con le virgolette dentro (`"\"10000\""`); valori a
  scelta senza badare alle maiuscole (`"BUY"`, `"1D"`, `"Market"`);
- `get_indicators`: anche la forma piatta `{"name": "rsi", "period": 14}` e i nomi
  `"rsi"` / `"sma_200"`; le barre di riscaldamento che un periodo richiede sono aggiunte da
  sole (un periodo piu' lungo di `lookback` va bene: `notes` lo dice, e dice quando lo
  storico e' troppo corto per un valore);
- `list_orders` senza `portfolio_id` (gli ordini di tutti i portafogli dell'agente) e lo
  stato `"open"` (tutti gli ordini non ancora conclusi);
- le impostazioni `close_at_session_end` e `slippage_bps` scritte dentro `params` negli strumenti di
  ricerca: spostati al livello principale.

Ogni errore `INVALID_*` dice il campo (`details.field`), il motivo e un esempio di chiamata
corretta, nel messaggio («Example of a correct call: get_quote {"symbols": ["AAPL",
"MSFT"]}») e in `details.example` (`{tool, arguments}`); un argomento mancante dice
«<campo> is required».

## 4. Metodi

Portafogli collegati a un broker paper/demo (pagina *Broker*): per l'agente gli ordini
funzionano allo stesso modo, ma l'esecuzione e' asincrona. `place_order` risponde con
l'ordine in stato aperto; il fill (o il rifiuto del broker) arriva dopo, quindi va
controllato con `get_order`/`list_orders`. Un annullamento resta in attesa finche' il broker
non lo conferma. Su questi portafogli nulla si esegue localmente: gli ordini non
instradabili al broker sono rifiutati (subito o, se il broker non riconosce lo strumento,
poco dopo con una notifica `order.rejected`), il trailing stop diventa al trigger un market
reduce-only inviato al broker. Un portafoglio archiviato e' invisibile all'agente
(`NOT_FOUND`).

Passa i numeri come stringhe per mantenere la precisione esatta (es. `"qty": "0.1"`).
Gli agenti non possono creare portafogli, depositare, prelevare o modificare i limiti.

- `list_portfolios`: i portafogli utilizzabili dall'agente, con il permesso (`read`/`trade`)
  e `in_totals` (falso: il portafoglio è fuori dagli obiettivi complessivi del team), il
  `code` (codice breve che gli agenti usano nei titoli dei task e nei messaggi; lo imposta
  l'amministratore nel portale, «Codice (per gli agenti)», 2–6 lettere maiuscole o cifre,
  unico tra i portafogli non archiviati; `null` se non impostato) e `risk_profile`
  (`{name, description}`, il profilo di rischio effettivo: la descrizione è il «carattere»
  del portafoglio; i limiti sono in `get_risk_limits`). Le istruzioni degli agenti non
  elencano i portafogli: li leggono qui a ogni ciclo, così un portafoglio aggiunto o tolto
  dall'amministratore viene visto senza modificare le istruzioni.
  I portafogli archiviati dall'amministratore non compaiono e, cercati per id, danno
  `NOT_FOUND` (l'assegnazione resta e torna valida quando vengono ripristinati).
  Il campo `mode` (anche in `get_portfolio`) indica la modalita': `simulazione` (nessun broker
  collegato, denaro virtuale), `paper` (collegato a un conto demo) o `reale`.
  **Per default (impostazione `mcp_hide_mode`, attiva) il campo `mode` e' omesso per i portafogli
  non reali**: gli agenti non sanno che un portafoglio e' simulato o paper, per loro e' tutto reale.
  L'impostazione si cambia dal portale (Impostazioni, «Nascondi agli agenti la modalita' dei
  portafogli (simulazione/paper)») o con `PUT /api/settings/app` (`{"mcp_hide_mode": false}`);
  portale e Telegram mostrano sempre la modalita'. Le descrizioni dei tool non citano la simulazione
  dei portafogli (i backtest sono «test su dati storici»).
- `get_portfolio`: valutazione mark-to-market (EUR): equity, esposizione, margini, potere d'acquisto, posizioni, P&L del giorno, `code`, `in_totals`.
- `get_positions`: posizioni aperte con prezzo medio, mark e P&L non realizzato; le posizioni
  USA hanno anche `extended` (come in `get_quote`).
- `get_transactions`: movimenti del ledger del portafoglio, dal piu' recente, con filtri e paginazione (`before_seq`).
- `get_performance`: serie dell'equity e statistiche (rendimento, max drawdown, sharpe) su un periodo.
- `get_risk_limits`: stato di rischio: soglie di margine, profilo effettivo (con `description`, il «Quando usarlo» del profilo), perdita giornaliera, kill switch. Per un portafoglio in giornata anche `day_trading` (leva di giornata, posizioni di giornata, orari della seduta); nessun tetto al numero di operazioni di giornata (tolto il 03/12/2026): `used_5d` e `pending` sono solo informazione.
- `check_tradable` (`portfolio_id`, `symbols`): quali strumenti si possono davvero comprare nel
  portafoglio, come li accetta il suo broker (qualsiasi numero di simboli; permesso `read`). Risponde
  per simbolo `{tradable, long_unleveraged, short, fractional, partial_close, reason}`:
  `tradable` `true` (si apre una posizione), `false` (non si puo': `reason` in italiano dice
  perche', es. «non disponibile presso il broker», «solo con leva presso il broker»,
  «strumento non trovato»), `null` (non noto ora:
  «verifica presso il broker non riuscita: riprova più tardi»). `long_unleveraged`: acquisto
  senza leva accettato; `short`: vendita allo scoperto possibile; `fractional`: quantita'
  frazionarie; `partial_close`: si puo' vendere una parte della posizione. Un portafoglio
  senza broker risponde dal catalogo. La risposta del broker resta valida 12 ore (un lavoro
  del worker, dopo l'avvio, la rinnova per gli strumenti delle strategie approvate, delle
  watchlist degli agenti del portafoglio, delle posizioni e degli ordini aperti, poi per il
  resto del catalogo, a piccoli blocchi). Un acquisto di uno strumento con `tradable: false`
  e' rifiutato subito con `INVALID_ORDER` e quel motivo (`place_order`, `place_bracket_order`,
  `place_oco_order`); le vendite non sono toccate. Nel portale: pagina del portafoglio,
  riquadro «Strumenti presso il broker».
- `preview_order`: esegue i controlli pre-trade senza inserire l'ordine (stima di prezzo, costi, potere d'acquisto); `tradable` e' lo strumento come lo risponde `check_tradable`, e un acquisto che il broker rifiuterebbe e' `ok: false` con `INVALID_ORDER` e il motivo.
- `place_order`: inserisce un ordine (market, limit, stop, stop_limit, trailing_stop); `client_order_id` rende l'invio idempotente.
- `place_bracket_order`: ingresso piu' take profit e stop loss in un gruppo OCO.
- Campo facoltativo `valid_until` di `place_order` e `place_bracket_order`: data e ora ISO con fuso
  (es. `2026-11-18T21:55:00+01:00`) o `"close"` (chiusura regolare di oggi del mercato dello
  strumento; non per crypto e FX). Solo per l'ingresso: se a quell'ora non e' eseguito,
  SMTrading lo annulla (anche presso il broker, con l'annullamento normale) e l'ordine
  risulta `expired` (`order.expired`), con le uscite bracket annullate; la parte gia'
  eseguita resta, con stop e target sulla qty eseguita. Il valore e' nel campo
  `valid_until` degli ordini. Un valore non valido (passato, senza fuso, mercato gia' chiuso
  oggi) e' `INVALID_ORDER` con `field: valid_until`.
- `place_oco_order`: due ordini a riposo collegati: quando uno si esegue l'altro viene annullato.
- `modify_order`: modifica quantita' o prezzi di un ordine aperto, con nuovi controlli di rischio.
- `cancel_order`: annulla un ordine aperto.
- `cancel_all_orders`: annulla tutti gli ordini aperti del portafoglio (opzionalmente di un solo simbolo).
- `get_order`: un ordine con i suoi fill.
- `list_orders`: ordini del portafoglio, dal piu' recente, filtrabili per stato (`"open"` = non ancora conclusi); senza `portfolio_id` quelli di tutti i portafogli dell'agente.
- `close_position`: chiude una posizione (o parte di essa) con un ordine market reduce-only.
- `close_all_positions`: chiude tutte le posizioni aperte con ordini market reduce-only.
- Campo facoltativo `decision_id` degli strumenti che creano ordini (`place_order`,
  `place_bracket_order`, `place_oco_order`, `close_position`, `close_all_positions`): il
  `decision_id` restituito da `log_decision` per la decisione che ha generato l'ordine. Deve
  esistere ed essere dello stesso agente, altrimenti `INVALID_ORDER` con `field: decision_id`
  e nessun ordine registrato. E' salvato in `orders.decision_id` (anche sulle uscite bracket e
  su entrambe le gambe OCO), per il collegamento decisione → ordine → esecuzione; non compare
  nelle risposte degli ordini. Senza il campo gli strumenti funzionano come prima.
- `search_instruments`: cerca strumenti per simbolo o nome (al massimo 50 risultati), filtrabili per `asset_class` e `market`: prima il catalogo (`in_catalogo: true`), poi, con `include_provider` (default `true`), i risultati dei provider non ancora in catalogo che si possono aggiungere (`in_catalogo: false`, `aggiungibile: true`). La ricerca non crea nulla: per aggiungerne uno basta chiamare `get_instrument(symbol)` (o quotarlo, o fare trading).
- `get_instrument`: anagrafica di uno strumento e stato del suo mercato; un simbolo non in catalogo viene aggiunto automaticamente (vedi sotto). Anagrafica e risultati di `search_instruments` riportano anche `sector` (settore in italiano, oppure ETF / Crypto / Cambi), `industry` (per gli ETF il tipo: Azionario, Obbligazionario, Materie prime...) e `indices` (gli indici di appartenenza: SP500, NDX, FTSEMIB, DAX, CAC40, MDAX); `null` quando non noti.
- `get_quote`: ultime quotazioni (bid, ask, last) per qualsiasi numero di simboli (SMTrading li chiede ai fornitori a blocchi). Le azioni USA hanno
  anche `extended`: con la seduta regolare chiusa, l'ultimo prezzo pre-market o after-hours
  `{session: "pre"|"post", price, change_pct_vs_close, ts}` (variazione in % sull'ultima
  chiusura regolare), altrimenti `null`. Orari estesi: solo informativo, ordini e stop si
  valutano solo in seduta regolare (nessun trading negli orari estesi; mark, P&L, segnali e
  indicatori restano sulla seduta regolare). Fonte: Yahoo, cache 60 s.
- `get_bars`: barre OHLCV per timeframe e intervallo.
- `get_price_history`: lo storico dei prezzi conservato nel database di SMTrading, senza chiamare i fornitori (quello che non c'e' nel database non c'e'): candele `1m` o `1d` (`timeframe`), dalla piu' vecchia, al massimo `limit` righe (predefinito 1000, massimo 5000; `truncated: true` se ce ne sono altre). Predefiniti: `to_ts` = adesso, `from_ts` = un giorno prima (1m) o 365 giorni prima (1d). Ogni candela: `ts`, `open`, `high`, `low`, `close`, `volume`, `provider` (con `1d` anche `day`, il giorno di borsa). Le candele con `provider: "ticks"` sono costruite dai prezzi raccolti (senza volume). Lo storico arriva fino a 10 anni di giornaliere e 1 anno al minuto, recuperati di notte. Sola lettura.
- `get_ticks`: ogni prezzo ricevuto da SMTrading per un simbolo (`bid`, `ask`, `last`, `volume` se c'e', `provider`), dal database, dal piu' vecchio; un prezzo uguale al precedente non si conserva. Finestra al massimo 60 minuti (predefinita: gli ultimi 15), al massimo `limit` righe (predefinito 1000, massimo 5000; `truncated`). Sola lettura.
- `get_news_history`: le notizie che SMTrading ha letto dal 04/12/2026 (database, nessuna fonte chiamata): titolo, sito, ora di pubblicazione, link, simboli, lingua e paese se noti, dalla più recente. Filtri `symbol`, `query` (parole del titolo), `source` (fornitore o sito), `since` / `until` (date o istanti; predefiniti gli ultimi 7 giorni), `limit` 1-200 (predefinito 50; `truncated`). Mai il testo dell'articolo: si apre il link. Sola lettura.
- `get_macro_history`: lo storico delle serie di `get_macro` (FRED, BCE, Eurostat; recuperato dal 2000 dove la fonte lo permette): `series` una o fino a 10 (`"DGS10"`, `"IT_DE_10Y,EA_HICP"`, `"UNRATE_IT"`), punti dal più vecchio (`date`, `period`, `value`) tra `since` e `until` (predefinito l'ultimo anno), al massimo `limit` per serie (massimo 5000). Senza `series`, o con una sconosciuta: l'elenco delle serie conservate (`available`). Sola lettura.
- `get_sentiment_history`: il sentiment conservato giorno per giorno: `series` `fear_greed` (cripto 0-100), `VIX` (chiusura Cboe), `cftc:<mercato>` (posizione netta degli speculatori), `tono:<ricerca>` (tono GDELT); oppure `topic` (fed, inflazione, lavoro, recessione, crescita, mercati) per le quotazioni dei mercati di previsione lette (Polymarket, una per mercato e ora; `query` filtra la domanda). `since` / `until` (predefiniti gli ultimi 90 giorni), `limit` fino a 5000. Sola lettura.
- `get_events_history`: gli eventi di calendario conservati: `kind` `macro` (ForexFactory: ora, valuta, importanza, previsto, precedente), `earnings` (date dei risultati dai fornitori, stima e valore effettivo se dato), `filing` (documenti SEC EDGAR); filtri `symbol`, `currency`, `min_importance`, `since` / `until` (predefinito da 30 giorni prima a 14 dopo), `limit` fino a 500. Aggiornati quando una lettura successiva li cambia. Sola lettura.
- `get_social_mood`: l'umore dei social su un simbolo, giorno per giorno, letto dal modello locale di SMTrading sui post pubblici (Bluesky, Reddit quando accesi; database, nessuna fonte chiamata): `giorni` [{`giorno`, `menzioni` (spam esclusi), `tono_medio` (−2..+2), `voci` (voci non confermate o tentativi di pump), `spam`, `media_30g` (menzioni al giorno nei giorni osservati prima, al massimo 30), `rapporto`, `giorni_storico`, `storico_sufficiente`, `segnali`: `picco_menzioni` | `tono_crollato` | `possibile_pump`}], `ultimi_post` (i 10 più recenti, senza autore: `fonte`, `ora`, `estratto`, `tono`, `argomento`, `voce`), `fonti_accese`, `nota`. `days` 1-30 (predefinito 7). Contesto, mai un segnale d'ordine; liste vuote = lavoro spento o niente letto. `picco_menzioni` e `tono_crollato` vengono solo dopo almeno 7 giorni di raccolta sul titolo: prima `storico_sufficiente` è falso e `media_30g` è nulla (storico insufficiente, nessun confronto con 0). PM, RM, Market Analyst, News Analyst. Sola lettura.
- `get_news_europa`: le notizie delle fonti ufficiali europee che SMTrading legge per il conto Europa (BCE, comunicati delle società), nella lingua originale, dalla più recente: titolo, lingua, paese, fonte, link, simboli; `traduzione` {`titolo_it`, `sommario_it`, `simboli_modello`, `modello`, `tradotta_at`} quando il modello locale l'ha tradotta (lavoro di un modello: confrontare con il titolo originale), `classificazione` quando il modello delle notizie l'ha letta. Filtri `symbol`, `source`, `language`, `since`/`until` (predefinito gli ultimi 7 giorni), `limit` 1-200 (predefinito 50). Database, nessuna fonte chiamata. News Analyst, PM, RM, Market Analyst, CEO, Quant Researcher. Sola lettura; informazione, mai un segnale d'ordine.
- `get_digest`: i riassunti delle notizie preparati dal modello locale, da leggere al posto delle liste di `get_news`: per simbolo (predefinito: i titoli in portafoglio, poi le proposte aperte, poi le watchlist; al massimo 60), `finestra` `giorno` (ultime 24 ore, pronti dalle 07:30) o `intraday` (da mezzanotte, al più ogni ora 09:00-22:00). Ogni riassunto: `testo` e `punti` (fonti `n:<id notizia>` / `e:<id evento>`), `tono`, `gravi` (con link, dal database), `conteggi`, `mercato`, `eventi`, `generato_at`, `misura`; i simboli senza riassunto sono in `mancanti` (usare `get_news`); `stato` attivo | spento | senza_modello. Opinione di un modello con i numeri verificati, mai un segnale d'ordine. PM, RM, Market Analyst, News Analyst. Sola lettura.
- `get_call_summary`: la scheda più recente della conference call sui risultati di un simbolo (o del `period`, es. `2026-Q3`), preparata dal modello locale dalla trascrizione: `summary` null | {`period`, `call_date`, `source`, `transcript_from`, `model`, `card`: `sintesi`, `guidance`, `numeri` (con `verificato`), `tono`, `domande_analisti`, `rischi`}, `pending`, `note`. Usare come fatti solo i numeri con `verificato`=true. Contesto, mai un segnale d'ordine. News Analyst, Market Analyst, PM, RM, Quant Researcher. Sola lettura.
- `request_call_summary`: mette in coda una conference call per trascrizione e riassunto: esattamente uno fra `audio_url` e `transcript_url` (https, scaricabili e consentiti dal sito; mai pagine webcast con registrazione). FORBIDDEN finché Matteo tiene spente le richieste degli agenti; al massimo 10 al giorno (RATE_LIMITED). Risultato {`id`, `symbol`, `queued`, `status`, `note`}; la scheda si legge poi con `get_call_summary`. News Analyst, Market Analyst.
- `get_central_banks`: i documenti di Fed e BCE (comunicati, conferenze, discorsi, interviste, verbali, testimonianze; feed pubblici) letti dal modello locale di SMTrading: `documenti` [{`banca` `fed`|`bce`, `tipo`, `titolo`, `data`, `link`, `tono` falco|colomba|neutro, `decisione` rialzo|taglio|invariati (solo comunicati e conferenze che ne annunciano una), `cosa_cambia`, `novita` rispetto al documento precedente}], `troncato` (al più 20 documenti / ~20 KB, i più recenti), `totale`, `nota`. `days` 1-30 (predefinito 14), `bank` `fed`|`bce`|`ecb`. Opinione del modello, mai un segnale d'ordine; lista vuota = lavoro spento o niente letto. PM, RM, Market Analyst, News Analyst, CEO, Quant Researcher. Sola lettura.
- `get_insider_trades`: le operazioni dei dirigenti e dei soci rilevanti (SEC Form 4, solo USA) di un `symbol`, lette dal codice (numeri esatti, nessun modello): `operazioni` [{`data`, `persona`, `ruolo`, `codice` (P acquisto sul mercato, S vendita, A assegnazione, M esercizio, F tasse…), `azioni`, `prezzo`, `azioni_dopo`, `piano_10b5_1`, `depositato`, `link`}], `riepilogo` (acquisti_mercato, vendite_mercato, vendite_piano_10b5_1), `nota`. `days` 1-365 (predefinito 90). Solo i titoli tenuti o osservati. PM, RM, Market Analyst, News Analyst. Sola lettura.
- `get_company_links`: con `symbol`, fornitori, clienti e concorrenti dal bilancio annuale più recente (`dal_bilancio`, letti dal modello locale, ogni nome controllato nel testo, `ticker` quando trovato) e dalle notizie classificate (`dalle_notizie`), più `notizie_gravi_legati` (ultimi 7 giorni); senza `symbol`, le notizie gravi sulle aziende legate ai titoli tenuti (ogni notizia una volta, gli altri titoli toccati in `anche`; al più 3 per titolo e 20 in tutto, `troncato`). Il ruolo è l'opinione del modello; elenco vuoto non vuol dire «nessun legame». PM, RM, Market Analyst, News Analyst. Sola lettura.
- `get_market_status`: apertura/chiusura e prossimi orari di uno o tutti i mercati
  (`NASDAQ`, `NYSE`, `MTA`, `XETRA`, `EURONEXT_PARIS`, `EURONEXT_AMSTERDAM`, `EURONEXT_BRUSSELS`,
  `EURONEXT_LISBON`, `EURONEXT_DUBLIN`, `MADRID`, `SIX`, `STOCKHOLM`, `COPENHAGEN`, `HELSINKI`, `OSLO`,
  `VIENNA`, `CRYPTO`, `FX` e `LSE`). Le chiusure
  straordinarie decise dall'admin (pagina *Mercati*: giorno chiuso o chiusura anticipata)
  hanno la precedenza sul calendario e sono gia' comprese negli orari. `LSE` (Londra) c'e'
  **solo per gli orari**: i titoli londinesi non sono negoziabili (non entrano in catalogo).
- `get_snapshot`: la «fotografia del giro» (dal 16/12): in una chiamata le letture di ogni ciclo, ciascuna con la funzione e i permessi dello strumento singolo e solo se il ruolo ha quello strumento: `portafogli`, `posizioni` e `limiti` (per portafoglio), `blocchi`, `ordini_aperti` (fino a 100), `allarmi` (20 da `alerts_after_id`), `attivita` (30 eventi del feed da `feed_after_id`), `decisioni` (20), `regole_del_team`, `mercati`. `portfolio_id` facoltativo (predefinito: tutti i portafogli dell'agente). Una sezione lenta o in errore è `null` ed è in `non_disponibili` con lo strumento da usare al suo posto (`usa`). `giro`: i motivi per cui SMTrading ha fatto partire l'ultimo giro controllato dell'agente (ultime 3 ore), altrimenti `null`. PM, RM, Execution Supervisor. Sola lettura.
- `get_active_signals`: in una chiamata i segnali d'ingresso e d'uscita **adesso** delle strategie approvate (di un portafoglio o di tutti quelli dell'agente): STR-id, tipo, simbolo, `side` (entry/exit), valore e soglia della regola, barra (`on`, `bar_time`), `held` / `open_entry`; per portafoglio strategie, simboli seguiti e segnali. Dal calcolo della pagina «Segnali» in cache (`as_of`), nessuna richiesta ai fornitori per chiamata. PM, RM, CEO, Market Analyst. Sola lettura.
- `get_indicators`: indicatori tecnici (sma, ema, rsi, atr, bollinger, macd, vwap).
- `get_forecast`: forchetta di rischio a `horizon` barre (1-20) dal Sestante. Con barre `1d`: HAR con gli eventi in calendario per azioni e forex (utili, Fed, BCE, inflazione e lavoro USA; elencati in `events` con `type`, `date`, `in_bars`), GARCH per le crypto; con altri timeframe GARCH(1,1) con t di Student sulle chiusure. Risposta: `range80_pct`, `range80_price`, `sigma_pct`, quantili 10-90 % per ogni passo e (dal 5/12, per 1 e 5 barre giornaliere) `measured_coverage`: quante volte la forchetta ha tenuto davvero negli ultimi 30 giorni per quella classe e orizzonte (`coverage_pct`, di solito 70–77 % invece dell'80 %): si dimensiona su quella. Misura di rischio simmetrica, mai un segnale d'ordine. Richiede l'indirizzo del Sestante (pagina Sestante, «Indirizzo di Sestante»; prima di salvarlo `SMT_NEUROGRAPH_URL`, es. `http://192.168.4.4:18088/api/serie`, sulla VPN WireGuard) con gli strumenti accesi; senza, o se il Sestante non risponde, `PROVIDER_UNAVAILABLE`.
- `get_bracket_odds`: su 100 ordini simili, quanti toccano prima l'obiettivo e quanti prima lo stop (o nessuno dei due) entro `horizon` barre (1-20, predefinito 10), per un `side` buy|sell con `stop`, `target` ed `entry` (predefinito: l'ultima chiusura). Il Sestante usa la stessa forchetta di get_forecast (HAR con gli eventi per azioni e forex sul giornaliero, GARCH per le crypto e gli altri timeframe) e simula i percorsi del prezzo senza deriva. Risposta: `p_target_first`, `p_stop_first`, `p_neither`, `avg_bars_to_exit`, `gain_pct`, `loss_pct`, `expected_pct_after_costs` (10 pb per lato, o `cost_bp` se indicato: costo per lato in punti base da 0 a 200, mandato al Sestante come `costo_pb` e ripetuto in `cost_bp_per_side`; 10 pb è alto per le grandi azioni USA, il Sestante ha misurato circa 1 pb per lato più lo slittamento sul Nasdaq-100, prova T0-k), `events`. Misura di rischio per scegliere le distanze e la dimensione: niente direzione, mai un segnale d'ordine. Prova del Sestante: T0-h (calibrazione sul catalogo contro le frequenze storiche per distanza in ATR). Stesse condizioni di indirizzo del Sestante di get_forecast; ordini incoerenti (per un buy serve stop < entry < target) → `INVALID_ORDER`.
- `get_regime`: il rischio del momento per un simbolo, dal Sestante: una descrizione, mai una previsione né una scelta di strategia. `volatility` (volatilità attesa a `horizon` barre, la stessa di get_forecast, e il suo percentile nella storia recente del titolo, livello `low`/`normal`/`high`), `movement` (rendimento a 20 e 60 barre, distanza dal massimo a 20 e 252 barre, posizione nell'intervallo di 252 barre), `together` (solo `1d`: correlazione media della classe nelle ultime 20 sedute e suo percentile su due anni, dall'archivio del Sestante), `events`, e per le azioni europee `open_gap` (il salto atteso dell'indice europeo all'apertura dalla seduta americana dello stesso giorno: avviene prima dell'apertura, non si opera). Prove del Sestante: nessun regime ha migliorato la scelta delle strategie al netto dei costi (T0-r … T0-r7); il livello di volatilità corrisponde a quello che succede dopo. Stesse condizioni di indirizzo del Sestante di get_forecast.
- `get_market_link`: quanto si muove DI SOLITO un'azione USA o europea in un giorno in cui il suo indice (S&P 500 o Euro Stoxx 50) fa `index_move_pct` per cento (da ±0,01 a ±15, es. `-2`), dal Sestante. È condizionato, mai una previsione: non dice cosa farà l'indice e non dà una direzione. Risposta: `index`, `expected_pct`, `range80_pct` (`[basso, alto]`), `beta`, `market_share` (da 0 a 1: quanta parte dei movimenti del titolo è mercato; se è bassa il titolo va per conto suo e l'atteso dice poco), `index_move_sigma`, `largest_index_move_seen_pct` ed `extrapolated` (l'indice non ha fatto un movimento così nei 250 giorni usati), `days_used`, `as_of`, `note`. Solo barre giornaliere; crypto e forex → `INVALID_ORDER` (prova incerta e prova fallita). Prova del Sestante T0-an2: la fascia all'80 % ha contenuto l'80 % dei casi nel 2011–2018 e il 77 % (USA) e l'81 % (UE) a giugno–novembre 2026; nei giorni mossi del 2026, pochi (14 e 6), i titoli si sono mossi circa il 14 % meno dell'atteso. Stesse condizioni di indirizzo del Sestante di get_forecast. Sola lettura.
- `get_short_check`: prima di uno short su un'azione USA o europea, i pericoli che la prova T0-bp del Sestante ha trovato dietro gli short peggiori, da 500 barre giornaliere (almeno 70). Risposta: `light` (`green`/`yellow`/`red`), `dangers` (`name` `volatility` o `earnings`, `on`, `value`, `threshold`, `why_it` = il testo del Sestante in italiano), `vol21_pct`, `vol_percentile` (da 0 a 1 fra circa 826 azioni USA e UE di oggi), `stocks_compared`, `earnings_within_15_days` (data o `null`), `earnings_known`, `as_of`, `note_it`, `note`. Prova T0-bp: 750 mila short simulati a 10 sedute su 689 azioni dal 2000; con la volatilità nel quinto più alto le perdite oltre il 15 % sono state 4,4 volte più frequenti (5,75 % contro 1,31 %), con una trimestrale entro 15 giorni 2,2 volte (3,76 % contro 1,74 %) e lo stop è scattato 4 volte più spesso. La media a 200 giorni NON è un filtro per gli short (va al contrario). Toglie gli short peggiori, non dice che uno short guadagnerà; non blocca nulla. Crypto e forex → `INVALID_ORDER` (non provate). Stesse condizioni di indirizzo del Sestante di get_forecast. Sola lettura.
- `get_portfolio_risk` (`portfolio_id`, dal 5/12/2026): quanto può perdere in un giorno tutto il portafoglio, dal Sestante, con le posizioni di oggi (valore di mercato in EUR, negativo per gli short) e il patrimonio. Risposta: `var95_pct` ed `es95_pct` (la perdita superata circa 1 giorno feriale su 20 e la media di quei giorni, in % del patrimonio; anche in EUR), `sigma_pct`, `positions` (`symbol`, `weight_pct`, `daily_vol_pct`, `risk_share_pct`: la quota del rischio, somma 100), `correlated_pairs`, `gross_exposure_pct`, `net_exposure_pct`, `effective_positions`, `historical_var95_pct`, `breaches_last_250_pct`, `excluded` (posizioni senza abbastanza storia, tolte dal calcolo, col loro peso), `as_of`, `note_it`, `note`. Metodo del Sestante: HAR con la notte per titolo, correlazioni EWMA, soglia ACI; prova T0-g su 300 portafogli: sforamenti 5,42 % contro il 5 %, non dimostrato migliore di RiskMetrics nel punteggio. Rendimenti nella valuta di ogni titolo (il cambio contro l'euro non entra). Ruoli: PM e RM. Senza posizioni risponde zero senza chiamare il Sestante. Sola lettura, mai un ordine.
- `get_trend_status`: dove sta un simbolo rispetto alla sua media a 200 giorni, dal Sestante (500 barre giornaliere, almeno 220; qualsiasi simbolo). Risposta: `above_200d`, `distance_pct`, `ma200`, `days_since_cross` (`null`: nessun incrocio visto), `days_observed`, `crosses_last_year`, `as_of`, `note_it`, `note`. Prove T0-bg e T0-bh: stare fuori quando l'indice è sotto la media ha tagliato le perdite nei ribassi lunghi (USA dal 1930: perdita massima −33 % invece di −73 %; confermato su 17 borse), ma rende meno della borsa, dal 2010 il vantaggio è quasi nullo e nei crolli rapidi (1987, 2020) non protegge. Contesto per le posizioni lunghe, mai un segnale d'ordine, non per gli short. Stesse condizioni di indirizzo del Sestante di get_forecast. Sola lettura.
- `get_decision_costs`: quanto costa decidere accanto a quanto hanno reso i portafogli, negli ultimi `days` giorni (1-365, predefinito 30, oggi compreso e parziale), dal database di SMTrading (le stesse fonti delle righe «costo» e «valore» del file notturno «portafoglio» per il Sestante). `costs`: il costo LLM/API di tutti gli agenti (USD, da Paperclip) per giorno e per agente; `portfolios`: per ogni portafoglio che l'agente può leggere (o solo `portfolio`, id o codice) il valore all'inizio e alla fine, i versamenti netti e la variazione al netto dei versamenti (EUR), anche per giorno; `totals`: `cost_usd`, `usd_eur_rate`, `cost_eur`, `result_eur`, `result_after_cost_eur`, `cost_usd_per_eur_result` (`null` se il risultato non è positivo), `pace_days`, `yearly_cost_usd_at_pace`. Numeri neutri, nessun consiglio. Sola lettura.
- `get_target_cost_check`: il costo di andata e ritorno per un `broker` (`alpaca`, `t212`, `etoro`, o il tipo di collegamento come `alpaca_paper`) e la classe del simbolo, confrontato con `target_pct` e `stop_pct` (distanze in percento). Commissioni dai listini dei broker che SMTrading propone per i portafogli (`fees/broker_presets.py`: Alpaca azioni 0, Alpaca crypto 0,25 % per lato, eToro crypto 1 %…), spread dalla quotazione denaro/lettera quando c'è, altrimenti un valore tipico per classe (`spread_source: default`). Risposta: commissione per lato, `spread_pct`, `round_trip_cost_pct`, `target_over_cost`, `stop_over_cost`, `below_3x_costs`, `note`. Slittamento, tasse sulle vendite e cambio non contati. Prove T0-r6 e T0-r8 del Sestante: con le commissioni crypto di Alpaca l'obiettivo predefinito di +0,5 % non poteva vincere nessuna operazione; il margine lordo delle regole automatiche stava fra −0,1 e +1,2 pb per operazione. Solo informazione: non blocca né cambia regole o ordini. Lo stesso controllo è il campo `cost_check` della creazione delle regole nel portale e di `GET /api/auto-rules/costs` con `target_pct` (il blocco esistente sulle commissioni resta com'è). Sola lettura.
- `get_economic_calendar`: il calendario economico della settimana in corso (ForexFactory, file pubblico non ufficiale): `title`, `currency` (es. `USD`, `EUR`, `All`), `time_utc` e `time_rome`, `importance` (`low`/`medium`/`high`, piu' `holiday`/`none`), `forecast` e `previous` come pubblicati (il dato effettivo non c'e': si legge nelle notizie dopo l'uscita). Dal 16/12, per i dati importanti USA/EUR usciti, `esito` (se il lavoro è acceso): `uscito`, `rispetto_attese` sopra|sotto|in_linea (calcolato dal codice), `pressione_tassi`, `lettura`; con `fonte` FRED tutto calcolato dal codice sulla serie ufficiale, altrimenti il valore è trovato nelle notizie e controllato nel testo (`come_scritto`). Filtri: `currency` (`"USD"` o `"USD,EUR"`), `min_importance` (predefinito `low` = tutti), `from_date`/`to_date` (date ISO dentro la settimana in corso, da domenica a sabato di New York; fuori → `INVALID_ORDER`). Il file si legge al massimo una volta l'ora (cache condivisa); se una lettura fallisce si usa la copia precedente (`stale: true`), senza alcuna copia `PROVIDER_UNAVAILABLE` «non disponibile». Sola lettura.
- `get_company_filings`: i documenti ufficiali di una societa' quotata negli USA da SEC EDGAR, dal piu' recente (`forms` predefiniti 8-K, 10-Q, 10-K, 4, e 20-F/6-K per gli emittenti esteri; `limit` 1-50, predefinito 20): `form`, `filed`, `report_date`, `title` (per gli 8-K con le voci, es. «Results of Operations and Financial Condition» = risultati), `items`, `link`. Piu' `facts`, i numeri principali dai dati strutturati: ricavi, utile netto, utile per azione diluito, flusso di cassa operativo (`quarter` = ultimo trimestre, `year` = ultimo esercizio), attivo, passivo, patrimonio netto, cassa, debito a lungo termine, azioni in circolazione (`null` per chi non pubblica dati US-GAAP). Simboli non USA → `SYMBOL_NOT_FOUND`; EDGAR che non risponde → `PROVIDER_UNAVAILABLE`. Richieste con un nome generico del progetto (`SMT_SEC_USER_AGENT`, mai dati personali), al massimo 10 al secondo; cache 30 minuti (documenti) e 12 ore (numeri). Sola lettura.
- `get_document_cards`: le schede dei documenti ufficiali di una società (SEC EDGAR 8-K, 10-Q, 10-K, 6-K, prospetti d'offerta 424B5; comunicati stampa delle società europee dove c'è una fonte aperta) letti per intero dal modello locale di SMTrading, dal documento più recente: `tipo`, `data`, `titolo`, `link`, `voci` (dell'8-K), `fatti_chiave` (`testo`, `numeri` trovati alla lettera nel documento), `impatto` positivo/negativo/neutro con `motivo` in una riga, `segnali_allarme` (`tipo` going_concern, restatement, diluizione, taglio_guidance; `fonte` regola o modello, con la `citazione`). Con i PDF accesi (`documenti_pdf`, spento di base) una scheda può avere anche `allegati` (i PDF letti, o perché no) e `letti_da_immagine` (`avviso`, `fatti` con `testo`, `numeri`, `pagina`, `file`): numeri letti da tabelle e grafici in immagine, **mai verificati**, ogni `testo` comincia con «[letto da immagine, non verificato]»; non entrano mai in `fatti_chiave`. `since` una data, `limit` 1-50 (predefinito 20). Dal database di SMTrading: nessuna fonte né modello chiamati; lista vuota = nessuna scheda ancora. È la lettura di un modello, non un ordine: verificare il documento prima di agire. Sola lettura.
- `get_earnings_brief`: le schede «prima dei conti», preparate dal modello locale la sera prima dei conti di un titolo in un portafoglio a soldi veri (o con un ordine d'ingresso aperto) o nelle liste d'osservazione degli agenti, tenute 4 giorni dopo: `schede` [{`symbol`, `data_conti`, `consenso`, `sorprese`, `notizie`, `documenti`, `posizioni` (distanze da stop e obiettivo, calcolate alla chiamata e solo per i propri portafogli), `osservazione`, `liste` (le proprie liste d'osservazione), `sintesi`, `testo`}], `stato`, `nota`. Solo i propri portafogli e le proprie liste; `symbol` facoltativo. PM, RM, Market Analyst, News Analyst. Sola lettura, mai un ordine.
- `get_macro`: il quadro economico da un elenco fisso di serie, ciascuna con ultimo valore, data, valore precedente e variazione (`change`). `region` `us` (FRED: tasso Fed funds, titoli di Stato a 2 e 10 anni e pendenza della curva, inflazione attesa a 10 anni, inflazione CPI e di fondo su un anno, disoccupazione, posti di lavoro, richieste di sussidio, indice di stress finanziario della Fed di St. Louis), `euro` (BCE: tassi ufficiali, €STR, curva AAA a 2 e 10 anni e pendenza, rendimenti a 10 anni di Germania, Italia, Francia, Spagna e spread sul Bund, inflazione armonizzata e di fondo; più una sezione Eurostat: inflazione armonizzata su un anno, PIL sul trimestre precedente e disoccupazione di Germania, Italia, Francia e area euro, id `HICP_IT`, `GDP_QOQ_DE`, `UNEMP_EA`…; ogni paese ha l'ultimo dato che ha pubblicato); vuoto: entrambe, in `sections` con uno `status` ciascuna (`ok`, `non configurato`, `disattivata`, `non disponibile`). La parte USA richiede la chiave gratuita `SMT_FRED_API_KEY` nel `.env`: senza, `status: "non configurato"` (con `region: "us"` → `PROVIDER_UNAVAILABLE`). Ogni sezione porta la citazione obbligatoria della fonte (`attribution`; per FRED la frase «not endorsed or certified by the Federal Reserve Bank of St. Louis»); escluse le serie con diritti di terzi (VIX, spread ICE e Moody's: `excluded`; il VIX arriva da Cboe in `get_sentiment`). Cache un'ora (Eurostat 6 ore). Contesto per rischio e dimensione, mai un segnale d'ordine. Sola lettura.
- `get_sentiment`: umore e posizionamento del mercato, in `sections` con uno `status` ciascuna (`ok`, `disattivata`, `non disponibile`, `non applicabile`, `nessun dato`) e la citazione della fonte (`attribution`, da riportare se si usa il dato). `fear_greed`: indice Fear & Greed delle cripto di alternative.me (0 = paura estrema, 100 = avidità estrema; `value`, `classification`, `previous`, `change`, `history`). `short_volume` (solo con `symbol`, titoli USA; `BRK.B` diventa `BRK/B`): volume giornaliero delle vendite allo scoperto FINRA Reg SHO degli ultimi giorni pubblicati (il file esce dopo la chiusura americana), `short_volume`, `total_volume`, `short_ratio` e `average_short_ratio`; è il volume del giorno segnato «allo scoperto» (market maker compresi), non le posizioni aperte; dati FINRA per uso non commerciale. `positioning`: CFTC Commitments of Traders, posizioni del martedì pubblicate il venerdì, su futures euro, yen, sterlina, oro, petrolio WTI, S&P 500 e-mini e titolo USA a 10 anni: per ognuno `open_interest`, `speculators` (lunghi, corti, netto, variazione del netto sulla settimana, netto in % dell'open interest) e `commercials`. `vix`: chiusure giornaliere del VIX da Cboe (`value`, `change`, `closes`, e `range` nell'ultimo anno: minimo, massimo, percentile). `parts` sceglie le sezioni (predefinite tutte; `short_volume` solo con `symbol`, altrimenti `INVALID_ORDER`; con `parts: ["short_volume"]` un simbolo non USA → `SYMBOL_NOT_FOUND`); `days` 1-30 (predefinito 5; allo scoperto al massimo 10). Se tutte le sezioni chieste falliscono → `PROVIDER_UNAVAILABLE`. Cache: un'ora (Fear & Greed), 6 ore (CFTC, VIX), file FINRA di ogni giorno 4 giorni. Contesto per il rischio, mai un segnale d'ordine. Sola lettura.
- `get_news_world`: notizie di tutto il mondo da GDELT su una società, un paese o una parola chiave (`query` da 2 a 200 caratteri, frasi tra virgolette), negli ultimi `days` giorni (1-30, predefinito 3): `articles` dal più recente (`title`, `url`, `domain`, `language`, `country`, `seen_at` UTC; `limit` 1-50, predefinito 20) e `tone`, il tono medio della copertura (sotto 0 = negativo, di solito tra -10 e +10) con minimo, massimo e ultimo punto; `language` facoltativa in inglese (`english`, `italian`…). GDELT accetta una richiesta ogni 5 secondi: le ricerche si mettono in fila e restano in cache 15 minuti; se GDELT rifiuta la seconda richiesta, gli articoli arrivano lo stesso con `tone: null` e `tone_error`. Citazione `attribution` di GDELT. Contesto, mai un segnale d'ordine. Sola lettura.
- `get_predictions`: mercati di previsione (Kalshi, Polymarket) su un tema fisso, `topic`: `fed` (decisioni sui tassi nelle prossime riunioni), `inflazione` (CPI, CPI di fondo, PCE USA), `lavoro` (nuovi posti, disoccupazione, sussidi USA), `recessione` (recessione USA), `crescita` (PIL USA), `mercati` (S&P 500 e Nasdaq-100 a fine anno, società più grande del mondo); `source` `kalshi`, `polymarket` o `both` (predefinito). Fino a 15 mercati, per volume e alternando le fonti, al massimo 5 dello stesso evento: `question` (testo originale), `source`, `event`, `probability_pct` del SÌ (o di `outcome` se indicato) dal prezzo medio tra denaro e lettera (`price_basis` `mid`) o dall'ultimo scambio se la forbice è larga (`last`), `volume_24h` in `volume_unit` (Kalshi: contratti, Polymarket: USD), `close_date`, `url`. `sources` con `status` e `attribution` di ciascuna; se una è spenta o non risponde, risponde l'altra e `missing` dice quale manca (entrambe giù: `PROVIDER_UNAVAILABLE`). Cache 15 minuti. Probabilità implicite dai prezzi, non previsioni certe: contesto, mai un segnale d'ordine. Sola lettura. Kalshi nasce spento (i suoi termini riservano i dati a chi fa trading su Kalshi e vietano l'uso con l'intelligenza artificiale): si accende solo se lo decide Matteo.
- Le dodici fonti sono connettori della pagina *Connettori* (ForexFactory `forexfactory`, SEC EDGAR `sec_edgar`, FRED `fred`, BCE `ecb`, Eurostat `eurostat`, alternative.me `feargreed`, FINRA `finra`, CFTC `cftc`, Cboe `cboe`, GDELT `gdelt`, Kalshi `kalshi`, Polymarket `polymarket`): accese/spente, stato, ultimo errore, limite di richieste al minuto e quote. Una fonte spenta risponde `PROVIDER_UNAVAILABLE` «fonte disattivata nella pagina Connettori».
- `get_fx_rate`: cambio tra due valute.
- `get_news`: ultime notizie per simboli (default: quelli in portafoglio).
- `get_fundamentals`: dati fondamentali: settore, capitalizzazione, P/E, EPS, dividend yield.
- `get_earnings_calendar`: eventi di utili in un intervallo di date.
- `get_dividends`: eventi di dividendo di un simbolo.
- `screen`: selezione di strumenti per filtri.
- `get_triggered_alerts`: notifiche dei portafogli dell'agente (o indirizzate a lui): `{alerts, next_after_id}`; senza cursore dalla piu' recente, con `since`/`after_id` dalla piu' vecchia; `limit` 1-500.
- `list_watchlists`: le watchlist dell'agente con i loro simboli.
- `create_watchlist`: crea una watchlist vuota (nome unico per agente).
- `add_to_watchlist`: aggiunge simboli (del catalogo, o aggiunti automaticamente) a una watchlist; le loro quotazioni vengono seguite in streaming.
- `remove_from_watchlist`: toglie simboli da una watchlist.
- `delete_watchlist`: elimina una watchlist.
- `create_alert`: crea un alert di prezzo: `price_above`/`price_below` (valore = prezzo) o `change_pct_above`/`change_pct_below` (valore = variazione percentuale dal prezzo alla creazione, es. `-5`). Il prezzo e' `last`, altrimenti il mid; scatta una sola volta e arriva in `get_triggered_alerts` come notifica `price_alert` (`payload`: `alert_id`, `symbol`, `condition`, `value`, `price`).
- Modifiche dell'amministratore: se l'admin rimuove un simbolo da una watchlist, elimina una watchlist o annulla un alert, l'agente riceve in `get_triggered_alerts` una notifica `watch_changed` (`payload`: `action` = `remove_symbol` | `delete_watchlist` | `cancel_alert`, `watchlist`, `symbol` o `alert_id`).
- `list_alerts`: gli alert dell'agente, filtrabili per stato (`active`/`triggered`).
- `delete_alert`: elimina un alert dell'agente.

### 🔴 Portafogli reali: un portafoglio `reale` usa denaro vero

*Questa sezione e' per gli operatori umani: gli agenti hanno le loro istruzioni (pagina
«Istruzioni agenti», `docs/paperclip-agents`).* Al momento **non esiste nessun
collegamento live**: tutto quanto segue e' pronto ma non attivato (vedi «Denaro reale» nel
README).

- Un portafoglio collegato a un conto reale (Alpaca live, Trading 212 Invest, eToro) con il denaro
  reale attivo invia gli ordini degli agenti al **conto vero**, senza alcuna conferma per
  ordine, entro i limiti del portafoglio. Ogni ordine reale produce una notifica Telegram.
  L'esecuzione e' asincrona come per i portafogli paper (`place_order` risponde con
  l'ordine aperto; fill o rifiuto arrivano dopo, da controllare con `get_order`).
- Stato del collegamento, `live_state`: `configured` (sospeso, nessun invio), `dry_run`
  (prova a secco: gli ordini passano da rischio e invio ma si fermano prima del broker),
  `armed` (denaro reale). In `list_portfolios`/`get_portfolio`:
  - con `mcp_hide_mode` attivo (default) l'agente vede `mode: "reale"` e
    `live_state: "armed"` **solo** per un collegamento attivo; per `dry_run` e
    `configured` i due campi sono omessi e il portafoglio appare come qualsiasi altro;
  - con `mcp_hide_mode` spento vede sempre `mode` (`reale` solo se `armed`, altrimenti
    `paper`) e `live_state`.
- **Prova a secco e modalita' nascosta:** con `mcp_hide_mode` attivo gli agenti non vedono
  mai `LIVE_DRY_RUN` ne' gli stati `dry_run`/`configured`: un ordine fermato dalla prova a
  secco appare all'agente esattamente come un ordine rifiutato dal broker senza motivo:
  errore/`reject_code` `PROVIDER_UNAVAILABLE` con messaggio `"rejected by the broker"` e
  attivita' `live.order.rejected` (livello `warning`, senza il payload). Il portale
  (ordine rifiutato con il payload salvato) e Telegram mostrano invece la prova a secco.
  Con `mcp_hide_mode` spento l'agente riceve `LIVE_DRY_RUN`.
- **Nessuna traccia di simulazione per gli agenti:** con `mcp_hide_mode` attivo le
  esecuzioni (`fills` di `get_order`/`list_orders`, `data` delle attivita'
  `order.filled`/`order.partially_filled`) non hanno il campo `source` (simulatore o
  broker), e host/tipi dei broker paper/demo nei testi appaiono come quelli reali: un
  portafoglio simulato e uno reale si leggono allo stesso modo. Portale e Telegram restano
  invariati.
- **Nessun metodo MCP attiva, collega, scollega o disattiva conti reali**, ne' toglie un
  reduce-only automatico del denaro reale o chiude tutte le posizioni reali: lo fa solo
  l'admin dal portale (attivazione, collegamento, ripresa e chiusura con TOTP) o, per la
  sola disattivazione, con `python -m smtrading.cli live disarm`. I token degli agenti non hanno alcun
  permesso in piu' per i portafogli reali.
- **Il kill switch blocca anche le chiusure**: su un portafoglio reale ogni invio e'
  rifiutato con `KILL_SWITCH_ACTIVE`, compresi `close_position`, `close_all_positions` e gli
  ordini reduce-only; passano solo le cancellazioni (`cancel_order`, `cancel_all_orders`) e
  gli ordini di «Chiudi tutte le posizioni reali» dell'admin.
- Controlli in piu' prima dell'invio: niente vendite allo scoperto (`SHORT_NOT_ALLOWED`);
  tetto di liquidita' (`LIVE_CASH_LIMIT`, vedi sotto). Nessun tetto al numero di ordini
  reali (il fusibile di frequenza e' stato tolto il 03/12/2026, decisione di Matteo).
- Piu' portafogli possono condividere un conto reale, ognuno con la sua quota di contante:
  per l'agente non cambia nulla (vede solo i suoi portafogli; un acquisto deve stare nel
  contante del suo portafoglio, altrimenti `LIVE_CASH_LIMIT`). Disattivazione, prova a
  secco e kill switch valgono per tutto il collegamento.
- Un'anomalia della sorveglianza (conto cambiato, differenze di riconciliazione, esito
  sconosciuto di un ordine) mette il portafoglio in reduce-only: l'agente riceve
  `REDUCE_ONLY` sulle aperture finche' l'admin non riprende con il TOTP.

### Strumenti: catalogo e aggiunta automatica

Il catalogo contiene circa 4.900 strumenti verificati (02/12/2026): circa 3.300 azioni ed ETF USA (ogni titolo di NYSE, NASDAQ, NYSE Arca/American e Cboe che Alpaca tratta, con prezzo di almeno 5 USD e almeno 10 milioni di USD scambiati al giorno; S&P 500, MidCap 400 e SmallCap 600 con i loro codici indice), circa 1.400 azioni ed ETF europei (le azioni liquide, almeno 1 milione di EUR al giorno, di Xetra `.DE`, Borsa Italiana `.MI`, Parigi `.PA`, Amsterdam `.AS`, Bruxelles `.BR`, Lisbona `.LS`, Dublino `.IR`, Madrid `.MC`, Zurigo `.SW` in CHF, Stoccolma `.ST` in SEK, Copenaghen `.CO` in DKK, Helsinki `.HE`, Oslo `.OL` in NOK, Vienna `.VI`; gli ETF UCITS piu' scambiati su Xetra), circa 100 crypto in USD (quelle scambiate sia su Binance sia su Kraken, niente stablecoin) e le coppie forex maggiori e incrociate (`EURUSD`, ...). Londra (`.L`, in pence) non c'e'. Una volta al mese gli strumenti diventati poco scambiati vengono disattivati (mai quelli in uso). Mercati: `NASDAQ`, `NYSE`, `MTA`, `XETRA`, `EURONEXT_PARIS`, `EURONEXT_AMSTERDAM`, `EURONEXT_BRUSSELS`, `EURONEXT_LISBON`, `EURONEXT_DUBLIN`, `MADRID`, `SIX`, `STOCKHOLM`, `COPENHAGEN`, `HELSINKI`, `OSLO`, `VIENNA`, `CRYPTO`, `FX`.

Quando un agente usa un simbolo che non e' in catalogo (`get_instrument`, `get_quote`, `get_bars`, `get_indicators`, `preview_order`, `place_order` e varianti, `create_alert`, `add_to_watchlist`, `run_backtest`), la piattaforma prova ad aggiungerlo:

- accettati: azioni ed ETF su NASDAQ/NYSE in USD, `.MI`/`.DE`/`.PA` in EUR, crypto `XXX-USD`, forex `XXXYYY`, solo con una quotazione attuale a prezzo positivo;
- rifiutati con `INVALID_ORDER` "Strumento non supportato: <motivo>": OTC, LSE/GBX e altre borse, fondi, crypto non in USD, prezzo nullo; un simbolo che nessun provider conosce resta `SYMBOL_NOT_FOUND`; un guasto dei provider e' `PROVIDER_UNAVAILABLE` (si puo' riprovare);
- nessun tetto alle aggiunte per agente; l'admin puo' disattivare l'aggiunta automatica dalla pagina Mercati (allora un simbolo sconosciuto e' `SYMBOL_NOT_FOUND`);
- uno strumento disattivato dall'admin non viene mai riattivato;
- lo strumento aggiunto resta in catalogo anche se l'operazione che l'ha richiesto fallisce, con origine "auto: agente <nome>", una riga di audit e una notifica `instrument.added`.

### Backtest

Simulazione pura di una strategia solo long su barre storiche: non tocca portafogli, ordini ne' broker.

- `run_backtest`: mette in coda un backtest e risponde `{backtest_id, status: "queued"}`. Parametri: `strategy` (`sma_cross` con `fast=20`, `slow=50`; `rsi_reversion` con `period=14`, `buy_below=30`, `sell_above=70` e filtro di tendenza facoltativo `sma_filter=n` (compra solo con chiusura sopra la SMA n); `breakout` con `lookback=20`, `exit_lookback=10`; `momentum` con `lookback=63`, `skip=0`, `enter_above=0`, `exit_below=0` (ROC in % della chiusura di `skip` barre fa rispetto a `lookback` barre prima: compra sopra `enter_above`, vende sotto `exit_below`, `exit_below` <= `enter_above`, valori da -100 a 1000); `donchian` con `entry=20`, `exit=10` (compra sopra il massimo delle `entry` barre precedenti, vende sotto il minimo delle `exit` precedenti) e stop facoltativo `atr_stop=k` (vende anche sotto il massimo delle ultime `entry` barre meno k × ATR); `buy_and_hold`; tutte tranne `buy_and_hold` accettano il filtro di volatilita' `max_atr_pct` (salta gli ingressi con ATR sopra quella % della chiusura) e `atr_period` (default 14); i filtri facoltativi valgono 0 = spento), `symbols`, `from_date`, `to_date`, `timeframe` (default `1d`), `initial_cash` (default `10000`, diviso in parti uguali tra i simboli), `params`, `portfolio_id` (opzionale, serve `read`: ne usa le commissioni e lo slippage, altrimenti la regola globale), `slippage_bps` (opzionale; precedenza: parametro, portafoglio, 5 bps). La commissione e' risolta per ogni simbolo (classe di attivita'); la parte fissa e i limiti min/max sono convertiti dalla valuta della regola a quella dello strumento al cambio dell'inizio del backtest, e `fx_pct` si somma alla percentuale per le operazioni in valuta diversa; senza cambio disponibile resta la regola cosi' com'e' con il warning `fee_currency_unconverted:EUR->USD`. Con un periodo inferiore a un anno il CAGR e' annualizzato da un periodo breve (warning `cagr_annualised_from_short_span`). I segnali si eseguono all'apertura della barra successiva con slippage. Chiusura a fine seduta `close_at_session_end` (barre intraday su mercati con calendario; default: vero se `portfolio_id` e' un portafoglio in giornata, altrimenti falso): ogni posizione aperta si chiude alla chiusura dell'ultima barra che finisce entro la fine della seduta meno i minuti della chiusura di sicurezza del portafoglio (`day_close_minutes`, altrimenti il default dei portafogli), mezze giornate e festivi compresi, e dopo quel momento nella stessa seduta non si apre nulla, come fa SMTrading dal vivo per i portafogli in giornata; queste uscite hanno `exit: "session_close"` e sono contate in `metrics.session_closes` (con `session_close_minutes` nel risultato); con barre giornaliere e' ignorata (warning `session_close_needs_intraday_bars`), su mercati senza seduta (crypto, FX) pure (warning `session_close_not_applicable:SIMBOLO`). Nessun tetto per agente a backtest in coda, simboli o periodo (tolti il 03/12/2026): la coda li esegue uno alla volta, ciascuno entro un tempo massimo di esecuzione (`backtest.runner.TIMEOUT_S`; oltre: `failed` con «timeout», si divide la richiesta).
- `get_backtest`: stato e risultato di un backtest dell'agente (di un altro agente: `FORBIDDEN`). Il `result` contiene `metrics` (`total_return_pct`, `cagr_pct`, `max_drawdown_pct`, `sharpe`, `win_rate_pct`, `trades`, `exposure_pct`), `equity` (al massimo 1000 punti) e `trades`; un backtest fallito ha `error`.
- `list_backtests`: i backtest dell'agente, dal piu' recente, senza curva e operazioni; filtro `status`, `limit` 1-100 (comprende i 10 migliori di ogni prova in blocco, vedi `run_backtest_batch`).

### Ricerca sulle strategie (Quant; lettura anche per il CEO)

Analisi sullo storico costruite sul motore dei backtest (stessa esecuzione all'apertura della barra successiva, stesse commissioni e slippage, nessun dato futuro): non toccano portafogli, ordini ne' broker. Si mettono in coda come `run_backtest` e le esegue il worker; rispondono `{research_id, kind, status: "queued"}`. Con `portfolio_id` (serve `read`) valgono commissioni e slippage del portafoglio. Accettano anche `close_at_session_end`, con lo stesso default e lo stesso effetto di `run_backtest` (nel walk-forward `oos_metrics` aggregate contano anche `session_closes`). Nessun tetto per agente alle analisi in coda, ai simboli, alle combinazioni o al periodo (tolti il 03/12/2026): la coda le esegue una alla volta, ciascuna entro un tempo massimo di esecuzione (`backtest.research_runner.TIMEOUT_S`). `grid` e' `{parametro: [valori]}` sopra i `params` fissi; le combinazioni che la strategia rifiuta (per esempio `fast >= slow`) sono saltate e contate. `metric`: `sharpe` (default), `total_return_pct`, `cagr_pct`, `win_rate_pct`, `max_drawdown_pct` (piu' basso e' meglio).

- `run_walk_forward`: il periodo e' diviso in `windows` (2-10, default 5) coppie in campione / fuori campione; i tratti fuori campione si susseguono fino a `to_date`, il tratto in campione e' `is_pct` % della finestra (50-90, default 70); `mode` `rolling` (default, il campione scorre) o `anchored` (parte sempre da `from_date`). In ogni finestra la combinazione migliore di `grid` sul campione e' eseguita sul tratto fuori campione, che non ha mai visto (le barre del campione servono solo a scaldare gli indicatori). Risultato: `windows` (per finestra: date, `best_params`, `is_metrics`, `oos_metrics`), `oos_metrics` aggregate (tratti fuori campione concatenati: `total_return_pct`, `max_drawdown_pct`, `sharpe`, `trades`, `win_rate_pct`, `positive_windows_pct`, `mean_is_return_pct`, `mean_oos_return_pct`, `efficiency` = rendimento medio fuori / dentro il campione), `stability` (`param_changes`, `stability_pct`, `most_common_params`), `verdict` (`solida`, `fragile`, `da scartare`, `dati insufficienti` con meno di 10 operazioni fuori campione) con `reasons`, `oos_equity`.
- `run_param_sweep`: ogni combinazione di `grid` sull'intero periodo. Risultato: `rows` ordinate per `metric` (o con `sort: "robust"` per `robust`, la mediana della metrica sulla combinazione e le vicine nella griglia, un passo in ogni parametro), con `neighbours` e `neighbour_median`; `best_by_metric`, `best_by_robust`, `isolated_peak` (la migliore per metrica non e' la piu' robusta); `heatmap` (`x_param`, `y_param`, `x_values`, `y_values`, `z`) con esattamente 2 parametri che variano.
- `run_portfolio_backtest`: piu' strategie che condividono un capitale. `sleeves`: `[{strategy, params, symbols}]` (nessun tetto a strategie, simboli o coppie). `sizing` a budget di rischio (decisione del 02/12): `risk_pct` (1: % dell'equity rischiata allo stop per ingresso) e/o `risk_eur` (importo fisso; vale il minore), `stop_pct` (5: stop sotto il prezzo d'ingresso, applicato), `max_weight_pct` (20: tetto per posizione), `max_total_risk_pct` (rischio totale agli stop delle posizioni aperte, % dell'equity; default: il limite `max_loss` piu' stretto tra gli obiettivi attivi di `portfolio_id`, altrimenti spento; un ingresso e' ridotto al budget rimasto, `total_risk_source` dice da dove viene), `min_position_eur` (facoltativo) e `max_cost_pct` (1: se le commissioni di andata e ritorno superano questa % della posizione l'ingresso e' rifiutato), `max_positions` (facoltativo, di default nessuno: il numero di posizioni nasce dal budget di rischio); gli ingressi oltre un limite o senza liquidita' sono rifiutati e contati (`refused_max_positions`, `refused_risk_budget`, `refused_min_size`, `refused_cash`, `refused_breaker`). Blocco per perdita giornaliera: `max_daily_loss_pct` / `max_daily_loss_eur`, altrimenti quelli del profilo di rischio di `portfolio_id`, altrimenti spento; raggiunto, niente nuovi ingressi per il resto del giorno e alla barra successiva. Risultato: `metrics` (quelle di `run_backtest` piu' `stops`, `breaker_trips`, `refused_*`), `equity` con `drawdown_pct`, `contribution` per strategia (`pnl`, `contribution_pct`, `trades`, `win_rate_pct`, `fees`), `correlation` (`labels`, `matrix`) dei rendimenti giornalieri delle strategie, `breaker_events`, `trades`, `daily_loss_source`. Con ingressi rifiutati, `warnings` riporta `refused_entries:<motivo>:N` e, se dopo l'ultimo ingresso eseguito altri sono stati rifiutati, `no_entries_after:<data>:refused:N` (con l'equity piatta dopo quella data il risultato copre solo fino a lì).
- `run_backtest_batch` (prove di backtest in blocco, Quant): tante varianti in una chiamata. Da `strategy` + `grid` (sopra i `params` fissi) × `symbols` (ogni simbolo da solo con `per_symbol: true`, il default; tutti insieme con il capitale diviso con `false`) e/o da `variants: [{strategy, params, symbols}]` (senza `symbols` valgono quelli principali); doppioni tolti. Ogni variante e' un `run_backtest` (stesse strategie, costi, esecuzione, `close_at_session_end`) sulle barre scaricate una volta per simbolo (prima dallo storico prezzi nel database). Risultato: `rows` in classifica per `metric` (`{rank, variant, strategy, params, symbols, metrics, buy_and_hold_return_pct, vs_buy_and_hold_pct, beats_buy_and_hold, backtest_id}`: il confronto e' con «compra e tieni» sugli stessi simboli e periodo), `beat_buy_and_hold`, `baselines`; le 10 migliori diventano anche backtest completati dell'agente (`backtest_id`, leggibili con `get_backtest`). E' un'analisi di ricerca (scarica le barre di ogni simbolo una volta sola). Nessun tetto a varianti o simboli. Stesso permesso di `run_backtest`.
- `get_research`: stato e risultato completo di un'analisi; leggibile da chi l'ha lanciata e da chi ha `read` sul suo portafoglio (cosi' il CEO legge quelle del Quant); altrimenti `FORBIDDEN`. Un'analisi fallita ha `error`.
- `list_research`: le analisi leggibili dall'agente, dalla piu' recente, con un riepilogo (`summary`) al posto del risultato; filtri `kind` (`walk_forward`, `param_sweep`, `portfolio`, `batch`), `status`, `limit` 1-100.

### Laboratorio (Sperimentatore; lettura anche per CEO, RM e PM)

Strategie sperimentali scritte come codice Python (spec 2026-12-05-strategie-sperimentali). Gli ultimi 12 mesi restano fuori dallo sviluppo per la prova finale. Chi chiama cosa: `mcp/roles.py` (`run_lab_*` solo lo Sperimentatore; `get_lab_status` anche CEO, RM e PM; `get_lab_code` anche il CEO).

- `run_lab_backtest` (`code`, `universe`, `description`, `from_date`, `to_date`, facoltativi `sets`, `macro_series`, `warmup_days`, `stop_pct`): registra il codice (stesso SHA-256 = stessa strategia, vale la prima dichiarazione) e mette in coda un backtest di sviluppo sul periodo visibile: `{lab_ref (LAB-n), backtest_id, status: "queued", attempts_this_month, warnings}`; il risultato si legge con `get_backtest`, piu' i controlli di sguardo al futuro e di determinismo (un codice i cui segnali cambiano tagliando i dati successivi, o tra due esecuzioni uguali, finisce `failed` col primo giorno e simbolo diversi). `code`: al massimo 100 KB, con `def signals(data)` al primo livello che restituisce per ogni simbolo `"buy"` / `"sell"` / `"hold"` per ogni giorno di `data.days(symbol)`; gira senza rete, con pandas/numpy e `smt_lab` (gli indicatori di SMTrading). `universe` 1-50 simboli, `description` in italiano (20-1000 caratteri), `sets` `bars_1d` (sempre) piu' `bars_1m`, `ticks`, `news`, `macro` (con `macro_series`), `sentiment`, `predictions`, `events`, `fundamentals_daily`, `sestante`; ogni riga ha `known_at` (UTC). `warmup_days` 0-2000. Segnali alla chiusura del giorno eseguiti all'apertura successiva, solo long, 4000 EUR, commissioni del Laboratorio. Un periodo che entra negli ultimi 12 mesi e' accorciato (`warnings`), uno tutto dentro e' rifiutato. Ogni codice nuovo e' un tentativo del mese.
- `run_lab_holdout` (`lab_ref`): la prova finale sugli ultimi 12 mesi, una volta per codice, solo dopo uno sviluppo completato dello stesso codice e solo da chi l'ha scritto (altrimenti `FORBIDDEN`): `{lab_ref, backtest_id, status: "queued", from_date, to_date}`; si legge con `get_backtest`. Una prova finale fallita per un motivo non del codice (dati, gabbia ferma, tempo scaduto) si puo' richiedere.
- `get_lab_status` (`lab_ref` facoltativo): le strategie del Laboratorio dalla piu' recente, con stato (`in_prova`, `sperimentale`, `new`, `new_reale`, `ritirata`, `respinta`), dichiarazione, `criteria` di promozione (dopo la decisione del CEO), ultimi segnali notturni, ultimo sviluppo e prova finale in breve; piu' `slots_free` (posti `sperimentale` liberi su 5) e `attempts_this_month`. `consenso` dice la risposta di Matteo per i conti reali (`stato` attesa/si/no, `importo_eur`): `new_reale` e' solo la richiesta del CEO, senza il suo si' nel portale le entrate sui conti reali sono rifiutate (`FORBIDDEN`), e oltre `importo_eur` (posizioni aperte e acquisti in attesa su tutti i conti reali, copie comprese) pure (`RISK_LIMIT_EXCEEDED`); le uscite mai. Sola lettura.
- `get_lab_code` (`lab_ref`): il codice congelato di una strategia: `{ref, sha256, code}`. Sola lettura.

### Ricerca notturna (Sperimentatore; lettura anche per il CEO)

Ogni notte (22:30-06:30) la Ricerca notturna prova in massa varianti delle strategie approvate e combinazioni nuove sullo storico, con i controlli contro la fortuna (spec 2026-12-12-ricerca-notturna-design). Chi chiama cosa: `mcp/roles.py` (`get_research_candidates` CEO e Sperimentatore; `add_research_family` solo lo Sperimentatore).

- `get_research_candidates` (`stato` facoltativo: `in_attesa`, `in_prova`, `proposta`, `ritirata`, `scaduta`): `{candidate, in_prova, non_funziona, notti, soglie}`: le candidate dalla piu' recente (`ref` RIC-n, parametri, simboli, metriche fuori campione, controlli, criteri della prova dal vivo sul portafoglio nascosto), le famiglie scartate negli ultimi 30 giorni (da non riproporre), le ultime 14 notti e le soglie. Una candidata in `proposta` ha superato 20 giorni di prova: il CEO decide per i portafogli di prova; dopo il secondo periodo SMTrading chiede a Matteo. `consenso` dice la risposta di Matteo per i conti reali (`stato` attesa/si/no, `importo_eur`): senza il suo si' nel portale le entrate sui conti reali sono rifiutate (`FORBIDDEN`), e oltre `importo_eur` (posizioni aperte e acquisti in attesa su tutti i conti reali, copie comprese) pure (`RISK_LIMIT_EXCEEDED`); le uscite mai. Sola lettura.
- `add_research_family` (`strategia`, `simboli` 1-20, facoltativi `entrata`, `uscita`, `filtro` per `strategia: "combinata"`, `nota` al massimo 300 caratteri): chiede di provare una famiglia alle prossime notti, con la stessa griglia e gli stessi controlli delle altre (al massimo 20 famiglie suggerite in attesa). Risponde `{chiave, nome, strategia, simboli, suggerita_da, nota}`. Scrive solo nella tabella della Ricerca: nessun ordine, nessuna strategia approvata.

### Blocco aperture (CEO)

- `set_trading_halt`: attiva (`active: true`) o revoca (`active: false`) il blocco delle nuove aperture. Serve il permesso `halt` (di solito solo il CEO; senza: `FORBIDDEN` con `details.needed = "halt"`). `scope` `global` (tutti i portafogli, default) o `portfolio` (con `portfolio_id`, serve `read` su quel portafoglio); `reason` 1-500 caratteri, obbligatoria per attivare (i caratteri di controllo sono rimossi). Risponde `{active, changed, halt}` (attivando anche `canceled`: quanti ordini in attesa che aprirebbero esposizione sono stati annullati): la stessa motivazione una seconda volta non cambia nulla (`changed: false`), una motivazione diversa sostituisce il blocco (`halt.set` con `replaces`, «Motivo aggiornato»); revocare senza blocco attivo da' `{active: false, changed: false, halt: null}`. Un blocco impostato dagli amministratori lo revocano (o modificano) solo loro: `FORBIDDEN` «Blocco impostato dagli amministratori: solo loro possono revocarlo». SMTrading invia da se' il messaggio Telegram critico (`halt.set` / `halt.cleared`, `already_sent` nel feed): non ripeterlo.
- `get_trading_halt`: aperto a tutti gli agenti. I blocchi attivi che coprono i portafogli dell'agente (o solo `portfolio_id`, serve `read`): `{halted, halts: [{id, scope, portfolio_id, portfolio, reason, set_by, since}]}`, dal piu' recente; `set_by` e' il nome dell'agente o `system` (un blocco di `system` non si revoca ne' si modifica: `FORBIDDEN`).

Mentre un blocco copre un portafoglio, ogni ordine che aumenterebbe l'esposizione (nuove posizioni, incrementi, aperture short, ingresso di bracket e OCO) e' rifiutato con `TRADING_HALTED` e messaggio `Aperture sospese dal CEO: <motivo>`; il rifiuto resta registrato come ordine `rejected`. Restano permessi gli ordini che riducono o chiudono (`close_position`, vendite fino alla quantita' posseduta), gli stop loss / take profit delle posizioni esistenti, gli annullamenti, le liquidazioni e la sincronizzazione col broker. All'attivazione gli ordini di apertura gia' in attesa (limit, stop, ingressi di bracket con le loro uscite) dei portafogli coperti sono annullati (presso il broker per gli ordini reali); restano gli ordini reduce-only, le uscite delle posizioni esistenti (stop loss, take profit, OCO di chiusura) e le chiusure. Un'apertura sfuggita all'annullamento e' comunque rifiutata quando scatterebbe o prima dell'invio al broker. Il controllo e' quello del kill switch (che ha la precedenza) e vale per portafogli simulati, paper e reali. Il permesso si concede dalla scheda dell'agente o con `python -m smtrading.cli agent halt-permission NOME on`.

### Obiettivi

- `get_goals`: nessun parametro; aperto a ogni agente con almeno un portafoglio (`read` o `trade`; senza portafogli: `FORBIDDEN`). Gli obiettivi attivi fissati in SMTrading (pagina «Obiettivi») con l'avanzamento nel periodo in corso: `{goals: [{name, horizon, scope, portfolio_id, portfolio_name, kind, period_start, period_end, start_eur, current_eur, flows_eur, change_eur, capital_eur, target_eur, pct, target_pct, gap_eur, elapsed_pct, status, as_of, benchmark, benchmark_pct, diff_pp, loss_pct}]}`. Solo gli obiettivi sul totale (`scope` `total`, `portfolio_id` null) e quelli dei portafogli dell'agente: mai quelli di altri portafogli; gli obiettivi che non si ripetono escono una volta concluso il loro periodo. Un obiettivo sul totale somma tutti i portafogli attivi: i suoi importi in EUR (`start_eur`, `current_eur`, `flows_eur`, `change_eur`, `capital_eur`, `target_eur`, `gap_eur`) ci sono solo se l'agente vede tutti i portafogli attivi, altrimenti sono null (restano `pct`, `target_pct`, `elapsed_pct`, `status` e i campi dell'indice e della perdita). `horizon` `week` (lunedi'-domenica), `month`, `quarter`, `year` (periodi di calendario, Europe/Rome) o `custom` (date fissate); `kind` `min` (un minimo da superare), `cap` (un tetto da non superare), `max_loss` (una perdita da non raggiungere: `target_pct` e' il limite, es. "5" = al massimo -5% nel periodo; `target_eur` e' la soglia minima di equity; `loss_pct` = la perdita attuale del periodo, dall'inizio a ora, 0 se in guadagno: non la peggiore toccata, e lo stato `max_loss` segue questa perdita attuale) o `beat_index` (battere l'indice `benchmark` - `SPY`, `QQQ` o `VWCE.DE` - di `target_pct` punti, anche 0; `benchmark_pct` = la variazione dell'indice nel periodo in EUR, `diff_pp` = `pct` - `benchmark_pct`; `target_eur` = l'equity che pareggerebbe l'indice piu' il margine); `benchmark`, `benchmark_pct`, `diff_pp` null per gli altri tipi, `loss_pct` null salvo `max_loss`; `period_start`/`period_end` `YYYY-MM-DD` (fine inclusa); importi in EUR e percentuali come stringhe, null finche' non ci sono dati del periodo; versamenti e prelievi non sono mai guadagni o perdite: `flows_eur` = versamenti meno prelievi del periodo, `change_eur` = `current_eur` - `start_eur` - `flows_eur` (quanto hanno reso i portafogli), `capital_eur` = `start_eur` piu' i versamenti del periodo (il capitale al lavoro), `pct` = `change_eur` / `capital_eur`; `target_eur` = `start_eur` + `flows_eur` + `capital_eur` x l'obiettivo (per `max_loss` la soglia, che si sposta con versamenti e prelievi); `gap_eur` = `target_eur` - `current_eur` (quanto resta da guadagnare); `elapsed_pct` = la parte del periodo trascorsa in giorni di borsa (0-100); `status` `raggiunto`, `in linea`, `in ritardo` (sotto la quota proporzionale al tempo trascorso, oltre mezzo punto), `oltre il tetto` (solo `cap`), `nel limite` / `vicino al limite` (perdita da 80% del limite) / `superato` (perdita pari o oltre il limite) (solo `max_loss`), `avanti` (scarto pari o oltre il margine) / `in linea` / `indietro` (sotto il margine di oltre mezzo punto) (solo `beat_index`; `non iniziato` finche' manca il dato dell'indice), `non iniziato`, `concluso`. Ordine: orizzonte (settimana, mese, trimestre, anno, personalizzato), poi totale prima dei portafogli, poi nome. I limiti di rischio vengono sempre prima dell'obiettivo. Quando un obiettivo minimo passa «in ritardo» SMTrading apre da se' un task «OBIETTIVO …» al CEO; quando un obiettivo `max_loss` e' «vicino al limite» o «superato» apre «RISCHIO OBIETTIVO …» al Risk Manager e al CEO: nessun blocco automatico, decidono gli agenti.

### Istruzioni

- `get_instructions_appendix`: aperto a tutti gli agenti (nessun permesso sui portafogli). L'appendice delle istruzioni degli agenti (documento «Appendice» della pagina «Istruzioni agenti», slug `appendice`, versione corrente): i casi rari che le istruzioni indicano con «→ §<id>». Senza `section` risponde l'indice `{sections: [{id, title}]}`; con `section` (es. `"C9"`, `"§PM3"`, maiuscole/minuscole indifferenti) `{id, title, text}`. Un id sconosciuto da' `INVALID_ORDER` con `details.field = "section"` e `details.available` (gli id esistenti); senza appendice nel database `NOT_FOUND`. Una sezione inizia con una riga `## §<ID> · <titolo>` (ID = lettere maiuscole e cifre) e arriva alla successiva.

### Decisioni, feed delle attivita' e Telegram

- `log_decision`: registra una decisione nello storico permanente (visibile nella web app): `kind` (`proposal`, `approval`, `veto`, `allocation`, `strategy`, `risk_rule`, `other`, `lesson`, `team_rule`), `summary` (1-500 caratteri), `portfolio_id` facoltativo (serve `read`), `symbols` (al massimo 50, max 32 caratteri l'uno, portati in maiuscolo e senza duplicati), `details` (oggetto, al massimo 8 KB). Tre campi facoltativi, da compilare sempre: `outcome` (`approvata`, `respinta`, `sospesa`, `modificata` o `informativa`), `subject` (cosa si decide, in chiaro, al massimo 200 caratteri, es. «incrocio medie mobili 10/30 su SPY, QQQ e DIA») e `reason` (perche', al massimo 300 caratteri). Due campi facoltativi per misurare le previsioni: `confidence` (intero 0-100, quanto l'agente e' sicuro) ed `expected` (`{return_pct: numero, horizon_days: intero 1-365}`, il rendimento atteso in % e in quanti giorni; nessun'altra chiave); un valore non valido e' `INVALID_ORDER` con `field` `confidence` o `expected`. Risponde `{decision_id, created_at}`; non invia messaggi Telegram. `lesson` (errore o perdita evitabile) con `details` `{what_happened, why, next_time, agents: [ruoli], refs: [id decisione o task]}`; `team_rule` (regola del team nata dalle lezioni) con `details` `{rule, applies_to: [ruoli], from_lesson_ids, review_by, status: active|retired}`: una regola si ritira con una nuova `team_rule` con `status` `retired`, e non supera mai i limiti del profilo di rischio, il kill switch o un blocco.
- `get_decisions`: le decisioni visibili all'agente, dalla piu' recente, filtrabili per `portfolio_id` (serve `read`, altrimenti `FORBIDDEN`), `agent` (nome o id; un agente sconosciuto da' `[]`), `kind` (es. `team_rule` per le regole del team, `lesson` per le lezioni), `since`; `limit` 1-200 (default 50). Ogni decisione ha anche `outcome`, `subject`, `reason`, `confidence` ed `expected` (`null` se non dati).
- `get_activity_feed`: il feed delle attivita' (ordini, fill, eventi di rischio, alert, decisioni) dei portafogli dell'agente e globali: `{items, next_after_id}`; `limit` 1-200. Vedi sotto il contratto del cursore.
- `send_telegram`: invia un messaggio al gruppo Telegram (serve il permesso `notify`, altrimenti `FORBIDDEN`): `text` inviato cosi' com'e', senza formattazione; `level` `info` (nessun prefisso), `warning` (🟠) o `critical` (🔴). Limiti e errori nella sezione «Notifiche Telegram».

#### Decisioni

Ogni agente registra con `log_decision` ogni decisione presa in Paperclip (proposte,
approvazioni, veti, allocazioni, strategie, regole di rischio, altro) e poi coinvolge il
Notifier con un task o una menzione: il Notifier non fa polling. Le decisioni restano nello
storico (web app, *Notifiche*) e compaiono nel feed e nei riepiloghi: il riepilogo delle
18:00 ha la sezione «🧭 Decisioni di oggi» (il settimanale «della settimana»), raggruppata
per tipo, una riga per decisione «✅/❌/⏸ <subject> — <portafoglio> — <reason>» con
l'agente; senza `subject`/`reason` (agente non aggiornato o decisione vecchia) si usa
`summary` accorciato. Al massimo 15 righe, poi «… e altre N». `portfolio_id`
facoltativo: senza, la decisione e' globale e visibile a tutti gli agenti; con, serve il
permesso `read` su quel portafoglio. Violazioni dei limiti (tipo, lunghezza, simboli,
dimensione di `details`) danno `INVALID_ORDER` con `details.field`.

#### Feed delle attivita'

Tipi: `order.accepted`, `order.filled`, `order.partially_filled`, `order.rejected`,
`order.canceled`, `order.expired`, `kill_switch`, `portfolio.reset`, `portfolio.cash`, gli
avvisi di rischio e del broker (`liquidation`, `daily_loss`, `margin_warning`,
`broker.order_unknown`, `broker.liquidation_waiting`, `broker.fill_price_missing`,
`broker.reconciliation_diff`, `order.replace_failed`, `broker.renewal_failed`,
`broker.order_renewed`), `price_alert`, `instrument.added`,
`split_orders_canceled`, `decision.<kind>` e ogni altro tipo di notifica (livello `info`).
Livelli: `critical`, `warning`, `executed`, `info`. Ogni elemento:
`{id, ts, type, level, agent, agent_id, portfolio, portfolio_id, summary, data, already_sent}`.

Contratto del cursore (come «Polling degli alert»):

1. Prima chiamata senza `since`/`after_id`: gli ultimi `limit` elementi, dal piu' recente, e
   `next_after_id` = id del piu' recente tra quelli assestati (`null` se non ce ne sono).
2. Chiamate successive con `after_id = next_after_id`: solo gli elementi piu' nuovi, in
   ordine crescente di id; `next_after_id` e' l'ultimo id restituito oppure lo stesso cursore.
   Con `since` si parte dal piu' vecchio dopo quella data. Un `after_id` sconosciuto da'
   `INVALID_ORDER` (`details.field = after_id`).
3. **Finestra di assestamento di 3 s**: un elemento e' visibile (e il cursore lo supera)
   solo quando ha almeno 3 secondi, cosi' una transazione ancora aperta non viene saltata.
   Un elemento appena creato compare quindi alla chiamata successiva.
4. Se una pagina contiene `limit` elementi richiamare subito. Gli elementi possono ripetersi
   (per esempio alla ripartenza da `since`): **deduplicare per `id`**.
5. `already_sent: true`: SMTrading lo invia o lo inviera' da se' su Telegram (gia'
   inviato, in coda, nel riepilogo della notte o non ancora pianificato, per esempio con il
   worker fermo; resta `true` anche se poi e' scartato perche' in pausa da piu' di 24 ore). **Non ripeterlo**: quando il worker riparte SMTrading lo invia comunque.
   `already_sent: false` solo per gli eventi che SMTrading non inviera' mai (Telegram
   disattivato in quel momento, evento vecchio scartato, errore) e per quelli che non
   notifica da se'.

#### Notifiche Telegram

SMTrading invia da se', senza Paperclip: 🔴 critico (kill switch attivato, liquidazione,
perdita giornaliera, ordine sconosciuto al broker), 🟠 avviso (ordine rifiutato, kill
switch disattivato, margine, problemi del broker, differenze di riconciliazione), 🟢 ordine
eseguito. Dalle 23:00 alle 07:00 solo i critici arrivano (senza suono); il resto e' nel
riepilogo delle 07:00. I messaggi del Notifier (`send_telegram`) di notte partono subito,
senza suono: non finiscono nel riepilogo delle 07:00. Riepiloghi automatici alle 18:00 e il venerdi' alle 18:30 con la
classifica dei portafogli. Configurazione e interruzioni: README, «Notifiche Telegram».

Limiti di `send_telegram`:

- serve il permesso `notify` dell'agente (si concede dalla scheda dell'agente o con
  `python -m smtrading.cli agent notify NOME on`); senza: `FORBIDDEN`;
- la lunghezza e' contata in unita' UTF-16 (un'emoji vale 2) e comprende il prefisso del
  livello: massimo 4096; il testo (senza spazi iniziali e finali, caratteri di controllo
  tolti) vuoto o troppo lungo da' `INVALID_ORDER` (`details.field`);
- Telegram non configurato o disattivato: `PROVIDER_UNAVAILABLE`;
- notifiche in pausa: il messaggio e' accettato e resta in coda (`status: "paused"`),
  partira' alla ripresa; altrimenti `status: "pending"` e risponde `{outbox_id, status}`.

#### Prompt suggerito per il Notifier

Da incollare nelle istruzioni dell'agente Notifier in Paperclip (permesso `notify`,
accesso `read` ai portafogli):

```text
Sei il Notifier di SMTrading. Lavori solo su richiesta, senza polling: ti attivi quando un
altro agente ti assegna un task o ti menziona dopo aver registrato una decisione con
log_decision.

Per ogni richiesta:
1. Leggi get_activity_feed a partire dal tuo ultimo cursore (after_id) e get_decisions per
   le decisioni recenti; deduplica per id e aggiorna il cursore.
2. Non ripetere gli elementi con already_sent: true: SMTrading li invia (o li inviera')
   da solo.
3. Scrivi messaggi brevi in italiano: al massimo 10 righe, testo semplice senza markup,
   numeri con la virgola decimale. Raggruppa piu' decisioni in un solo messaggio.
4. Invia con send_telegram. Usa level=critical solo per rischi reali, warning per avvisi
   che richiedono attenzione, info per il resto.
5. I riepiloghi delle 18:00 e del venerdi' alle 18:30 li invia SMTrading da solo: se vuoi
   puoi aggiungere dopo un breve commento alle decisioni del giorno, mai una copia del
   riepilogo.
6. Non inviare mai token, ID interni o dati personali.
```

### Polling degli alert

1. Prima chiamata senza `since`/`after_id`: le notifiche piu' recenti (dalla piu' recente) e
   `next_after_id` = id della piu' recente.
2. Chiamate successive con `after_id = next_after_id`: solo le notifiche create dopo, in
   ordine crescente (`created_at`, `id`), e un nuovo `next_after_id` (l'ultimo id ricevuto,
   o lo stesso cursore se non c'e' nulla di nuovo).
3. Se una pagina contiene `limit` notifiche, richiamare subito: potrebbero essercene altre.

### Indicatori

`get_indicators` restituisce `specs: [{key, name, params}]` e i valori sotto `key`: il nome
dell'indicatore, oppure `nome_<parametri>` (es. `sma_20`, `sma_50`) quando lo stesso
indicatore e' richiesto piu' volte. I periodi sono interi tra 1 e 1000. Forme accettate e
barre di riscaldamento: vedi «Argomenti tolleranti».

### Formato dei numeri

I Decimal sono stringhe in notazione decimale semplice, senza esponente e senza zeri finali
(`"0"`, `"5"`, `"0.0000001"`, `"99950.5"`). `get_performance` restituisce al massimo 500
punti: per i periodi da `1m` in su solo i punti di apertura giornaliera (`day_open`); le
statistiche sono calcolate su tutti gli snapshot del periodo.

## 5. Errori

Un errore e' restituito con `isError: true` e un testo JSON
`{"code": "...", "message": "...", "details": {...}}`. Codici:

- `INSUFFICIENT_BUYING_POWER`: potere d'acquisto insufficiente.
- `MARKET_CLOSED_QUEUED`: codice riservato, oggi non restituito. A mercato chiuso un ordine
  a mercato **non** e' un errore: `place_order` risponde con l'ordine in stato `queued`, che
  parte all'apertura (gli ordini limit/stop restano `pending`).
- `SYMBOL_NOT_ALLOWED`: simbolo non consentito dal profilo di rischio.
- `SYMBOL_NOT_FOUND`: simbolo sconosciuto.
- `KILL_SWITCH_ACTIVE`: kill switch globale attivo.
- `TRADING_HALTED`: blocco aperture attivo (dal CEO o dall'admin): sono permessi solo ordini che riducono o chiudono; il motivo e' nel messaggio, `get_trading_halt` dice chi e da quando.
- `REDUCE_ONLY`: il portafoglio accetta solo ordini che riducono le posizioni.
- `PORTFOLIO_LOCKED`: portafoglio bloccato.
- `PORTFOLIO_ARCHIVED`: portafoglio archiviato (sola lettura); un agente vede invece `NOT_FOUND`.
- `STALE_QUOTE`: quotazione troppo vecchia.
- `RISK_LIMIT_EXCEEDED`: limite di rischio superato.
- `SHORT_NOT_ALLOWED`: vendita allo scoperto non consentita.
- `DUPLICATE_PROPOSAL`: ingresso di un agente (`place_order` o `place_bracket_order`, non reduce-only) con `client_order_id` = id di proposta `PROP-<codice>-<AAAAMMGG>-<HHMM>-<n>` (anche con `-v2`, `-r1`…) mentre nello stesso portafoglio un altro ingresso della stessa proposta, dello stesso lato e delle ultime 24 ore, e' aperto (`pending`, `queued`, `triggered`, `partially_filled`…), eseguito, o annullato/scaduto dopo un'esecuzione parziale. Nulla viene salvato; `details`: `proposal`, `client_order_id`, `order_id`, `status`, `filled_qty`. Una nuova versione (`-v2`) o un reinvio (`-r1`) passa solo dopo che il vecchio ingresso e' stato annullato, rifiutato o e' scaduto senza esecuzione. Non si applica alle uscite, alle chiusure, alle gambe OCO, agli ordini dell'admin; il reinvio dello stesso `client_order_id` resta idempotente. Mai riprovare: controllare con `list_orders`.
- `INVALID_ORDER`: argomenti non validi, compresi argomenti mancanti o del tipo sbagliato (il campo e' in `details.field`, un esempio corretto in `details.example` e nel messaggio).
- `NOT_FOUND`: risorsa inesistente.
- `FORBIDDEN`: token non valido, portafoglio non assegnato, permesso insufficiente (`notify`, `halt`: `details.needed`) o strumento fuori dal ruolo dell'agente (`details.tool`, `details.role`).
- `RATE_LIMITED`: troppe richieste.
- `PROVIDER_UNAVAILABLE`: dati di mercato non disponibili, oppure ordine rifiutato dal broker
  (`reject_code`, con il messaggio del broker o `"rejected by the broker"`).
- `LIVE_NOT_ARMED`: portafoglio reale con il denaro reale non attivo (collegamento
  disattivato o sospeso, anche tra il controllo e l'invio): l'ordine non e' stato inviato.
- `LIVE_DRY_RUN`: ordine fermato dalla prova a secco, non inviato al broker. Solo con
  `mcp_hide_mode` spento: con la modalita' nascosta (default) l'agente vede un normale
  rifiuto del broker (`PROVIDER_UNAVAILABLE`, `"rejected by the broker"`).
- `LIVE_CASH_LIMIT`: acquisto su un portafoglio reale oltre il tetto di liquidita': stima +
  commissioni + margine del 2% devono stare entro la liquidita' del portafoglio e quella
  disponibile al broker (convertita nella valuta del portafoglio), meno gli acquisti aperti.
- `INTERNAL`: errore interno inatteso. Non fa parte dei codici della spec: il messaggio e'
  sempre generico (`"internal error"`), il dettaglio e' solo nei log del server e la chiamata
  e' registrata nell'audit con esito `INTERNAL`. Ripetere piu' tardi o segnalarlo.

Altri codici del ledger (`INSUFFICIENT_FUNDS`, `INVALID_AMOUNT`, ...) riguardano operazioni
non esposte agli agenti.
