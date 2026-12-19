# Uso 5 — Fonti europee per il conto Europa (design)

Data: 11/12/2026. Ramo `feat/uso5-fonti-europee`. Idea n. 5 di `docs/idee/2026-12-09-usi-scheda-video-16gb.md`,
approvata da Matteo l'11/12, da costruire subito e **accendere solo dopo le prove dei modelli** (banco di prova su
`feat/banco-prova-modelli`).

## Intento

Il conto reale eToro «Portafoglio Reale Europa» (RIT) compra azioni ed ETF UCITS su tutte le borse europee. Le notizie
che SMTrading legge oggi sono quasi tutte americane e in inglese. Questo uso aggiunge **fonti europee ufficiali, nella
lingua originale**, le scrive nell'archivio notizie che c'è già (`news_items`), e lascia al **modello locale** due
compiti di preparazione: tradurre in italiano titolo e sommario, e collegare la notizia ai titoli europei che ci
interessano. La classificazione resta quella di oggi (`newsllm.classify`, non toccata): le nuove righe di `news_items`
entrano da sole nel giro dei 15 minuti, nella sentinella e nel recupero notturno.

Il modello prepara e segnala; non decide e non tocca ordini né rischio. Gli agenti leggono il risultato con uno
strumento MCP di sola lettura.

## Cosa produce

1. **Raccolta** (senza modello): ogni 15 minuti, per ogni fonte accesa, il feed RSS 2.0 o Atom; ogni voce diventa una
   riga di `news_items` con `provider = "fonti_eu"`, `source` = nome della fonte, `language` (it, en, de, fr…),
   `country`, il link e l'ora di pubblicazione. Deduplica quella di sempre (`storico.dati.write_news`: link e titolo
   del giorno). Simboli: quelli citati nel titolo o nel sommario fra i **titoli d'interesse** (sotto), verificati con
   la stessa regola della classificazione (`newsllm.rules.cited`: ticker scritto come ticker o nome della società);
   per un feed di una singola società (relazioni con gli investitori) anche il simbolo indicato per quel feed.
   Il sommario **non va in Postgres** (regola dello storico: mai testo degli articoli); resta 3 giorni in Redis solo
   per la traduzione.
2. **Traduzione e collegamento** (modello locale, lavoro `fonti_eu`): per le voci delle ultime 48 ore non ancora
   lette, una domanda al modello con titolo, sommario, lingua e l'elenco dei titoli d'interesse; risposta JSON
   `{titolo_it, sommario_it, simboli}`. I simboli proposti valgono solo se sono nell'elenco **e** citati nel testo
   originale (`rules.cited`): allora si aggiungono a `news_items.symbols` (così anche la classificazione e la
   sentinella li vedono come «tag»). La traduzione resta 30 giorni in Redis (`fontieu:trad:<id notizia>`): è
   rigenerabile, nessuna tabella nuova. Una risposta illeggibile è segnata (1 giorno) e non richiesta di continuo.
   Una voce già in italiano: il modello riporta il titolo com'è e collega i simboli.
3. **Stato** (`app_settings` `fontieu.stato`): ultima raccolta per fonte (voci, nuove, errore), ultima traduzione
   (tradotte, errori, esito), «modello non scelto» quando manca il modello.

**Titoli d'interesse**: strumenti `eu_equity` (azioni ed ETF/ETC europei) in posizione su un conto reale
(`real_money_portfolio_ids`, oggi REA e RIT), con un ordine su un conto reale negli ultimi 30 giorni (trattati), o
in una watchlist di un agente (osservati). Al più 80 nell'elenco dato al modello.

## Quando gira

Lavoro del worker «fonti europee» (dietro il cancello d'avvio come gli altri), un passo al minuto:
- interruttore `fonti_eu` spento → nulla, nessuna chiamata (stato «spento»);
- raccolta ogni 15 minuti delle fonti accese (una richiesta per feed ogni 15 minuti: rispetta anche il
  `Crawl-delay: 5` della BCE);
- traduzione: se il modello locale è acceso (interruttore generale `modello`), **il modello del lavoro `fonti_eu` è
  scelto** e c'è lavoro: al più 10 voci per passo, attraverso il connettore `local_llm` (limite di frequenza, salute,
  impulso del Fiume). Primo errore di rete: il passo finisce, il resto al minuto dopo.

## Fonti e verifica dei termini (11/12/2026)

Ogni fonte ha il suo interruttore, **spento di default**. Le richieste vanno con un User-Agent generico
(`lettore-feed/1.0`), nessun nome né indirizzo del proprietario.

**robots.txt** (correzione dell'11/12): come l'uso 6, ogni feed (fonti del registro e feed `ir:` delle società) si
legge solo se il `robots.txt` del sito lo permette al nostro User-Agent (`smtrading.common.robots`, la stessa regola
condivisa con `documenti`: nessun robots.txt, 404 → consentito; robots.txt illeggibile, richiesta fallita o stato
≥ 400 → non consentito). Il robots.txt si chiede una volta per sito a ogni raccolta, con lo stesso User-Agent del feed.
Un feed escluso non viene chiesto; il suo esito (`ultima.errore`, mostrato nella scheda «Fonti europee») dice
«robots.txt non permette la lettura» oppure «robots.txt non leggibile: feed non letto».

**Lettura dei feed**: i nomi degli elementi RSS si leggono senza badare a maiuscole e minuscole (la CNMV scrive
`<Channel>`, `<Title>`); un a-capo (`<br>`) nel sommario diventa « — ».

| Codice | Fonte | Esito | Perché |
|---|---|---|---|
| `bce_comunicati` | BCE, comunicati, discorsi, interviste (`https://www.ecb.europa.eu/rss/press.html`, inglese) | **consentita** | Note legali BCE: «users of this website may make free use of the information obtained directly from it», citando la BCE come fonte e senza alterarla. robots.txt non esclude `/rss/`, chiede `Crawl-delay: 5` (noi: una richiesta ogni 15 minuti). |
| `cnmv_ip` | CNMV, informazione privilegiata di tutti gli emittenti quotati spagnoli (`https://www.cnmv.es/portal/informacion-privilegiada/RSS.asmx/GetNoticiasCNMV`, spagnolo) | **consentita** | Nota legal CNMV (letta l'11/12): «podrán hacer libre uso privado de la información obtenida directamente de ella»; per gli altri usi la distribuzione o riproduzione deve essere «fiel, sin manipular ni alterar los contenidos». Feed elencati nella pagina pubblica «Canal RSS» (`/portal/gpage?id=RSS`). robots.txt: esclude solo `*.shtml`. Nostro uso: privato. |
| `cnmv_oir` | CNMV, otra información relevante degli stessi emittenti (`https://www.cnmv.es/portal/Otra-Informacion-Relevante/RSS.asmx/GetNoticiasCNMV`, spagnolo) | **consentita** | Come sopra. |
| `ir:<codice>` | Feed RSS/Atom dei comunicati di una società (relazioni con gli investitori), aggiunti da Matteo | **da verificare per feed** | I comunicati sono informazione regolamentata diffusa al pubblico; ogni sito ha però i suoi termini. Il registro parte vuoto; ogni feed si aggiunge con la nota dei termini letti, spento. |

CNMV: il titolo di ogni voce è solo il nome dell'emittente («UNICAJA BANCO, S.A.»), l'oggetto è nel sommario
(«12:46 11/12/2026 Otra información relevante — La sociedad informa del requerimiento MREL»). Per queste fonti
(`emittente_nel_titolo`) il titolo della notizia diventa «emittente: oggetto» (`feed.titolo_emittente`, senza ora e
data iniziali): la classificazione vede di cosa si parla e due comunicati dello stesso emittente nello stesso giorno
restano due notizie (`news_items.title_key` è unico per titolo e giorno). Il collegamento ai simboli resta quello di
sempre (`rules.cited` sul nome della società: «UNICAJA BANCO, S.A.» → `UNI.MC` se è un titolo d'interesse). Limite
noto: i veicoli d'emissione che portano il nome del gruppo (es. «BNP PARIBAS ISSUANCE, B.V.», avvisi sui turbo) si
collegano al titolo del gruppo se è d'interesse. Campione reale (tagliato a tre voci) in
`backend/tests/fixtures/fontieu/rss_cnmv_oir.xml`.

Escluse (non nel registro):
- **ANSA Economia** (`https://www.ansa.it/sito/notizie/economia/economia_rss.xml`): **esclusa per decisione di Matteo
  11/12**. Era nel registro come «dubbia»: feed usabili «per fini non commerciali da individui e organizzazioni
  no-profit» e «per la sola visualizzazione mediante programmi … detti Readers»; il robots.txt esclude i crawler di IA.
  Tolta dal registro (non solo spenta); un interruttore `ansa_economia` rimasto in `fontieu.interruttori` è ignorato
  (si leggono solo le fonti conosciute) e sparisce al primo salvataggio degli interruttori.
- **Il Sole 24 Ore**: i feed esistono (`/rss/finanza--quotate-italia.xml`…) ma il sito pubblica una «TDM Disclaimer»
  (riserva sull'estrazione di testo e dati, art. 70-quater l.d.a.) e «Tutti i diritti riservati»; nessuna clausola
  che permetta l'uso automatico. Non usata.
- **Borsa Italiana** (comunicati, avvisi): nessun feed aperto con termini che permettano l'uso automatico. Non usata.
- **GlobeNewswire** (comunicati di molte società nordiche ed europee): la pagina dei feed risponde 403 ai programmi.
  Non usata.
- **Banca d'Italia**: «tutti i contenuti … protetti»; solo gli open data sono CC-BY 4.0. Non usata (i dati macro
  arrivano già da BCE/Eurostat).
- **CONSOB**: nessun feed RSS trovato all'indirizzo pubblico. Da riprovare.

## Fonti italiane (18/12/2026)

Chieste da Matteo il 18/12. Stessa catena (registro, interruttori, `news_items`, classificazione, `get_news_europa`),
nessuna migrazione. Verifica fatta il 18/12 con un User-Agent generico e poche richieste:

| Fonte | Esito | Perché |
|---|---|---|
| Borsa Italiana (borsaitaliana.it) | **no** | Nessun feed. Disclaimer: uso personale, scaricamento solo «occasionale», «non è consentito scaricare in modo sistematico», niente conservazione su server. |
| Il Sole 24 Ore | **no** | I feed esistono, ma la «TDM Disclaimer» vieta senza consenso scritto ogni estrazione «manuale o automatizzata», anche per alimentare sistemi di IA. |
| ANSA | **no** | Feed solo per lettori personali; robots.txt esclude i programmi di IA; esclusa da Matteo l'11/12. |
| eMarket Storage | **no** | robots.txt: ammessi solo i motori di ricerca, tutti gli altri esclusi. |
| 1INFO | **no** | Nessun feed; solo un'applicazione web senza interfaccia pubblica documentata. |
| Euronext Live | **no** | Termini: vietati programmi e robot senza permesso scritto. |
| Banca d'Italia | **no** | Il feed c'è, ma i termini escludono di «trarne qualsivoglia utilità economica». |
| CONSOB, MEF | **no** | Nessun feed RSS trovato. |
| `teleborsa` (`https://news.teleborsa.it/NewsFeed.ashx`) | **dubbia, resta spenta** | Feed offerto per i lettori RSS, «esclusivamente per fini non commerciali»; i termini generali vietano però i «sistemi automatizzati» senza consenso scritto. Da non accendere senza quel consenso o una decisione di Matteo. |
| `istat` (`https://www.istat.it/feed/`) | **consentita** | CC BY 4.0, ogni fine, citando la fonte. |
| `ir:` Banco BPM, Leonardo, Pirelli, Italgas, STMicroelectronics | già nel registro | I comunicati ufficiali dalle società: l'alternativa ai canali regolamentati. |

- **Filtro** (`Fonte.filtro`, `fontieu.filtro`): ogni notizia tenuta costa una lettura del modello. Teleborsa: solo titoli
  seguiti o mercato italiano nel suo insieme, mai i calendari del giorno. Istat: solo gli indicatori economici. Mai voci
  più vecchie di 2 giorni.
- **Simboli nei testi italiani** (`fontieu.nomi_it`): mai il ticker da solo («AD», «ABI», «DG», «IP»); nomi interi con la
  maiuscola; eccezioni per i nomi ambigui (Generali, Intesa, Leonardo, Terna, Ferrari, Poste…); mai vie, persone con lo stesso cognome o
  cronache sportive (sponsor, giocatori); la banca che giudica un
  altro titolo non è il soggetto.
- **Simboli nelle altre lingue** (`fontieu.cita`): l'inglese tiene `rules.cited`; altrove un ticker che è anche una parola
  o un'abbreviazione («SU», «DIA», «SAN», «AD») vale solo col mercato («SU.PA», «(ENXTPA: SU)») o col nome della società.
  Un fondo non si aggancia mai dal solo nome della casa («iShares»). La stessa regola controlla i simboli scritti dal
  modello nella classificazione, **solo** per il fornitore `fonti_eu` (`cita.per_notizia`).
- **Titoli seguiti** (`simboli.seguiti`, per tutte le fonti): senza il limite di 80, che resta per l'elenco del modello, e
  con i simboli europei delle strategie approvate.
- **Italiano non tradotto**: nessuna domanda al modello per la traduzione, sommario non conservato.
- **Attese** (`fontieu.attese`): dopo un errore della fonte 15, 30, 60… minuti fino a 6 ore (il doppio per le fonti lette
  ogni 30 minuti); connessione o server giù (5xx) al più 60 minuti; nessuna attesa se il guasto è nostro (archivio non
  scritto, oppure nessun sito raggiungibile fra due o più). L'attesa vale per quell'indirizzo e quell'accensione: cambiare
  indirizzo o riaccendere (la fonte o l'interruttore generale) la annulla. Errore e prossimo tentativo nella scheda. Al
  più 60 secondi per la lettura in rete di una fonte; il collegamento ai titoli viene dopo, in un thread, senza limite.
- **Lettura**: date senza fuso in ora italiana («-0000» è UTC); indirizzi solo pubblici, anche nei rimandi e per
  robots.txt (al più 1 MB): il nome viene risolto e controllato, e ci si collega all'indirizzo controllato
  (`common.rete_pubblica`); i feed solo https; un formato cambiato è un errore, non
  «0 voci»; User-Agent `lettore-feed/1.0` per tutte le fonti (prima conteneva il nome del progetto).

## Uscite per gli agenti

Strumento MCP **`get_news_europa`** (sola lettura, dal database e da Redis, nessuna fonte chiamata): le notizie delle
fonti europee, più recenti prima, con titolo originale, lingua, paese, fonte, link, ora, simboli, e quando c'è
`traduzione` {titolo_it, sommario_it, simboli_modello, modello, tradotta_at} e la `classificazione` del giro di sempre.
Filtri: `symbol`, `source` (codice o nome della fonte), `language`, `since`, `limit` (1–200, default 50). Ruoli: News
Analyst, Portfolio Manager, Market Analyst, Risk Manager; anche CEO e Quant Researcher (decisione di Matteo dell'11/12). Le stesse righe compaiono anche in `get_news_history`
(provider `fonti_eu`), senza traduzione.

Testo proposto per le istruzioni degli agenti (da pubblicare da Matteo/coordinatore in `docs/paperclip-agents/`, non
toccato qui):

> **Notizie europee (conto Europa).** Per i titoli europei in portafoglio o in osservazione sul conto reale Europa usa
> `get_news_europa` (fonti ufficiali europee nella lingua originale; titolo e sommario tradotti in italiano dal
> modello locale quando disponibile). La traduzione e i simboli collegati sono preparati da un modello: confronta
> sempre con il titolo originale e apri il link prima di agire. È informazione, non un ordine: nessuna decisione
> discende da sola da queste notizie.
> – News Analyst: includile nel tuo giro quando il conto Europa ha posizioni o osservazioni aperte.
> – Portfolio Manager / Risk Manager: leggile prima di aprire o aumentare una posizione europea.

## Interruttori e modello (default)

- `fontieu.interruttori` in `app_settings`: `{"fonti_eu": false, "fonti": {"<codice>": false}}`; chiave mancante =
  spento. Interruttore dell'uso: `fonti_eu`; uno per fonte. Una fonte `dubbia` si può accendere (lo decide Matteo),
  la pagina mostra la nota dei termini accanto.
- Modello: nuovo lavoro **`fonti_eu`** in `newsllm.settings.JOBS`, ma **opzionale** (`OPTIONAL_JOBS`): senza una
  scelta il modello è `null` («?» di Matteo), mai quello del connettore né quello di un altro lavoro. Senza modello la
  raccolta gira (se accesa), la traduzione no, e lo stato dice «modello non scelto».
- Feed delle società: `fontieu.feed_ir` in `app_settings`, lista di `{codice, nome, url (https), lingua, paese,
  simbolo?, termini}`; vuota di default.

API (admin per le modifiche, lettura per tutti come la pagina GPU): `GET /api/elaborazioni-gpu/fonti-eu`,
`PUT /api/elaborazioni-gpu/fonti-eu` `{fonti_eu?, fonti?: {codice: bool}, feed_ir?: [...]}` (audit
«admin:fonti_eu»). `PUT /api/elaborazioni-gpu/modelli` accetta `fonti_eu` (stringa vuota: torna a nessun modello).

Pagina «Elaborazioni GPU»: nella scheda «Modelli» il lavoro «Traduzione fonti europee» con la voce «— nessuno —»;
una piccola scheda «Fonti europee» con l'interruttore dell'uso e quelli delle fonti, la nota dei termini e l'esito
dell'ultima raccolta.

Nessuna migrazione.

## Test

- unità: lettura RSS 2.0 e Atom (date, link puliti, HTML tolto, DTD rifiutata), collegamento dei simboli
  (`rules.cited`), lettura della risposta del modello e verifica dei simboli proposti, valori di default degli
  interruttori e del modello opzionale.
- integrazione (Postgres e Redis di testcontainers, server del modello e feed finti con `httpx.MockTransport`):
  raccolta → righe `news_items` con provider, lingua, simboli; dedup al secondo giro; fonte spenta non chiamata;
  traduzione → Redis + simboli aggiunti; senza modello nulla e stato «modello non scelto»; modello irraggiungibile
  ferma il passo; strumento MCP con traduzione e filtri; ruoli; API admin.
