# Uso 6 — Comunicati societari e bilanci letti per intero (design)

Data: 11/12/2026 · ramo `feat/uso6-documenti-societari` · idea n. 6 di `docs/idee/2026-12-09-usi-scheda-video-16gb.md`
(approvata da Matteo; si costruisce ora, si accende solo dopo il banco di prova dei modelli).

## Intento

Per i titoli che contano sui conti reali, il modello locale legge **per intero** i documenti ufficiali nuovi (8-K, 10-Q,
10-K, 6-K, prospetti d'offerta 424B5; per i titoli europei i comunicati stampa ufficiali dove c'è una fonte aperta) e ne
ricava una **scheda** breve e strutturata. Gli agenti leggono le schede con uno strumento MCP di sola lettura. Il modello
prepara e segnala: **non decide e non fa ordini**; nessuna nuova via di scrittura verso ordini o rischio.

## Quali titoli

`brokers.tradability.relevant_symbols(session, ids)` sui portafogli reali (`portfolios.models.real_money_portfolio_ids`):
strategie approvate di quei portafogli (universo), liste degli agenti che li gestiscono, posizioni aperte, ordini aperti.
È la stessa definizione di «simboli che contano» già usata dal controllo di negoziabilità.

## Fonti

| Fonte | Per | Interruttore | Perché è ammessa |
|---|---|---|---|
| SEC EDGAR (`submissions`, `Archives/…/index.json`, documenti in `Archives`) | titoli USA (`sec_edgar.sec_symbol`) | `documenti` | Fonte pubblica ufficiale; «Accessing EDGAR data» permette l'accesso automatico con User-Agent dichiarato (quello generico del progetto, `SMT_SEC_USER_AGENT`, mai dati personali) e al massimo 10 richieste/s: si usa il connettore `sec_edgar` esistente (`MIN_INTERVAL_S`, limite al minuto, salute, cache). |
| Comunicati stampa ufficiali degli emittenti europei (feed RSS dell'emittente) | titoli europei | `documenti_ue` (**spento**) | Non ho trovato una fonte aperta unica e con termini chiari (Borsa Italiana/SDIR, Consob, ESMA non offrono un'API aperta per il testo integrale). Meccanismo pronto: elenco `documenti.fonti_ue` in `app_settings` ({simbolo: [url del feed RSS ufficiale dell'emittente]}), **vuoto**; ogni pagina viene letta solo se il `robots.txt` del sito lo consente (regola condivisa con l'uso 5 in `smtrading.common.robots`: nessun robots.txt → consentito, illeggibile → no). Matteo decide quali feed aggiungere dopo averne visto i termini. |

Nessuna fonte nuova a pagamento, nessuna chiave, nessun dato personale nelle richieste.

## Cosa produce: la scheda

Una riga di `document_cards` per documento (letto **una volta**: unico per `fonte` + `chiave` del documento):

- `simbolo`, `fonte` (sec_edgar | comunicati_ue), `tipo` (8-K, 10-Q, 10-K, 6-K, 424B5, comunicato), `voci` (le voci
  dell'8-K, es. 2.02), `titolo`, `data` (deposito/pubblicazione), `link`;
- `fatti_chiave`: [{testo, numeri}] — i numeri **copiati alla lettera** e **verificati nel testo** (ogni numero deve
  comparire nel documento; un fatto con un numero non trovato viene scartato e contato in `fatti_scartati`);
- `impatto` (positivo | negativo | neutro) e `motivo` di una riga;
- `segnali_allarme`: [{tipo, fonte (regola | modello), citazione}] con tipo fra going_concern, restatement,
  diluizione, taglio_guidance. Dal modello solo con una citazione trovata nel testo; dalle regole: 8-K voce 4.02 →
  restatement, 1.03 → going_concern, 3.02 → diluizione, 424B5 → diluizione, «substantial doubt … going concern» nel
  testo → going_concern;
- `modello`, `versione` (prompt + modello), `parti` (quanti pezzi letti), `secondi`, `esito` (ok | errore), `errore`.

Documenti lunghi: dal 10-K/10-Q si prendono le sezioni utili (Risk Factors, MD&A; altrimenti l'inizio del testo), si
taglia in pezzi da `PEZZO_CARATTERI` (16 000 caratteri ≈ 4 000 token: ci stanno nei contesti da 8 192 del
`config.yaml`) fino a un massimo di pezzi per tipo; ogni pezzo dà fatti e allarmi; con più pezzi una domanda finale
breve sui fatti verificati dà impatto e motivo.

## Quando gira

Lavoro del worker «documenti societari» (dietro il cancello di avvio), un passaggio ogni 5 minuti. Fa qualcosa solo se:
1. l'interruttore generale `modello` (il connettore `local_llm`) è acceso;
2. l'interruttore `documenti` è acceso (**spento** di default);
3. il modello del lavoro `documenti` è scelto (**nessuno** di default: senza scelta il lavoro non fa nulla e lo
   scrive nel suo stato, «nessun modello scelto»; mai il modello di un altro lavoro).

Allora: titoli che contano → documenti nuovi (ultimi `GIORNI_INDIETRO` = 45 giorni, così c’è sempre l’ultima trimestrale; non ancora in tabella) → al massimo
`DOCUMENTI_PER_PASSAGGIO` documenti, i più recenti prima. Il primo errore di raggiungibilità del modello chiude il
passaggio (riprova al successivo, nulla scritto); una risposta illeggibile è una riga `errore` (non richiesta di nuovo).
Pannello «Adesso»: lavoro `documenti`. Stato in `app_settings` `documenti.state`.

## Per gli agenti

Strumento MCP `get_document_cards(symbol, since?, limit?)`, sola lettura dal database, ruoli: Portfolio Manager, Risk
Manager, Market Analyst, News Analyst. Testo proposto per le istruzioni (da pubblicare a cura di chi gestisce i
documenti degli agenti):

> **Schede dei documenti societari** (`get_document_cards`): per un titolo, le schede dei documenti ufficiali (8-K,
> 10-Q, 10-K, comunicati) letti per intero dal modello locale: fatti chiave con numeri verificati nel testo, impatto
> atteso con il motivo, segnali d'allarme (going concern, restatement, diluizione, taglio della guidance). È la lettura
> di un modello, non un ordine né un parere vincolante: prima di agire apri il `link` e verifica. Usale prima di
> aprire o aumentare una posizione e quando una notizia cita un documento depositato.

Funzione Python per l'uso n. 7 («prima dei conti»): `smtrading.documenti.schede.read_cards(session, symbol, since=None,
limit=20, solo_ok=True) -> list[dict]` (stesso formato dello strumento) e `latest_by_symbol(session, symbols, since)`.

## Pagina «Elaborazioni GPU»

Due interruttori in più (`documenti`, `documenti_ue`) e il lavoro `documenti` nella scelta del modello, con la voce
«— nessuno —» finché non si sceglie.

## Test

Unitari: testo (HTML → testo, sezioni, pezzi, verifica dei numeri, regole d'allarme), prompt (richiesta, lettura
risposta, unione), fonti SEC con trasporto finto, impostazioni (interruttori spenti, modello non scelto). Integrazione
(Postgres/Redis di prova, modello finto): lavoro spento → nessuna chiamata; senza modello → stato «nessun modello
scelto», nessuna chiamata; acceso → scheda scritta una volta, numeri non verificati scartati, documento non riletto;
modello irraggiungibile → nessuna riga; strumento MCP e ruoli.

## Migrazione

Una tabella nuova (`document_cards`), migrazione `0081` (rinumerata all'unione: dopo 0079 ripasso e 0080 social_posts).

## Aggiunta del 19/12/2026: i PDF e le immagini (E22, punto 3)

- Interruttore nuovo `documenti_pdf`, spento; lavoro nuovo `visione` nella scelta dei modelli, senza modello finché non si
  sceglie, con un elenco suo (`client.VISIONE`, oggi solo `qwen3-vl-8b-instruct`). Solo via SMMesh, classe `documenti`.
- Solo i comunicati europei: al massimo 2 PDF di risultati per comunicato, del sito della società, robots.txt chiesto per
  ogni indirizzo. SEC EDGAR resta com'è (documenti in HTML).
- Il PDF lo apre un processo a parte (`documenti/pdf_figlio.py`) con limiti: 20 MB, 80 pagine, 1,5 GB di memoria,
  60 secondi (10 per pagina), 8 immagini per documento. PDFium senza JavaScript né moduli. Prima di leggere il file il
  processo si chiude con un filtro del kernel (seccomp): non può aprire file, usare la rete, avviare programmi o toccare
  altri processi. Se il filtro non si può mettere, non legge nulla.
- Una pagina lenta o che fa cadere il processo costa solo sé stessa (`pagine_non_aperte`). Le parole che sulla pagina
  disegnata non si vedono (bianco su bianco, testo nascosto delle scansioni) non entrano nel testo e si contano
  (`parole_invisibili`). Oltre 128.000 caratteri il testo si taglia e si dice (`testo_troncato`).
- Un guasto che può essere nostro (lettore non partito, memoria, tempo) si ritenta per 5 giri prima di scriverlo.
- Il testo del PDF si unisce a quello del comunicato e segue la strada di sempre. Le pagine senza testo, le diapositive
  e le figure grandi vanno al modello di visione; quello che legge sta a parte (`letti_da_immagine`), sempre marcato,
  e non conferma mai un fatto del testo né pesa sull'impatto.
- Perché: nella prova del 19/12 su 8 pagine vere il modello ha letto bene quasi tutte le cifre, ma ha sbagliato o perso
  etichette (colonne scambiate, «2025» senza «Q3» o «9M»). Due valori diversi con la stessa etichetta e periodo si
  scartano tutti e due.
