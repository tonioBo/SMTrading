# Controllo agenti, Paperclip e MCP — 04/12/2026

Controllo fatto sui dati veri di produzione (sola lettura: nessun ordine, nessuna scrittura in
Paperclip, nessuna scrittura nel database, nessuna pubblicazione di istruzioni). Orari in UTC
salvo dove scritto «ora di Roma». Finestra: ultime 72 ore (dal 01/12 09:00 al 04/12 09:00 UTC)
per le routine, ultimi 7 giorni per le chiamate MCP.

## In breve

| # | Cosa | Esito |
|---|------|-------|
| 1 | Strumenti di ogni agente in Paperclip contro i ruoli di SMTrading | **KO** News Analyst: 5 strumenti del ruolo mai abilitati; corretto il codice |
| 1 | Impronta del catalogo, salute dei collegamenti, stato sessioni | OK |
| 2 | Routine nelle ultime 72 ore | OK: 102 su 102 partite, tutte con un giro riuscito |
| 2 | Decisioni registrate dai giri | OK, con una mancanza di contenuto (Risk Manager, sotto) |
| 3 | Istruzioni: repo = database = AGENTS.md esportati = file letti da Paperclip | OK |
| 4 | Errori MCP, lentezze, strumenti mai usati, risposte | OK con osservazioni; **KO** contesto del Risk Manager mai preso |
| 5 | «paperclip spend 19.08$» fermo | OK, il dato è giusto; **KO** avvisi di budget spenti (nessun budget impostato) |
| 6 | Indirizzi interni | OK; **KO** un test di main falliva (mock dell'indirizzo sbagliato); test nuovo che li fissa |

## 1. Strumenti degli agenti in Paperclip

**Controllato.** Per ognuno dei 9 agenti: i profili strumenti in vigore
(`/tools/profiles/effective/agents/{id}`), il catalogo di ogni collegamento
(`/tool-connections/{conn}/catalog`), le regole di isolamento (`/tools/policies`), confrontati con
`ROLE_TOOLS` (`backend/src/smtrading/mcp/roles.py`).

**Evidenza.**

- 8 agenti su 9: tutti gli strumenti del ruolo sono nel catalogo e abilitati nel profilo in uso.
- **News Analyst: KO.** Ha due profili verso SMTrading:
  - «api:8000/mcp for the organization (3)», sul collegamento `9b205eb5` (chiamato «Market
    Analyst», ultimo uso 14/11), **chiuso per lui** dalla regola «Isolate News Analyst
    SMTrading»;
  - «api:8000/mcp for the organization (4)», sul collegamento `1cb62fbf` («News Analyst», usato
    oggi alle 07:30), con **5 strumenti in attesa mai decisi**: `get_news_world`,
    `get_sentiment`, `get_news_history`, `get_events_history`, `get_sentiment_history`.

  L'allineamento automatico (`paperclip/tool_sync.py`) sceglieva un solo profilo: quello con
  «smtrading» nel nome, altrimenti il primo. Nessun nome contiene «smtrading», quindi prendeva il
  primo, cioè quello chiuso: lo allineava e scriveva «nessuno strumento mancante» (stato
  `tools_missing: {}` del 04/12 07:49). Prova d'uso: nei 7 giorni il News Analyst non ha mai
  chiamato `get_news_world` né `get_sentiment`, che le sue istruzioni elencano dal 02/12.
  Ricostruito sui dati veri con il codice nuovo: News Analyst → profilo `a387bcb8` con i 5
  strumenti mancanti; gli altri 8 agenti → stesso profilo di prima, niente manca.
- Impronta del catalogo: salvata `c42116f6…` (04/12 07:49) = quella calcolata ora nel worker. OK.
- Collegamenti: i 10 collegamenti a `http://api:8000/mcp` sono «ok»; nessun errore in
  `paperclip_connections`. Il catalogo del collegamento del News Analyst risulta riletto l'ultima
  volta il 20/11 (gli altri oggi alle 07:49): stessa causa.
- Sessioni: nessun cambio in corso, nessun agente in attesa o abbandonato; i giri di oggi
  partono con sessione nuova (`freshSession: true`).

**Osservazioni (non bloccanti).**

- Tutti e 9 gli agenti hanno anche un profilo verso un altro server, `mcp.smbistrot.com/mcp`
  (23 strumenti di un'altra attività: prenotazioni, ticket, «proposta_crea»…), mai usato dal
  11/10. Non c'entra con il trading e alcuni strumenti scrivono.
- I cataloghi tengono ancora le voci tolte dai ruoli il 02/12 (es. `place_order` per il Market
  Analyst), abilitate nei profili. SMTrading le rifiuta comunque (FORBIDDEN, 0 casi in 7 giorni):
  è solo rumore nell'elenco che l'agente vede.

**Correzione (commit su questo ramo).**

- `tool_sync`: allinea **ogni** profilo dell'agente legato a un collegamento il cui indirizzo è
  l'MCP di SMTrading (`SMT_PAPERCLIP_MCP_URL`, di base `http://api:8000/mcp`), tolti i collegamenti
  chiusi a quell'agente da una regola «block». Se collegamenti o regole non si leggono, resta la
  scelta di prima.
- `sessions`: **controllo ogni ora** senza cambi in corso, solo letture se tutto è a posto. A un
  agente a cui manca uno strumento del ruolo: rilettura del catalogo, abilitazione degli
  strumenti del ruolo, nuova sessione (se non sta lavorando) e avviso Telegram «Strumenti degli
  agenti riallineati in Paperclip». Quello che non si riesce ad abilitare va in «Salute del
  sistema» con un solo avviso finché l'elenco non cambia. È la sorveglianza che è mancata: un
  difetto così si vede entro un'ora, non dopo un giorno.
- Test: `tests/integration/test_paperclip_tool_sync.py` (profilo chiuso + profilo in uso con nomi
  come in produzione; controllo orario che riallinea; avviso una volta sola).

## 2. Routine e giri delle ultime 72 ore

**Controllato.** Le 16 routine attive (`/routines`), gli orari attesi calcolati dalle loro
espressioni cron (ora di Roma), le esecuzioni (`/issues?originKind=routine_execution`), i giri
(`/heartbeat-runs`), e per ogni giro le chiamate MCP e le decisioni nel database SMTrading.

**Evidenza.** 105 orari attesi; 3 sono di prima della creazione dei due briefing del Market
Analyst (creati il 03/12 07:34 ora di Roma), quindi non contano. **102 su 102 partiti in orario**,
ognuno con almeno un giro riuscito (un solo giro annullato: una ripartenza a mano del briefing del
03/12, `continuation_task_ownership_changed`, il giro programmato era già andato bene).

| Routine | Giri | Con decisione | Con chiamate MCP |
|---|---|---|---|
| Briefing del mattino 08:45 (MA) | 2 | 2 | 2 |
| Briefing apertura USA 15:15 (MA) | 1 | 1 | 1 |
| Ciclo del mattino 09:05 (PM) | 3 | 3 | 3 |
| Ciclo apertura USA 15:35 (PM) | 3 | 3 | 3 |
| Pre-chiusura UE 17:05 (PM) | 3 | 3 | 3 |
| Pre-chiusura USA 21:05 (PM) | 3 | 3 | 3 |
| Chiusura USA 22:15 (PM) | 3 | 2 | 3 |
| Sentinella portafogli oraria (PM) | 30 | 1 | 30 |
| Sentinella rischio oraria (RM) | 27 | 1 | 27 |
| Revisione strategie 18:30 (Quant) | 3 | 3 | 3 |
| Scansione pre-mercato 08:30 (NA) | 3 | 0 | 3 |
| Scansione notizie ogni 2 ore (NA) | 21 | 0 | 21 |

Le mancanze di decisione sono attese: il ciclo serale senza segnali chiude senza decisione; le
sentinelle e il News Analyst registrano solo i fatti (le istruzioni del News Analyst: solo notizie
materiali urgenti). Revisione settimanale (CEO) e richiesta d'audit (Performance Auditor) sono il
venerdì alle 17:00 e 16:00: ultimo giro il 27/11, il prossimo oggi. Weekend crypto: ultimo giro
domenica 29/11, come previsto.

**KO di contenuto — Risk Manager, §C24 «Contesto a ogni proposta».** Dal 03/12 (istruzioni v23)
il passo 5-bis chiede a ogni proposta `get_forecast`, `get_bracket_odds` (con `cost_bp` da
`get_target_cost_check`) e `get_regime`. In 3 giorni il Risk Manager ha dato 16 approvazioni e 2
veti ma **non ha mai chiamato** questi strumenti (le sue chiamate: `get_risk_limits` 125,
`get_positions` 92, `list_orders` 50, …). L'approvazione del 03/12 21:08 (AAPL, PROP-MOD) ha nei
dettagli regole, peso e stop, nessun contesto. Gli strumenti sono nel suo profilo e rispondono
(vedi §4): è l'agente che salta il passo.

## 3. Istruzioni degli agenti

**Controllato.** Per ognuno degli 11 documenti (`docs/paperclip-agents/*.md` di main, riconosciuti
come in `publish_docs.py`): testo della versione corrente nel database (`agent_docs`,
`agent_doc_versions`); i 9 `AGENTS.md` e `APPENDICE.md` in `/agent-instructions` del container
api contro quello che l'esportazione produrrebbe ora; gli stessi file come li vede il container
Paperclip (`/smtrading-instructions`, impronta sha256) e il percorso configurato per ogni agente.

**Evidenza.** 11 su 11 uguali (versioni del 03/12 e 04/12 07:33); 9 su 9 `AGENTS.md` e
`APPENDICE.md` uguali; impronte uguali tra api e Paperclip; ogni agente punta a
`/smtrading-instructions/<ruolo>/AGENTS.md` in modalità esterna. **OK.**

## 4. MCP

**Errori in 7 giorni.** 3.534 chiamate, 28 errori (0,8%): 25 `INVALID_ORDER`, 2
`PROVIDER_UNAVAILABLE` (indicatori di SIE.DE e ALV.DE il 01/12), 1 `RISK_LIMIT_EXCEEDED` (backtest
troppo grande del Quant, 27/11).

- `get_indicators` (12), `list_orders` (4), `get_quote` (1): forme degli argomenti scritte male
  dagli agenti (`period` fuori da `params`, `status` come elenco, `symbol` al posto di
  `symbols`), tutte entro il 02/12 sera; con la tolleranza degli argomenti oggi le stesse
  chiamate rispondono (rifatte una per una: OK). Due chiamate del PM con argomenti vuoti `{}`
  (02/12 17:46, 03/12 19:34).
- `place_bracket_order` (4) e `close_position` (2): rifiuti di ordini del 02-03/12 (esercitazione
  TSLA e AAPL); fuori da quest'area.
- Il registro salva solo il codice, non il messaggio: per un `INVALID_ORDER` non si sa quale
  campo. Proposta: salvare anche il messaggio (serve una colonna nuova).

**Lentezze (p95 in 7 giorni).** `get_macro` 27,6 s (BCE che risponde 503 e riprova),
`get_news_world` 6,7 s (GDELT lento, lo dice nella risposta), `get_news` 4,6 s,
`get_earnings_calendar` 2,7 s. Il resto sotto il secondo.

**Strumenti mai chiamati da quando esistono.** `get_bracket_odds`, `get_market_link`,
`get_short_check`, `get_target_cost_check`, `get_decision_costs`, `get_price_history`,
`get_ticks` e i 4 storici nuovi (`get_news_history`, `get_macro_history`,
`get_sentiment_history`, `get_events_history`, in linea da stamattina: pochi giri finora).
`get_forecast` solo 2 volte (Market Analyst, 03/12). Per il Risk Manager è il KO del §2; per il
News Analyst la causa è il §1.

**Ogni strumento in sola lettura chiamato una volta** (nel container api, sessione del database
in sola lettura, registro spento, con il ruolo che ha lo strumento): 54 chiamate, 52 risposte
sensate. Le due «errate» sono errori giusti con esempio corretto: `get_earnings_calendar` senza
date, `get_economic_calendar` oltre la settimana in corso. Gli strumenti del Sestante
(`get_forecast`, `get_bracket_odds`, `get_regime`, `get_market_link`, `get_short_check`,
`get_trend_status`) rispondono in 0,1-1,6 s: VPN accesa. Nessun ordine, nessuna scrittura (alcuni
strumenti provano ad aggiornare la salute delle fonti dati: bloccato dalla sessione in sola
lettura, la risposta all'agente non cambia).

**Descrizioni contro comportamento.** Coerenti. Una trappola: `get_price_history` con `limit`
restituisce le barre **più vecchie** della finestra (è scritto: «oldest first, at most `limit`
rows»), mentre `get_bars` con `limit` restituisce le **ultime**. Con i valori di base (365 giorni,
1000 righe) non si nota; con `limit: 20` un agente riceve dicembre 2025. Da decidere se allinearlo
a `get_bars`.

## 5. Costi e budget

**«paperclip spend 19.08$» fermo dal 03/12: il dato è giusto.** È la spesa del mese fatturata a
consumo: la somma di `spentMonthlyCents` dei 9 agenti in Paperclip = 1.908 centesimi =
`company_spent_cents` del lettore = `api_usd` del solo 01/12 in `agent_cost_days`. Dal 01/12 i giri
passano dal connettore «My Claude subscription» (`billingType: subscription_included`): Paperclip
non li conta nella spesa. Il valore nominale dei giri in abbonamento c'è ed è letto (25,69 $ il
02/12, 43,43 $ il 03/12, `subscription_usd`), ma non è spesa.

**KO: gli avvisi di budget sono spenti.** Il budget dell'azienda in Paperclip è 0 e nelle
impostazioni Paperclip del portale non c'è un budget mensile: `resolve_budget` dà «nessun budget»,
quindi nessun avviso, nemmeno se i giri tornassero a consumo (per esempio se l'abbonamento cade e
Paperclip usa la chiave API). Ultimi avvisi mandati: 30/11 (80% di 200 $) e 02/12 (proiezione
oltre 29,66 $). Il meccanismo funziona (ricalcolato ora nel worker: spesa 19,08 $, ritmo 0 $ al
giorno, proiezione 19,08 $); manca solo il budget.

## 6. Indirizzi interni

**Controllato.** Ogni indirizzo che il backend chiama su se stesso, su Paperclip e sul Sestante.

- SMTrading: `http://api:8000/health` (sessioni, worker, regole automatiche, impostazioni) e
  `http://api:8000/mcp` (i collegamenti di Paperclip): rotte vere dell'API, servizio «api» porta
  8000. OK.
- Paperclip: le 19 rotte usate dai client (15 letture, 4 scritture). Le letture chiamate ora: 200
  con JSON (una rotta inventata dà 404, quindi il 200 vale). Le scritture viste funzionare dai loro
  effetti: catalogo riletto oggi alle 07:49, profili decisi il 03/12, sessioni nuove nei giri di
  oggi, 19 task aperti dalla sveglia in giornata (tutti «woken», l'ultimo il 03/12 20:31).
- Sestante: `/api/serie` (gli strumenti rispondono), `/api/dati/smtrading` (invio notturno «ok» ogni
  notte fino al 04/12), `/api/smtrading/guida.md` e `/posta.md` (200).

**KO trovato.** `test_api_ready_probe` (`tests/integration/test_paperclip_tool_sync.py`) falliva su
main: dopo la correzione del 04/12 la sonda chiama `/health`, il test simulava ancora
`/api/health`. Corretto: usa l'indirizzo della sonda.

**Test nuovo** `tests/unit/test_internal_urls.py`: gli indirizzi verso l'API sono rotte di
`create_app()` sul servizio e porta del compose; ogni percorso che i client Paperclip mandano è
nell'elenco delle rotte verificate oggi su Paperclip (e ogni metodo dei client è provato); le
impostazioni del Sestante da env e da «Indirizzo di Sestante» coincidono.

## Azioni in produzione (da fare da chi può scrivere)

1. **Mettere in linea questo ramo ad agenti fermi** (worker compreso). Al primo giro del lettore
   il controllo orario abilita al News Analyst i 5 strumenti mancanti nel profilo
   «api:8000/mcp for the organization (4)», gli fa ripartire la sessione e manda l'avviso. In
   alternativa, a mano in Paperclip, nello stesso profilo: decidere «allow» per `get_news_world`,
   `get_sentiment`, `get_news_history`, `get_events_history`, `get_sentiment_history`, poi
   azzerare la sessione del News Analyst.
2. **Risk Manager, contesto §C24 mai preso**: decidere come farglielo fare (istruzioni più
   esplicite nel passo 5-bis, o un controllo che lo richiami); le istruzioni vanno pubblicate.
3. **Budget**: impostare un budget mensile (portale, impostazioni Paperclip, o budget dell'azienda
   in Paperclip) perché gli avvisi tornino attivi; decisione di Matteo.
4. **Pulizia Paperclip (facoltativa, decisione di Matteo)**: togliere ai 9 agenti il profilo verso
   `mcp.smbistrot.com/mcp`; togliere al News Analyst il collegamento `9b205eb5` («Market Analyst»,
   chiuso per lui); togliere dai profili le voci non più del ruolo.
