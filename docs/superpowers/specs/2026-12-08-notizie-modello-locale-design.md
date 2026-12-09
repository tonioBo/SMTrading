# Notizie lette da un modello locale: sentinella sui conti reali e archivio per il laboratorio

Data: 08/12/2026. Stato: **approvata da Matteo l'08/12 («vai»)**, con le «Scelte fatte da me».

## Perché

Matteo ha montato l'08/12 una Radeon RX 580 da 4 GB sul PC che ospita SMTrading e vuole usarla per un modello
linguistico locale che dia a SMTrading **capacità nuove**, senza consumare l'abbonamento Claude (non per spostare
lavoro che oggi fa Claude). Raccogliamo circa 270 notizie al giorno (Alpaca, Finnhub, Yahoo, GDELT, RSS; ~4.500 in
archivio da febbraio) e ne salviamo solo titolo, link, simboli della fonte e un «tono» grezzo: nessuno le legge
tutte. Il News Analyst (Claude) ne guarda un campione.

Due usi, decisi con Matteo:
1. **Sentinella** — una notizia grave e negativa su un titolo che teniamo sul reale (REA, RIT) arriva subito a
   Matteo su Telegram.
2. **Archivio delle notizie classificate** — ogni notizia (anche le passate) annotata con tipo di evento,
   direzione, importanza: un insieme di dati nuovo su cui il laboratorio (Sperimentatore) prova strategie.

Poi, separatamente, fonti italiane (comunicati di Borsa Italiana, stampa finanziaria) per RIT: fuori da questo
documento.

## La prova (08/12, buttata via dopo)

Resoconto completo: `docs/superpowers/specs/2026-12-08-notizie-modello-locale-prova.md`; script e risposte grezze
in `/tmp/claude-1000/s/771029346491/scratchpad/spike/` (temporanei).
- llama.cpp b13082 Windows Vulkan, tutto il modello sulla GPU (~2,7 GB), 127.0.0.1:8091, flag che stanno in 4 GB:
  `-ngl 99 -c 4096 -fa on -ctk q8_0 -ctv q8_0 -ub 256`.
- I container raggiungono il server Windows su `http://host.docker.internal:8091` (Docker Desktop): niente rete
  «mirrored», niente firewall.
- Tre modelli sulle stesse 50 notizie + 5 italiane, domanda con 10 esempi, risposta JSON a schema imposto:
  **Qwen3-4B-Instruct-2507 Q4_K_M** il migliore (3,3 s/notizia; categoria 82%, direzione 90%, importanza 88%,
  simbolo 88% se libero). Gemma 3 4B troppi falsi allarmi (6/50), Phi-4-mini capisce peggio.
- «Grave» = **modello OPPURE regola nel codice** (categoria + direzione + parole chiave): 6 casi gravi su 7,
  0 falsi allarmi su quel campione.
- Simbolo: obbligare il modello a scegliere tra le etichette della fonte lo fa sbagliare quando l'etichetta è
  sbagliata (4 declassamenti di Tesla etichettati BNP.PA). Libero, indovina; va **verificato nel codice**.
- Bitdefender (oltre a Defender) ha messo in quarantena llama-server e modello e, per le raffiche di
  `powershell.exe` lanciate da WSL, ha bloccato `wsl.exe`/`wslhost.exe` (fermando la sessione). Ora ci sono
  eccezioni per `D:\llm` (antivirus), `llama-server.exe` e i file di WSL (Advanced Threat Defense).

## Obiettivi

- Ogni notizia raccolta viene classificata entro ~15 minuti, quando il PC e il modello sono disponibili.
- Sentinella: avviso su Telegram per notizia grave, verificata, su un titolo in posizione su un conto reale o, dal
  09/12, in osservazione (segnale d'ingresso di una strategia di un portafoglio reale, ordine d'ingresso aperto).
- Archivio: le classificazioni sono un insieme di dati del laboratorio, con l'istante in cui erano note.
- Il modello occupa la GPU solo quando lavora: libera il resto del tempo (scelta di Matteo).

## Non obiettivi

- Il modello locale **non decide nulla di trading**: non apre, non chiude, non cambia rischi. Al più informa.
- Non sostituisce gli agenti Claude né il News Analyst.
- Niente fonti nuove (l'italiano viene dopo), niente testo degli articoli in questa prima versione.
- Niente avvisi sui portafogli non reali.

## Anti-obiettivi (sarebbe un fallimento anche se «funziona»)

- Una pioggia di avvisi inutili su Telegram.
- SMTrading che si ferma o rallenta quando il PC/modello non c'è.
- Qualcosa che faccia di nuovo intervenire Bitdefender su WSL (niente comandi Windows lanciati da SMTrading o da
  WSL a raffica).
- La GPU occupata sempre.

## Come (scelte prese)

### Lato Windows: modello acceso su richiesta (scelta di Matteo: «C», con llama-swap)

- **llama-swap** (programma open source, un solo eseguibile Windows) in `D:\llm\llama-swap\`, ascolta su
  **127.0.0.1:8091**; alla prima domanda avvia `llama-server` (binari in `D:\llm\llama.cpp-b13082\`, modello
  `D:\llm\models\qwen3-4b-instruct-2507-q4_k_m-unsloth.gguf`, flag della prova) su una porta interna, e lo
  **spegne dopo 10 minuti senza domande**. Config in `D:\llm\llama-swap\config.yaml`, nel repo come esempio
  (`docs/` o `tools/windows/`).
- Avvio automatico all'accesso di Windows con un'**attività pianificata**, nascosta.
- Bitdefender: eccezioni Antivirus + Advanced Threat Defense anche per `llama-swap.exe`.
- Verifiche hash di binari e modello contro le pagine ufficiali (come nella prova).
- **Chi lo installa** (scelta mia): io, con pochi comandi `powershell.exe` una tantum (scaricare, configurare,
  creare l'attività pianificata), mai a raffica; Matteo aggiunge in Bitdefender le eccezioni per `llama-swap.exe`
  (le eccezioni si mettono solo dalla sua interfaccia). Il collaudo completo di SMTrading avviene dopo.

### Lato SMTrading

- **Collegamento «Modello locale»** tra i connettori, spento di default: indirizzo
  `http://host.docker.internal:8091`, nome del modello, tempo massimo per risposta. Stato in salute come gli altri
  connettori (raggiungibile / no), senza allarmi quando il PC è spento.
- **Lavoro ogni 15 minuti** (scelta di Matteo: niente tempo reale) nel worker:
  1. prende le notizie non ancora classificate (dal più recente), al massimo N per giro;
  2. per ognuna chiede al modello la scheda (schema JSON imposto: `simbolo` libero, `tipo` tra 11 categorie,
     `direzione`, `importanza` 1–3, `grave` sì/no, `motivo` ≤10 parole in italiano) con la domanda della prova
     (10 esempi) — **simbolo libero**, poi verificato;
  3. calcola la **regola** «grave» (categoria + direzione + parole chiave) e la **verifica del simbolo**: valido
     se è tra le etichette della fonte o se nel catalogo e citato nel titolo (nome o ticker); i `.MI` col suffisso;
  4. salva la classificazione (nuova tabella, una riga per notizia e versione della domanda/modello: id
     notizia, modello, versione, campi, grave_modello, grave_regola, simbolo_verificato, istante).
  Se il modello non risponde: il giro finisce subito, senza errori rumorosi; le notizie restano in coda per il
  giro dopo. Le notizie raggruppate come stessa storia (stesso `title_key`) si classificano una volta.
- **Sentinella**: dopo ogni giro, per ogni notizia nuova con (grave_regola OPPURE grave_modello su un titolo che non
  è un'opinione — domanda, stima di valore, commento: `rules.final_grave`, dal 09/12) E simbolo
  verificato E titolo in posizione o in osservazione su REA o RIT → un avviso Telegram (titolo, portafoglio,
  posizione e suo risultato, tipo, motivo, link, «informazione, non un ordine»). La prima riga dice quale caso:
  «📌 IN PORTAFOGLIO · REA · 10 TSLA» (posizione aperta, qty ≠ 0, su un conto reale) oppure, dal 09/12 (richiesta di
  Matteo), «👀 IN OSSERVAZIONE · REA · segnale d'ingresso STR-406 (scatterebbe ora | scattato alla chiusura)» /
  «… · ordine d'ingresso aperto» con la riga «Da tenere presente per l'ingresso: non è in posizione su un conto
  reale.». **In osservazione** = non in posizione su un conto reale, ma una strategia di un portafoglio reale mostra
  un segnale d'ingresso sul titolo nei segnali in cache (la risposta di GET /api/signals, `cached_signals`:
  `triggered_closed` o `triggered_now`; la sentinella non fa mai calcolare i segnali: senza cache nessun segnale
  conta) OPPURE c'è un ordine d'ingresso aperto (acquisto non eseguito né annullato, non riduzione, non gamba OCO)
  su un conto reale, letto dal database. Le strategie dei portafogli simulati (Laboratorio) non contano. Un titolo
  in posizione e con un segnale è IN PORTAFOGLIO, con la riga «Anche in osservazione: …». Solo informazione: nessuna
  decisione di trading segue da un avviso. Ogni riga avvisata registra il caso (`avviso_per`: portafoglio |
  osservazione, migrazione 0074), mostrato nella pagina «Elaborazioni GPU». **Al massimo un avviso per titolo ogni 6
  ore**, qualunque sia il caso:
  le altre notizie gravi sullo stesso titolo in quelle 6 ore (la stessa storia scritta da più fonti, come i 4
  titoli su BNP che declassa Tesla) si aggiungono come righe al riepilogo del giro successivo, senza un nuovo
  avviso. Notizie con `published_at` più vecchio di 24 ore (recuperi dopo uno spegnimento) non avvisano: vanno
  nell'archivio e basta. Di notte (23–07) l'avviso arriva silenzioso, come gli altri messaggi.
- **Sentinella cieca**: se il modello non risponde da più di **2 ore a mercato aperto** (borsa USA o Milano), un
  solo avviso «🟡 sentinella notizie ferma: modello locale non raggiungibile da …» nel controllo di salute già
  esistente (`backend/src/smtrading/sentinel/`), e uno «di nuovo attiva» quando torna. A mercati chiusi nessun
  avviso.
- **Nota su RIT**: oggi non raccogliamo notizie italiane, quindi la sentinella su RIT scatterà di rado finché non
  arrivano le fonti italiane (passo successivo).
- **Archivio / laboratorio**: un insieme `notizie_classificate` nei dati del laboratorio. *Istante in cui è nota*
  (scelta mia, vedi «Scelte fatte»): `max(published_at, first_seen_at) + 15 minuti`, **uguale per le notizie nuove
  e per quelle recuperate**: la classificazione dipende solo dal titolo, e il modello (uscito a luglio 2025) non
  conosce i fatti del 2026, quindi non porta informazioni dal futuro. Così il **recupero delle ~4.500 notizie
  passate** (di notte, a basso ritmo) serve davvero ai backtest da febbraio in poi. Il laboratorio vede **una sola
  versione** (domanda + modello) per volta, quella corrente: cambiando versione si riclassifica tutto l'archivio di
  notte e la versione vecchia resta in tabella ma fuori dal laboratorio.
- **Portale: area riservata «Elaborazioni GPU»** (aggiunta di Matteo, 08/12): pagina propria, solo admin, voce
  nel menu laterale, pensata come casa di questa e delle future elaborazioni sulla GPU locale (una scheda per
  lavoro). Mostra: stato del modello locale (raggiungibile, acceso o a riposo, modello e versione, ultima
  risposta); lavoro di classificazione (ultimo giro, coda, classificate oggi, errori, secondi per notizia);
  sentinella (ultime notizie gravi e avvisi mandati, stato «sentinella cieca»); avanzamento del recupero; filtri
  sulle notizie classificate (tipo, direzione, importanza, titolo).
  **Interruttori** (aggiunta di Matteo, 08/12): uno generale per tutta la funzione e uno per lavoro
  (classificazione, avvisi della sentinella, recupero notturno), con conferma, registrati nelle attività; spento =
  nessun lavoro e nessuna chiamata al modello. Dopo la messa in linea tutto spento finché non lo accendiamo.
- **Fiume dei flussi** e **Lavori notturni** (aggiunta di Matteo, 08/12): nel fiume un nodo «Modello locale (GPU)»
  con i suoi collegamenti (notizie → classificazione → sentinella/Telegram, archivio del laboratorio) e i conteggi
  come gli altri; nella pagina dei lavori notturni il recupero delle notizie passate (e la riclassificazione al
  cambio di versione) con finestra, stato e ultimo esito.

## Cosa resta al costruttore

- Nome e forma della tabella, migrazione, indici.
- Domanda esatta (partire da `classify.py` della prova, giro 2, ma col simbolo libero).
- Parole chiave della regola (partire da quelle della prova), N per giro, tempi massimi.
- Come gli agenti vedono le classificazioni (MCP per News Analyst / Risk Manager): seconda fase, non ora.

## Scelte fatte da me (da controllare)

- Istante «nota» delle classificazioni = pubblicazione/prima vista + 15 minuti, anche per il recupero; una sola
  versione visibile al laboratorio.
- Avvisi: massimo uno per titolo ogni 6 ore; notte silenziosa; niente avvisi per notizie con più di 24 ore.
- Sentinella cieca: avviso dopo 2 ore di modello irraggiungibile a mercato aperto.
- Installazione Windows fatta da me con pochi comandi una tantum; eccezioni Bitdefender da Matteo.

## Approcci considerati

- **Accensione del modello**: A sempre acceso (semplice, GPU occupata), B a orari (niente sentinella in tempo
  utile), **C su richiesta con llama-swap (scelto)**; varianti di C scartate: modalità «router» di llama.cpp (più
  nuova, spegnimento per inattività incerto) e un nostro programma Windows (codice da mantenere, più sospetto per
  Bitdefender).
- **Frequenza**: immediata (modello quasi sempre acceso in borsa) vs **ogni 15 minuti (scelta)**.
- **Modello**: **Qwen3-4B-Instruct-2507 (scelto)**, Gemma 3 4B, Phi-4-mini.
- **Simbolo**: tra le etichette della fonte (eredita gli errori) vs **libero + verifica nel codice (scelto)**.
