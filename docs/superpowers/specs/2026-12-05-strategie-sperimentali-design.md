# Strategie sperimentali: lo Sperimentatore, il Laboratorio e il codice Python in gabbia

Data: 05/12/2026 · Decisioni di Matteo nella sessione serale del 05/12 · Stato: proposta da approvare

## 1. Perché

Fino al 05/12 i tipi di strategia sono scritti nel codice di SMTrading (16 dal 05/12 sera, vedi
`backend/src/smtrading/backtest/strategy_types.py`): un tipo nuovo esiste solo se lo programmiamo noi.
Matteo vuole che **i tipi crescano da soli**: un agente inventa strategie nuove scrivendo codice, le prova su
tutto lo storico che SMTrading possiede, e quelle che funzionano davvero diventano disponibili a tutti i
portafogli. L'obiettivo di fondo è dare agli agenti più occasioni buone per gli obiettivi (oggi «Mensile +5%»
è molto indietro) senza abbassare i criteri.

## 2. Obiettivi, non obiettivi, anti-obiettivi

**Obiettivi**
- Un nuovo agente Paperclip, lo **Sperimentatore**, scrive strategie in **Python vero** (pandas/numpy).
- Il codice gira **solo in una gabbia** separata da SMTrading: niente rete, niente database, niente chiavi,
  niente ordini; limiti di tempo, memoria e processi.
- Il codice può usare **tutto lo storico del database** (vedi §5), anche **più titoli insieme** (coppie,
  rotazione, classifiche a più fattori).
- Ogni strategia nata così è **sperimentale**: opera solo nel nuovo portafoglio **Laboratorio** (20.000,
  mai collegato a un conto reale, fuori dai totali).
- Dopo un periodo di prova con criteri fissi misurati da SMTrading, il **CEO** la promuove a strategia
  approvata con il marchio **«new»**, utilizzabile in tutti i portafogli.

**Non obiettivi (ora)**
- Short e derivati: le strategie restano solo long, come i 16 tipi.
- Esecuzione dentro la giornata guidata dal codice: il segnale si calcola alla chiusura giornaliera ed esegue
  all'apertura successiva (barre al minuto e tick si possono **leggere** come dati, vedi §5).
- Misure live senza storico (es. Sestante oggi) dentro le regole: non si possono provare sul passato.
- Formule a mattoncini: scartate da Matteo a favore del Python.

**Anti-obiettivi (sarebbe un fallimento anche se funziona)**
- Un codice dell'agente che può toccare database, ordini, chiavi, rete o altri processi di SMTrading.
- Una strategia che «guarda avanti» (usa dati successivi al giorno del segnale) che arriva al Laboratorio.
- Il Laboratorio che pesa sui totali, sull'obiettivo della campagna o sul conto reale.
- Lo Sperimentatore che consuma il limite d'uso a scapito degli agenti della campagna.

## 3. Approcci considerati

1. **Linguaggio di formule nostro** (lettore senza esecuzione di codice): sicuro e leggibile, ma meno libero;
   proposto, **scartato da Matteo** («codice Python mi piaceva»).
2. **Regole in JSON**: scomodo per un agente, illeggibile nella pagina Segnali. Scartato.
3. **Python vero in una gabbia** — **scelto**. La libertà di Python (e più titoli insieme) con il rischio
   chiuso in un contenitore isolato che riceve dati e restituisce solo segnali.

Altre scelte di Matteo nella sessione:
- chi opera il Laboratorio: **lo Sperimentatore** (non il PM, non SMTrading da solo); RM ed ES come sempre;
- chi promuove a «new»: **il CEO**, con **criteri fissi** misurati da SMTrading (§8).

## 4. Le parti e come si parlano

```
Sperimentatore (Paperclip) ──MCP──> SMTrading api ──coda──> worker ──file──> gabbia «laboratorio»
                                         ▲                                        │ (rete: nessuna)
                                         └──────── risultati (segnali, errori) ◄──┘
```

### 4.1 La gabbia (`laboratorio`, nuovo servizio Docker)

- Immagine propria con Python, pandas, numpy (versioni fissate) e una piccola libreria `smt_lab` con gli
  stessi indicatori di SMTrading (copia di `marketdata/indicators.py` in float) per comodità dell'agente.
- `network_mode: none`; filesystem in sola lettura tranne una cartella di lavoro temporanea per esecuzione;
  utente senza privilegi; nessun volume di SMTrading tranne la **cartella dei lavori** condivisa con il
  worker (`lab_jobs`); nessuna variabile d'ambiente con segreti.
- Un processo di servizio legge i lavori dalla cartella, esegue ogni lavoro in un **sottoprocesso** con
  limiti (`RLIMIT_CPU`, `RLIMIT_AS`, `RLIMIT_NPROC`, `RLIMIT_FSIZE`; tempo reale massimo), scrive il
  risultato, cancella i file temporanei. Un lavoro che supera i limiti o va in errore termina «fallito» con
  il messaggio (traccia Python troncata) per l'agente.
- Il worker non esegue mai il codice: prepara i dati, scrive il lavoro, legge il risultato.

### 4.2 Il contratto del codice

Lo Sperimentatore consegna un file Python con una funzione:

```python
def signals(data) -> dict[str, list[str]]:
    """data: i dati richiesti dalla strategia (§5), fino al giorno D compreso.
    Ritorna, per ogni simbolo dell'universo, «buy» / «sell» / «hold» per ogni giorno di borsa."""
```

e una **dichiarazione** (campi in `log_decision`/strumento MCP):
- `universe`: i simboli (uno o più; più titoli = una sola strategia che li tratta insieme);
- `data`: quali insiemi di dati usa (barre 1d obbligatorie; facoltativi: 1m, tick, notizie, macro, sentiment,
  previsioni, eventi), con le serie richieste (es. le serie macro per nome);
- `warmup`: giorni di storico che servono prima del primo segnale;
- `description`: in italiano semplice, cosa fa (per la pagina Segnali e per il CEO).

Semantica identica ai 16 tipi: segnale alla chiusura del giorno D, esecuzione all'apertura successiva con
slippage e commissioni del portafoglio, solo long, una posizione per (strategia, simbolo), `buy` con
posizione aperta e `sell` senza posizione ignorati. Il capitale si divide come nel simulatore di oggi.

### 4.3 La prova anti-«sbirciata del futuro» (obbligatoria)

Per ogni esecuzione di prova SMTrading fa girare `signals` sui dati completi e su **N tagli** (dati fino al
giorno D_k, con D_k scelti a caso e in modo riproducibile nel periodo, almeno 12 e almeno uno per anno).
Il segnale di ogni giorno ≤ D_k deve essere **identico** nei due casi; altrimenti la strategia è respinta
con il primo giorno e simbolo in cui differisce. Il codice è eseguito anche due volte sugli stessi dati:
risultati diversi = non deterministico = respinto.

### 4.4 Simulazione e metriche

I segnali tornano al worker, che li passa al **simulatore di sempre** (`backtest/engine.py` per un simbolo,
`backtest/portfolio.py` per più simboli) come se fossero quelli di un tipo: stesse metriche, stessi costi,
stesso confronto con `buy_and_hold`. Così una sperimentale si confronta alla pari con i 16 tipi. Walk-forward
(`run_walk_forward`) supportato allo stesso modo: il codice non ha parametri da ottimizzare da SMTrading
(se l'agente vuole varianti, le scrive come strategie distinte, che contano come tentativi — §7).

## 5. I dati a disposizione

Nella gabbia, per gli insiemi dichiarati, SMTrading consegna file Parquet tagliati al periodo richiesto e
all'universo:

| Insieme | Fonte nel database (05/12) | Note |
|---|---|---|
| Barre giornaliere | `bars_1d`: 4.890 titoli, dal 1986 al 04/12/2026 | sempre |
| Barre al minuto | `bars_1m`: ~205 milioni di righe, dal 12/2021 | solo per calcolare misure giornaliere (es. volatilità del giorno); il segnale resta giornaliero |
| Tick | `price_ticks`: ~5,5 milioni | come sopra |
| Notizie | `news_items`: ~3.000, da 04/2026 | titolo, fonte, simboli, data; niente testo integrale se non salvato |
| Macro | `macro_observations`: ~91.000 osservazioni | per serie |
| Sentiment | `sentiment_points` | storico corto |
| Mercati di previsione | `prediction_quotes`: ~3.500 | |
| Eventi in calendario | `calendar_events`: ~300 | |
| Anagrafica | `instruments` | classe, mercato, valuta, lotto |

Ogni dato porta la **data in cui era noto** (non solo quella a cui si riferisce) quando il database la
conserva: la prova del §4.3 la rispetta tagliando su quella. Dove non c'è (es. revisioni macro), si usa la
data di pubblicazione disponibile e la documentazione per l'agente lo dice.

Dimensioni: per una prova la gabbia riceve al massimo **X** (al builder: un tetto in MB/righe tale da stare
sotto ~2 GB di memoria nella gabbia); oltre, la richiesta è rifiutata con il motivo, perché l'agente restringa
universo, periodo o insiemi.

Gli **strumenti MCP** (78 al 05/12) restano per lo Sperimentatore la fonte delle **idee e del contesto** (come
per gli altri agenti: catalogo, screen, notizie, macro, Sestante, ricerche del Quant). Dentro il codice entra
solo ciò che ha storico nel database.

## 6. Il portafoglio Laboratorio

- Nome «Laboratorio», codice `LAB`, **20.000 EUR**, broker simulato di SMTrading, **mai** collegato a un
  conto reale (collegamento rifiutato da SMTrading per questo portafoglio), `in_totals = false` (fuori dai
  totali, dalla classifica e dall'obiettivo della campagna), profilo di rischio **Moderato** (decisione mia:
  quello intermedio, perché misura la strategia senza amplificarla; cambiabile da Matteo).
- **Solo strategie sperimentali**: SMTrading rifiuta, sul Laboratorio, proposte/ordini con un riferimento di
  strategia non sperimentale, e rifiuta le sperimentali su ogni altro portafoglio finché non sono «new».
- Visibile nel portale come gli altri portafogli, con il marchio «Laboratorio».

## 7. Ciclo di vita di una strategia sperimentale

Stati (nuovo campo di stato sulle strategie, oltre a quelli di oggi): **in prova sullo storico → respinta |
sperimentale (in Laboratorio) → new | ritirata**.

1. **Scrittura e prova** — lo Sperimentatore invia il codice con `run_lab_backtest` (nuovo strumento MCP,
   stessa coda dei backtest): SMTrading fa la prova del §4.3, poi la simulazione; risultato in `get_backtest`
   (metriche, confronto con `buy_and_hold`, errori del codice). Walk-forward con `run_walk_forward` sul
   codice.
2. **Proposta al CEO** — «APPROVA SPERIMENTALE · <ref>» con `backtest_id`, walk-forward e **numero di tentativi**
   dello Sperimentatore nel mese (ogni codice provato conta 1): il CEO applica i criteri d'approvazione di
   oggi più una **penalità per i tentativi** (al builder: soglia di Sharpe fuori campione che sale con il
   numero di tentativi; da scrivere nelle istruzioni del CEO). Regola decisa dal proprietario l'08/12: cresce col
   logaritmo dei tentativi N del mese, 0-9 → +0; 10-39 → +0,1; 40-159 → +0,2; 160-639 → +0,3; 640 e oltre → +0,4
   (+0,1 × parte intera di log₄(N / 2,5)), come lo Sharpe "sgonfiato" per prove multiple; prima era +0,1 ogni 10.
3. **Laboratorio** — approvata come `sperimentale`: il codice viene **congelato** (impronta SHA-256 del file;
   nessuna modifica: una versione nuova è una strategia nuova). Ogni sera dopo la chiusura (e prima del ciclo
   serale dello Sperimentatore) il worker ricalcola i segnali nella gabbia sui dati del giorno; lo
   Sperimentatore li legge con `get_active_signals` e propone gli ordini del Laboratorio (RM ed ES come sempre).
4. **Promozione a «new»** — SMTrading misura ogni giorno, per strategia, in Laboratorio (§8) e lo espone al
   CEO (in `get_decisions`/nuovo campo `lab_status`, al builder la forma). Quando tutti i criteri sono
   soddisfatti il CEO la promuove (`log_decision` `strategy` con `details.status: "new"`), con avviso su
   Telegram. Da lì vale come le altre approvate in tutti i portafogli (il PM le usa come i 16 tipi; la pagina
   Segnali e i gemelli le mostrano con il marchio «new»).
5. **Ritiro** — il CEO può ritirarla in ogni momento; una sperimentale che dopo 60 giorni di borsa non ha
   soddisfatto i criteri è segnalata al CEO per il ritiro (decide lui).

## 8. Criteri di promozione (fissi, misurati da SMTrading)

Tutti insieme, sulle operazioni della strategia nel Laboratorio:
- almeno **20 giorni di borsa** dall'approvazione sperimentale;
- almeno **10 operazioni chiuse**;
- risultato **netto positivo** dopo commissioni e slippage;
- **perdita massima dal picco** entro il limite del profilo del Laboratorio;
- risultato dal vivo **non troppo peggiore del backtest**: rendimento medio per operazione dal vivo non sotto
  la metà di quello del backtest fuori campione (al builder: con meno di 10 operazioni non si giudica).

## 9. Lo Sperimentatore (agente)

- Nuovo agente Paperclip «Sperimentatore» (ruolo `experimenter` in `mcp/roles.py`), istruzioni
  `docs/paperclip-agents/11-sperimentatore.md` (stesso stile e regole comuni degli altri, con le regole
  dell'appendice che servono).
- Strumenti: lettura dati e ricerca come il Quant (bars, storico, notizie, macro, sentiment, previsioni,
  eventi, screen, catalogo, Sestante di sola lettura), `run_lab_backtest`, `run_walk_forward`, `get_backtest`,
  `get_research`, `log_decision`, `get_active_signals`, e gli strumenti di proposta d'ordine del PM **solo sul
  Laboratorio** (SMTrading lo fa rispettare per portafoglio).
- Routine: una ricerca al giorno (sera, dopo i segnali del Laboratorio) e i cicli del Laboratorio come il PM
  (09:05 e 15:35 per gli ingressi/uscite). **Per giro: al massimo 1 strategia nuova proposta e 10 prove**
  (stessa logica di consumo spalmato del Quant).
- Modello: come gli altri agenti (scelta di Matteo/Luca in Paperclip).

## 10. Portale

### 10.1 Area «Sperimentatore» (richiesta di Matteo, 05/12)

Una voce di menù propria, «Sperimentatore», con tutto il suo lavoro in un posto solo:
- **In prova**: le strategie scritte e provate di recente, con esito (respinta e perché: errore del codice,
  sbirciata del futuro con giorno e simbolo, criteri non raggiunti; oppure proposta al CEO), metriche e
  confronto con `buy_and_hold`;
- **In Laboratorio**: le sperimentali approvate, con descrizione, codice (sola lettura, impronta), segnali di
  oggi, posizioni e avanzamento dei criteri del §8 a barre («12/20 giorni · 6/10 operazioni · netto +2,1% ·
  drawdown 3%/8% · vivo vs backtest 0,8»);
- **Promosse «new»** e **ritirate**, con data e motivo;
- **Il portafoglio Laboratorio** (riassunto e link alla sua pagina);
- **Consumo**: tentativi del mese (che pesano sulla penalità del §7.2), prove per giro, stato della gabbia
  (attiva, lavori in coda, ultimo errore).

Sola lettura per gli utenti del portale; le decisioni restano a CEO e Sperimentatore.


- Pagina Segnali e strategie approvate: marchio «sperimentale» / «new», descrizione in italiano, link al codice
  (sola lettura, con impronta), e per le sperimentali lo stato dei criteri del §8 («12/20 giorni · 6/10
  operazioni · +2,1% · …»).
- Fiume dei flussi: nuovo nodo «Sperimentatore» e «Gabbia»; nuovo portafoglio Laboratorio (regola: la mappa
  resta vera).
- Salute del sistema: stato della gabbia (attiva, lavori in coda, ultimo errore).
- Roadmap aggiornata.

## 11. Vincoli

- Messa in linea ad agenti fermi; tutti i servizi ricreati (anche `backup`); nuovo servizio `laboratorio` nel
  compose e nel backup/ripristino della configurazione.
- Istruzioni degli agenti dentro i tetti di lunghezza esistenti (`test_agent_docs_appendix.py`): le regole
  lunghe vanno nell'appendice.
- Nessuna chiave nella gabbia; lo storico consegnato è in sola lettura e cancellato a fine lavoro.
- Il PC ha 2 interruzioni di corrente il 05/12: la gabbia riparte da sola (`restart: unless-stopped`) e i
  lavori a metà tornano in coda.

## 12. Lasciato al builder

- Forma esatta dei file di lavoro (Parquet/JSON), nomi delle tabelle e campi nuovi (stato delle strategie,
  codice congelato), migrazioni.
- Tetto dei dati per lavoro (§5) e limiti di CPU/memoria/tempo della gabbia, misurati su una prova reale.
- La forma di `lab_status` per il CEO e del riepilogo nel portale.
- La penalità esatta per i tentativi (§7.2), da proporre a Matteo con un esempio numerico prima di scriverla
  nelle istruzioni.
- L'ordine dei lavori nel piano (consiglio: gabbia + contratto + prova anti-sbirciata → simulazione →
  Laboratorio e regole per portafoglio → agente e istruzioni → portale).

## 13. Scelte fatte dopo la revisione (05/12, mie salvo dove indicato)

- **Fuori campione per il codice senza parametri** (mia): gli **ultimi 12 mesi** di dati sono nascosti alla
  gabbia in tutte le prove di sviluppo. Alla proposta al CEO, SMTrading esegue **una sola volta** la versione
  congelata sui 12 mesi nascosti: è il risultato fuori campione che usano la penalità del §7.2 e il confronto
  del §8. Una seconda esecuzione sullo stesso periodo richiede una strategia nuova (conta come tentativo).
  `run_walk_forward` sul codice resta disponibile come divisione in pezzi del periodo visibile, solo come
  informazione.
- **Universo fisso** (mia): una sperimentale/«new» vale solo sui simboli dichiarati; per altri simboli serve
  una strategia nuova provata su quelli.
- **Gabbia ferma o codice in errore di notte** (mia): niente nuovi ingressi da quella strategia quel giorno; le
  posizioni aperte restano con le loro protezioni (stop dell'ordine e Risk Manager); avviso su Telegram e
  nell'area Sperimentatore; dopo 2 giorni di borsa senza segnali il CEO decide se chiuderle.
- **Regola «solo sperimentali in LAB, sperimentali solo in LAB»** (mia): rigida sul Laboratorio (SMTrading
  rifiuta ordini di ingresso su LAB senza riferimento a una sperimentale nel `client_order_id` della proposta);
  sugli altri portafogli controllo alla proposta (il Risk Manager respinge proposte con riferimento a una
  sperimentale non «new», regola nelle sue istruzioni) più segnalazione a posteriori da `attribution`.
- **Capitale del Laboratorio** (mia): al massimo **5 sperimentali insieme**, **4.000 ciascuna** (20.000 / 5);
  le prove sullo storico usano 4.000 e il profilo Moderato, così storico e vivo si confrontano alla pari; nel
  simulatore a più titoli si disattivano gli stop fissi che il Laboratorio dal vivo non ha.
- **Perdita massima per la promozione** (mia): sul risultato della strategia sulla sua quota (4.000), dal picco,
  al massimo **10%**.
- **Durante la giornata** (mia): nessuna esecuzione della gabbia di giorno; i cicli 09:05 e 15:35 agiscono sui
  segnali della sera prima (`get_active_signals` per queste strategie dà il segnale della sera prima, senza
  «se chiudesse ora»). Il codice può dichiarare uno `stop_pct` facoltativo: diventa lo stop dell'ordine,
  provato identico nel simulatore.
- **«new» e conto reale** (decisione di Matteo, 05/12): una «new» si usa subito in tutti i portafogli **di
  prova**; sui portafogli collegati a un conto reale solo dopo **altri 20 giorni di borsa da «new» senza
  problemi** (nessuna notte senza segnali, nessun errore del codice, criteri del §8 ancora rispettati sui
  portafogli di prova), decisione del CEO con avviso su Telegram. Da quel momento la gabbia è nel percorso del
  denaro vero: sorveglianza dedicata nel giro dei 20 minuti e in Salute del sistema, avviso immediato se si
  ferma.
  **Aggiornato il 12/12/2026 23:20 e 23:40 (decisione di Matteo)**: `new_reale` del CEO è solo una richiesta. Sui conti
  reali la strategia entra solo col sì di Matteo nel portale (codice TOTP), fino a un importo massimo in euro che scrive
  lui; il sì cade se la strategia lascia `new_reale`. Regole in `2026-12-12-ricerca-notturna-design.md`.
