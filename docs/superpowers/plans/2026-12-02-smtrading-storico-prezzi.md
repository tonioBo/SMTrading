# Storico dei prezzi nel database: piano di lavoro

Progetto: `docs/superpowers/specs/2026-12-02-smtrading-storico-prezzi-design.md` (vincolante). Ramo `feat/storico-prezzi` da main
`aa2ca49`. Ogni compito: prima i test, poi il codice, poi un commit.

## Struttura

Un pacchetto nuovo, `backend/src/smtrading/storico/`:

| file | cosa |
| --- | --- |
| `models.py` | tabelle `price_ticks`, `bars_1m`, `bars_1d` (divise per periodo), `price_coverage`, `price_backfill`, `storico_sends` |
| `partitions.py` | nomi e SQL delle partizioni; `ensure_partitions(session, now)` crea quelle che mancano (mesi avanti) |
| `runtime.py` | lo stato di processo: `install(sessionmaker)` / `uninstall()`, `offer_quote(q)`, `offer_bars(...)`; senza `install` tutto è spento (test, CLI) |
| `writer.py` | `TickWriter` (prezzi) e `BarWriter` (candele): coda in memoria limitata, scrittura a blocchi ogni `FLUSH_S` |
| `store.py` | SQL: scrittura candele, copertura (intervalli completi per simbolo e periodo), lettura candele e prezzi |
| `jobs.py` | lavoro del worker «storico prezzi»: partizioni avanti, candele al minuto dai prezzi, aggiornamento serale delle giornaliere, recupero notturno |
| `backfill.py` | il recupero del passato: piano per simbolo, passi, tetto di chiamate, stato |
| `neurograph.py` | l'invio «storico» a Neurograph (oggi Sestante) (stesso contratto di `neurograph/sender.py`) e la sua impostazione |
| `status.py` | quello che mostrano le pagine: spazio, righe di oggi, avanzamento del recupero, invio |

Interfacce principali:

```python
# runtime.py
def install(sessionmaker, *, redis=None) -> None
async def uninstall() -> None                     # svuota le code
def active() -> bool
def offer_quote(q: Quote) -> None                 # mai un'eccezione, mai I/O
def offer_bars(symbol, kind: "1m"|"1d", provider, bars, *, covered: tuple[datetime, datetime] | None) -> None

# store.py
async def write_bars(session, kind, symbol, provider, bars, *, overwrite=True) -> int
async def add_coverage(session, symbol, kind, start, end) -> None
async def covered_until(session, symbol, kind, start) -> datetime | None
async def read_bars(session, symbol, kind, start, end, *, providers_only=True, limit=None) -> list[Bar]
async def read_ticks(session, symbol, start, end, limit) -> list[dict]

# router.py (nuovo)
MarketDataRouter.get_bars(...)                   # 1m e 1d: prima il database, poi i fornitori per la coda
MarketDataRouter.fetch_bars_for_history(symbol, tf, start, end, *, skip=callable) -> (bars, provider, complete)
```

## Compiti

1. **Tabelle (migrazione 0059).** `price_ticks` (symbol, ts, bid, ask, last, volume, provider), PK (symbol, ts), BRIN su ts,
   per mese; `bars_1m` (symbol, ts, o, h, l, c, v, provider), PK (symbol, ts), BRIN su ts, per mese; `bars_1d` (symbol, day,
   ts, o, h, l, c, v, provider), PK (symbol, day), per anno; ogni tabella con la partizione `_default`. Partizioni create
   dalla migrazione: prezzi dal mese corrente a +2, minuto da 13 mesi fa a +2, giorno dal 2015 all'anno prossimo.
   `price_coverage`, `price_backfill`, `storico_sends`. Test: tabelle e partizioni esistono, `ensure_partitions` crea i
   mesi mancanti ed è ripetibile, il confronto modelli/migrazioni ignora le partizioni.
2. **Scrittura dei prezzi.** `TickWriter`: `offer` scarta un prezzo uguale al precedente dello stesso simbolo (denaro,
   lettera, ultimo e istante), mette in coda (deque limitata `MAX_QUEUE`; piena: scarta il più vecchio, conta e avvisa al
   massimo ogni 5 minuti), un compito di sfondo scrive ogni `FLUSH_S` con un solo `INSERT … SELECT unnest(…) ON CONFLICT DO
   NOTHING`. Agganci: `router._quotes` (prezzi accettati dal controllo di qualità; i sospetti no) e `streaming` (prezzi del
   flusso scritti in cache, non sospetti; candele del flusso → `bars_1m`). `install` in api, worker e regole automatiche.
   Contatori Redis per giorno. Test: deduplica, coda piena, errori del database inghiottiti, nessun blocco; misura del costo
   di `offer`.
3. **Candele e letture del router.** Le risposte complete dei fornitori per 1m e 1d vanno in `bars_1m`/`bars_1d` con la
   copertura `[inizio, min(fine, adesso − assestamento))`; `get_bars` 1m/1d: se la copertura parte dall'inizio chiesto, le
   candele chiuse escono dal database e ai fornitori va solo la coda (con sovrapposizione), le due parti si uniscono. Le
   candele costruite dai prezzi non escono mai da `get_bars`. Le prove storiche passano dal router: leggono dal database.
   Test: semantica invariata (solo candele chiuse, copertura, errori), coda sola, nessuna chiamata se tutto è coperto.
4. **Lavoro del worker «storico prezzi».** Ogni minuto: candele al minuto dai prezzi del minuto chiuso (dove il flusso non le
   ha date); ogni giorno: partizioni avanti; ogni sera dalle 22:30 (Roma): giornaliere degli ultimi 7 giorni per tutto il
   catalogo, a blocchi; di notte (00:30–07:30, Roma): recupero di 10 anni di giornaliere e 1 anno al minuto, simbolo per
   simbolo, dal recente al passato, con un tetto di chiamate per passata e solo con i fornitori sotto la quota notturna.
   Test con un router finto.
5. **Strumenti MCP.** `get_price_history(symbol, timeframe 1m|1d, from_ts, to_ts, limit)` (al massimo 5000 righe) e
   `get_ticks(symbol, from_ts, to_ts, limit)` (finestra al massimo 60 minuti, 5000 righe): solo database, stessa classe degli
   altri strumenti di lettura. Documentazione `docs/paperclip-mcp.md`, impronta del catalogo, mappa del Fiume.
6. **Invio «storico» a Neurograph.** Impostazione `neurograph_storico` = {on (spento), tipi ["1d", "1m"]}; ogni passata della
   notte (01:00–07:00) manda i giorni chiusi non ancora confermati, un giorno per file; un giorno ricevuto dal recupero dopo
   l'invio torna da mandare con una versione più alta. Pagina Neurograph: interruttore e tipi. Test con Neurograph finto.
7. **Stato nel portale e Fiume.** `GET /api/storico-prezzi/stato`: spazio delle tre tabelle, righe di oggi, recupero per tipo,
   coda di scrittura; riquadro «Storico dei prezzi» in «Salute del sistema». Nodo «Storico prezzi» nel Fiume: Prezzi →
   Storico (scritture), Storico → Neurograph (invio), MCP → Storico (i due strumenti); eventi degli invii e salute del nodo.
8. **Copie di sicurezza.** La copia notturna esclude i dati di `price_ticks` (tutte le partizioni); il primo di ogni mese una
   copia a parte delle partizioni chiuse dei prezzi in `ticks/` di ogni cartella delle copie, una volta per partizione.
   README e stato in «Salute del sistema».
9. **Chiusura.** Roadmap «fatto», glossario, ruff, mypy, test, tsc, eslint, test web.

## Decisioni prese durante il lavoro («Ruling»)

- **Ruling 1, scrittura.** `INSERT … SELECT unnest … ON CONFLICT DO NOTHING` al posto di COPY: tre processi possono ricevere
  lo stesso prezzo (stesso simbolo e istante) e COPY non sa ignorare i doppioni. Un blocco per scrittura, nessuna attesa sul
  percorso dei prezzi.
- **Ruling 2, giornaliere per anno.** `bars_1d` è divisa per anno, non per mese: 10 anni × 900 strumenti sono circa 2,3
  milioni di righe. La chiave è il giorno di borsa (`day`), non l'istante: i fornitori danno all'apertura del giorno istanti
  diversi (mezzanotte di New York, di Roma, UTC). `day` = data UTC di (istante + 12 ore).
- **Ruling 3, candele dai prezzi.** Le candele al minuto costruite dai prezzi hanno fornitore `ticks` e volume vuoto; servono
  allo storico, agli strumenti degli agenti e a Neurograph, ma `get_bars` non le restituisce (stessa semantica di prima).
  Le candele dei fornitori (risposte del router, flusso, recupero) le sostituiscono.
- **Ruling 4, copertura.** Il database risponde per un intervallo solo se coperto da una risposta completa di un fornitore,
  fino ad «adesso meno l'assestamento» (1m: 20 minuti; 1d: 3 giorni). Si legge dal database solo se la copertura parte
  dall'inizio chiesto; un buco iniziale manda l'intera richiesta ai fornitori, come prima. Solo 1m e 1d; gli altri periodi
  restano come sono.
- **Ruling 5, aggiustamenti.** Le giornaliere si salvano come arrivano (Alpaca non aggiustate, Yahoo aggiustate). L'aggiornamento
  serale riprende gli ultimi 7 giorni: se una chiusura salvata differisce di oltre il 2% da quella nuova (frazionamento o
  aggiustamento), lo storico giornaliero del simbolo e la sua copertura si cancellano e il recupero lo riprende.
- **Ruling 6, orari.** Aggiornamento delle giornaliere la sera dalle 22:30 di Roma (dopo la chiusura americana; le borse
  europee sono chiuse da ore, cripto e cambi chiudono il giorno UTC a mezzanotte e passano la notte); recupero dalle 00:30
  alle 07:30 di Roma e per tutto il sabato e la domenica (borse chiuse). Il recupero usa un fornitore solo se ha usato meno del 50% del suo tetto orario e del 25% di quello
  giornaliero, e non chiede mai più di `CALLS_PER_PASS` volte per passata.
- **Ruling 7, 1 minuto in Europa e sui cambi.** Il recupero al minuto chiede per tutti i simboli attivi; dove il fornitore non
  ha più storia (Yahoo dà solo gli ultimi 30 giorni al minuto) il simbolo è segnato «fine della storia del fornitore».
- **Ruling 8, invio a Neurograph.** Tipo nell'indirizzo `storico/{tipo}`. Un giorno troppo grande per un file (i prezzi)
  va in parti di al massimo 48 MB, in ordine di tempo: `X-SMT-Export-Id` = `smtrading:storico/{tipo}:{giorno}:{versione}-{parte}`,
  `X-SMT-Parte: n` e `X-SMT-Ultima: 1` sull'ultima; il giorno è confermato quando tutte le parti hanno 200/201. Una
  risposta 404 (tipo non ancora accettato), 503, un Neurograph irraggiungibile o una chiave rifiutata fermano la passata e
  le successive aspettano un'ora. Righe: `1d` {simbolo, giorno, t, o, h, l, c, v, fornitore}; `1m` {simbolo, t,
  o, h, l, c, v, fornitore}; `prezzi` {simbolo, t, denaro, lettera, ultimo, volume, fornitore}. File oltre 64 MB: il giorno è
  diviso in parti (sopra). Neurograph deve accettare il nuovo tipo: finché non risponde 200/201 il giorno resta da
  mandare. Divisione con la «raccolta» di Luca: la raccolta copia le risposte fresche del giorno (anche le
  candele), lo storico manda ciò che è nel database (giorni chiusi e recupero); il recupero non passa dalla raccolta.
- **Ruling 9, variazioni del giorno.** `get_day_changes` resta com'è in questo giro: il prezzo dell'ultimo momento serve
  comunque dal fornitore; la chiusura salvata si userà quando ci sarà una cache dei prezzi per tutto il catalogo.
- **Ruling 10, interruttore.** Raccolta nel database e letture accese per impostazione (`SMT_STORICO_PREZZI=true`); spegnendo
  la variabile tutto torna come prima (nessuna scrittura, nessuna lettura, recupero fermo). Invio a Neurograph spento finché
  non si accende dalla pagina.

## Ampliamento del 03/12/2026 (decisione di Matteo, ore 22:20)

- **Flusso completo per le azioni USA.** Il recupero e l'aggiornamento serale chiedono ad Alpaca le candele del flusso
  consolidato (`feed=sip`: tutte le borse, volumi veri; gratuito per le candele di almeno 15 minuti prima), con
  un'impostazione propria `SMT_STORICO_FEED` (predefinita `sip`, oppure `iex`). L'impostazione «Feed dello storico» del
  connettore Alpaca, che decide cosa manda di notte il lavoro «barre1m» al Sestante, non cambia (decisione di Luca). Se
  Alpaca rifiuta il flusso completo (403/422) la passata torna a IEX e lo scrive nel registro e nell'ultima passata.
  L'aggiornamento serale finisce 16 minuti prima di adesso; le giornaliere già salvate con IEX non si riscaricano (si
  rimanderebbero al Sestante anni di file): i volumi completi valgono dalle prossime sere e per tutto ciò che il recupero
  scarica da ora.
- **Notti più veloci.** Nella finestra di notte (00:30-07:30 di Roma) e nel fine settimana fino a 300 richieste per
  passata di 5 minuti (la sera restano 60), ogni pagina di una risposta conta come una richiesta, al massimo 150 al minuto
  (Alpaca ne permette 200) e una passata dura al massimo 4 minuti. Le quote dei fornitori (50% del tetto orario, 25% di
  quello giornaliero) restano; le pagine oltre la prima si aggiungono ai contatori del fornitore. Le candele al minuto di
  più simboli che aspettano la stessa settimana si chiedono insieme (16 per richiesta, Alpaca le dà a pagine).
- **Minuti di tutto il catalogo.** Ogni strumento attivo ha il recupero al minuto: un anno per tutti, 5 anni per i titoli
  seguiti dal flusso dei prezzi, che passano per primi; poi gli altri dal più scambiato (valore medio scambiato delle
  giornaliere salvate dell'ultimo mese). Cripto da Binance (Kraken dà solo le ultime 12 ore); azioni europee da Yahoo, che
  tiene solo gli ultimi 30 giorni al minuto: lì il simbolo si ferma con la nota del limite, senza ripetere le richieste.
- **Più anni di giornaliere.** Fino a 40 anni: ogni simbolo si ferma alla prima candela che un fornitore ha (risposta
  vuota o che parte dopo). Le righe che avevano finito i 10 anni ripartono da dove erano arrivate; quelle finite perché il
  fornitore non aveva di più restano finite. Il gruppo iniziale chiede gli ultimi 10 anni (Alpaca parte dal 2016), il
  resto un simbolo alla volta.
- **Scritture.** I blocchi grandi di candele al minuto (da 2.000 righe) passano con COPY in una tabella temporanea e una
  sola scrittura; le transazioni del recupero non aspettano il disco e il recupero aspetta se le code di scrittura dei
  prezzi in diretta si allungano.
- **Spazio e tempi stimati.** Circa 70 GB in più (circa 140 byte per candela al minuto con l'indice): 55 GB l'anno al
  minuto delle azioni USA (circa 375 milioni di candele), 8 GB le cripto, 5 GB gli anni in più dei titoli seguiti, 2 GB
  l'Europa, circa 3 GB le giornaliere fino a 40 anni; nelle partizioni mensili di `bars_1m`. Circa 105.000 richieste in
  tutto (37.000 pagine Alpaca, 52.000 Binance, 7.000 Yahoo, il resto giornaliere e titoli seguiti): con circa 17.000 in
  una notte feriale e 60.000 in un giorno di fine settimana, tre o quattro notti con un fine settimana.
