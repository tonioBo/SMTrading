# Umore di forum e social sui nostri titoli (uso n. 9 della scheda da 16 GB)

Data: 11/12/2026 · Ramo: `feat/uso9-umore-social` · Stato: costruito **spento**, da accendere solo dopo il banco
prova dei modelli (`feat/banco-prova-modelli`) e la scelta del modello da parte di Matteo.

## Intento

Sapere, per i titoli che contano per noi, se nei social se ne parla più del solito e con che tono: un picco di
menzioni o un tono crollato su un titolo in posizione è un'informazione di contesto per gli agenti (e, se Matteo lo
vuole, un messaggio Telegram). Il modello locale **prepara e segnala, non decide**: nessun ordine, nessuna modifica
al rischio, nessuna nuova via di scrittura verso ordini o limiti.

## Cosa produce

1. **Post raccolti** (tabella `social_posts`, migrazione `0080` (rinumerata all'unione: 0079 è il ripasso delle notizie)): per ogni post e
   simbolo solo fonte, simbolo, impronta (sha256 dell'identificativo del post alla fonte), un estratto breve (al
   massimo 280 caratteri, senza @nomi né link), l'ora del post e quella di lettura. **Mai** il nome dell'autore, il
   suo identificativo, il link al profilo o altri dati personali.
2. **Lettura del modello** sullo stesso record: `tono` −2..+2, `argomento` (utili, prodotto, gestione, legale,
   analisti, prezzo_tecnico, macro, fusioni, altro), `voce` (voce non confermata / tentativo di «pump»), `spam`
   (spam o messaggio da bot), `esito` ok | errore, il modello e i secondi.
3. **Umore per simbolo e giorno** (calcolato a richiesta, nessuna tabella in più): menzioni (spam esclusi), tono
   medio, voci, spam, la media delle menzioni dei 30 giorni prima, il rapporto, e i segnali:
   - `picco_menzioni`: almeno 10 menzioni e almeno 3 volte la media dei 30 giorni prima;
   - `tono_crollato`: almeno 5 menzioni e tono medio sceso di almeno 1 punto rispetto alla media dei 30 giorni;
   - `possibile_pump`: almeno 5 menzioni e almeno un terzo di voci non confermate.
   La media conta solo i giorni in cui il titolo era osservato (dalla sua prima ricerca, `prima_ricerca` nello stato
   del lavoro, o dal primo post letto), al massimo 30: un giorno prima della raccolta non è un giorno tranquillo.
   Con meno di 7 giorni osservati (correzione del 12/12: il primo giorno di raccolta ogni titolo «picchiava» contro
   una media di 0) `picco_menzioni` e `tono_crollato` non scattano, `media_30g` è nulla, `storico_sufficiente` falso.

## Quando gira

Lavoro del worker «umore social» (dietro il cancello di avvio come gli altri): ogni minuto controlla; un **giro
ogni 60 minuti** quando tutto è acceso:

1. interruttore `umore` spento → niente (stato «spento»);
2. nessun modello scelto per il lavoro `umore` → niente, stato «nessun modello scelto» (mai il modello di un altro
   lavoro);
3. modello locale (interruttore generale) spento → niente;
4. nessuna fonte accesa → niente, stato «nessuna fonte accesa»;
5. altrimenti: i simboli (al massimo 40: prima le posizioni sui conti reali, poi le altre posizioni, le
   watchlist degli agenti, gli universi delle strategie approvate, gli ordini aperti — `relevant_symbols` su tutti i
   portafogli non archiviati), per ogni fonte accesa al massimo 25 ricerche a giro (sotto il limite di 30 al minuto
   del connettore: le posizioni reali sempre, gli altri titoli a rotazione da un giro all'altro) e 25 post recenti
   per ricerca, poi il modello legge
   i post non ancora letti (al massimo 120 per giro; si ferma al primo errore di collegamento, il resto al giro
   dopo);
6. `umore_avviso` acceso → per i titoli **in posizione su un conto reale** con `picco_menzioni` o `tono_crollato`
   oggi, un messaggio Telegram (categoria `event`, informativo), al massimo uno per titolo al giorno;
7. una volta al giorno si cancellano i post più vecchi di 90 giorni.

Lo stato (`app_settings` `umore.state`): ultimo giro, post raccolti e letti, errori, esito, motivo dell'inattività.
Il pannello «Adesso» della pagina GPU mostra il lavoro `umore` mentre il modello legge.

## Fonti: cosa è permesso e perché

| Fonte | Stato | Perché |
|---|---|---|
| **Bluesky** (AT Protocol, `app.bsky.feed.searchPosts`) | implementata, connettore `social_bluesky` **nato spento** | Protocollo aperto con API pubblica documentata; le linee guida per sviluppatori ammettono la lettura automatica dei post pubblici, chiedendo di rispettare cancellazioni ed etichette di moderazione. La ricerca dal 2025 risponde 403 senza accesso: serve un account e una **app password** (non la password principale). Noi: saltiamo i post con etichette di moderazione, teniamo solo estratto breve senza autore, cancelliamo dopo 90 giorni. |
| **Reddit** (Data API ufficiale, OAuth «application only») | implementata, connettore `social_reddit` **nato spento** | Termini e limiti ufficiali (100 richieste/minuto per client OAuth). Da novembre 2025 (Responsible Builder Policy) ogni **nuovo accesso va approvato** da Reddit prima di creare le credenziali; l'uso commerciale richiede un accordo. I `.json` senza OAuth non li usiamo. Non usiamo i dati per addestrare modelli (solo lettura del modello locale). |
| **StockTwits** | **esclusa** | I termini (rev. 10/07/2026, «No Unauthorized Managed, Automated, or Scraping Access») vietano l'accesso automatico non autorizzato; l'API per sviluppatori non è aperta a nuove registrazioni senza accordo. Solo con un accordo scritto. |
| **FinanzaOnline (forum)** | **esclusa** | Nessuna API: servirebbe leggere le pagine HTML (scraping). Il robots.txt ammette le pagine delle discussioni ma vieta `/posts/` e `/search/`, blocca i bot IA e dichiara `ai-train=no, use=reference`; i termini del forum non concedono il riuso automatico dei contenuti. Nel dubbio: fuori. |
| Altri forum italiani, X/Twitter, Telegram pubblici | **escluse** | Nessuna API con termini chiari per l'uso automatico (X: API a pagamento con termini restrittivi). |

Ogni richiesta porta un User-Agent generico (`SMTrading-umore/1.0`), mai nomi o email del proprietario; le
risposte delle fonti social **non** passano da `DataSource._get` (non finiscono nella «raccolta» per Sestante).

## Cosa deve decidere Matteo (nessun account o chiave è stato creato)

1. **Bluesky**: creare (o usare) un account e una app password dedicata; inserirli nel connettore «Bluesky
   (social)» della pagina Connettori (`handle`, `app_password`; `pds_url` facoltativo) e accenderlo.
2. **Reddit**: decidere se chiedere l'approvazione a Reddit (Responsible Builder Policy) per un'app di sola
   lettura; se approvata, creare l'app e inserire `client_id`, `client_secret` (e facoltativi `user_agent`,
   `subreddits`, predefiniti `stocks+investing+wallstreetbets+ItaliaPersonalFinance+borsaitaliana`). Reddit chiede
   un User-Agent con il nome utente: è Matteo a scegliere se metterlo.
3. **Modello** del lavoro «Umore dei social» (pagina Elaborazioni GPU, scheda Modelli): nessuno finché il banco
   prova non dice quale.
4. Accendere `umore` e, se vuole, `umore_avviso` (Telegram sui picchi dei titoli in posizione reale).
5. Se vuole StockTwits o forum italiani: solo con un accordo o permesso scritto del sito.

## Uscite per gli agenti

Strumento MCP di sola lettura **`get_social_mood(symbol, days=7)`** (dal database, nessuna fonte chiamata):
`{symbol, giorni: [{giorno, menzioni, tono_medio, voci, spam, media_30g, rapporto, segnali}], ultimi_post:
[{fonte, ora, estratto, tono, argomento, voce, spam}] (al massimo 10, spam esclusi), fonti_accese, nota}`.
`days` 1–30. Senza dati: liste vuote e una nota che dice che il lavoro è spento o non ha letto nulla.

Ruoli: Market Analyst, News Analyst, Portfolio Manager, Risk Manager (lettura). Mai a Execution Supervisor,
Notifier, Sperimentatore.

### Testo proposto per le istruzioni degli agenti (da pubblicare a cura di chi coordina)

> **Umore dei social (`get_social_mood`)** — Per un titolo in posizione o in analisi puoi leggere quanto se ne
> parla su social pubblici (Bluesky, Reddit quando accesi) e con che tono, giorno per giorno, letto dal modello
> locale. È **contesto, mai un segnale d'ordine**: i social sono rumorosi, pieni di bot e di tentativi di «pump».
> `picco_menzioni` e `tono_crollato` dicono di andare a controllare notizie e prezzo (get_news_history, get_quote),
> non di comprare o vendere. `possibile_pump` su un titolo piccolo è un motivo di prudenza in più, non di
> ingresso. Non citare gli estratti come fatti. Se lo strumento risponde vuoto, il lavoro è spento o non ha letto
> nulla: non è «nessuno ne parla».

## Interruttori e predefiniti

- `umore` (lavoro) e `umore_avviso` (Telegram) in `newsllm.switches`: **spenti** per predefinito; dipendono
  dall'interruttore generale `modello`.
- Connettori `social_bluesky`, `social_reddit`: **nati spenti** (migrazione e seed).
- Modello del lavoro `umore` (`newsllm.modelli`): **non impostato**; finché non è scelto il lavoro non fa nulla e lo
  dice nello stato. Diversamente dagli altri lavori non ricade sul modello del connettore.

## Test

- unità: estratto (niente @nomi, link, autore; 280 caratteri), impronta, domanda al modello e lettura della risposta
  (valori fuori lista = errore), calcolo dell'umore e dei segnali, scelta delle parole di ricerca; ruoli MCP e
  catalogo.
- integrazione (Postgres/Redis di prova, server finto del modello e fonti finte con `httpx.MockTransport`): il
  lavoro non fa nulla con interruttore spento, senza modello scelto, con fonti spente; un giro raccoglie, salta i
  doppioni e i post etichettati, legge, si ferma al primo errore; avviso Telegram una volta al giorno solo per titoli
  in posizione reale e solo con `umore_avviso`; pulizia dopo 90 giorni; `get_social_mood`; Bluesky e Reddit (login,
  ricerca, errori); i modelli della pagina GPU con `umore` non impostato.
