# Notizie: ripasso con il modello nuovo e lettura arricchita (design, 10/12/2026, approvato da Matteo il 10/12)

## Perché

Matteo, 10/12: «prendiamo l'occasione per … ripassare tutte le notizie con il nuovo modello valutato come il migliore …
ed eventualmente integrarle con qualcosa di utile». Il motivo è la scheda RTX 5060 Ti 16 GB, che arriva l'11/12: un
modello da circa 14B al posto del 4B dovrebbe leggere meglio. Le quattro aggiunte le ha scelte Matteo: riassunto in
italiano, tutti i titoli coinvolti, notizie uguali raggruppate, lettura dell'articolo intero.

Base: spec `2026-12-08-notizie-modello-locale-design.md` (classificazione, sentinella, recupero notturno). La
preparazione della scheda è sul branch `feat/gpu-rtx-pronti`: scelta del modello per lavoro, valutazione `newsllm-valuta`
e checklist dell'arrivo.

## Obiettivi

1. **Ripasso.** Si sceglie il modello migliore con la valutazione. Poi si riclassifica tutto l'archivio: oggi 5161
   notizie, più quelle che arrivano nel frattempo.
   - Ogni classificazione porta già `model` e `version`: le nuove righe si affiancano alle vecchie, che restano per il
     confronto.
   - È «corrente» la riga della versione più recente. È quella che leggono gli strumenti degli agenti, la sentinella,
     il podcast e la pagina GPU.
   - Il ripasso gira nella finestra notturna del recupero (00:30–06:30), dopo le notizie nuove e le arretrate, e
     riprende da dove si era fermato. A ripasso finito, il recupero normale usa il modello nuovo.
   - Le notizie vecchie ripassate non mandano avvisi: vale la stessa regola del recupero arretrato.
2. **Riassunto in italiano.** Una riga di al massimo 200 caratteri che dice cosa è successo e perché conta. Il motivo
   resta separato.
   - Lo vedono gli strumenti degli agenti (`get_news*`), gli avvisi Telegram della sentinella (al posto del titolo
     inglese, con il titolo originale sotto) e il podcast.
3. **Tutti i titoli coinvolti.** Una lista di titoli, ciascuno con ruolo (principale, concorrente, fornitore, cliente,
   acquirente, acquisito, citato) e la sua direzione.
   - Ogni titolo passa per la stessa validazione del simbolo che si usa oggi: catalogo e alias, mai inventato. Quelli
     che non si risolvono vengono scartati e contati.
   - Gli strumenti degli agenti trovano una notizia anche cercando un titolo secondario.
   - Gli avvisi della sentinella partono solo dal titolo principale, oppure da un secondario con direzione negativa,
     grave e in portafoglio. Il secondo caso è segnato «indiretto».
4. **Notizie uguali raggruppate.** Lo stesso fatto ripreso da più fonti diventa un solo «fatto», con il numero di fonti
   e la prima fonte.
   - Primo passo deterministico: chiave del titolo normalizzato e stesso simbolo entro 48 ore.
   - Poi il modello conferma o smentisce le coppie dubbie, scelte da una somiglianza fra titoli. Non si usano
     incorporamenti (embedding) finché non servono.
   - Agenti e avvisi vedono un fatto una volta sola. Una notizia grave ripresa da altre fonti non ri-avvisa.
5. **Articolo intero.** Si legge dove la fonte lo dà in modo lecito via API:
   - Alpaca/Benzinga con `include_content` (verificare piano e condizioni);
   - Finnhub con `summary`;
   - nessuno scraping delle pagine di Yahoo, RSS o GDELT.

   Il testo viene ripulito dall'HTML e tagliato a una lunghezza che il modello regge (da decidere con la valutazione). Si
   conserva quanto basta per rileggere, non l'articolo integrale se le condizioni della fonte non lo permettono. Senza
   testo si classifica dal titolo, come oggi.

## Non obiettivi

- Il modello locale non decide operazioni: legge, riassume, raggruppa e avvisa.
- Nessuna nuova fonte di notizie in questo lavoro. Le fonti italiane sono un lavoro separato.
- Gli embedding e la ricerca per somiglianza («le altre volte che …») sono un passo successivo.

## Vincoli

- Si lavora con lo stesso consumo di GPU e con il pannello «Adesso» della pagina GPU, che mostra il ripasso come lavoro a
  sé con l'avanzamento.
- Interruttore per il ripasso sulla pagina GPU (solo amministratore), spento di default.
- Le classificazioni nuove si scrivono solo se il JSON è valido. In caso di errore resta corrente la riga vecchia.
- Il cambio di modello corrente passa dalla valutazione: si fa solo se il nuovo modello non peggiora su «grave» e
  sul simbolo rispetto al 4B.
- La memoria della scheda è 16 GB: contesto e lunghezza del testo si scelgono con la valutazione.
- Istruzioni degli agenti (§C22 e strumenti notizie) aggiornate e pubblicate con `publish_docs`.

## Approcci considerati

- **A. Un solo passaggio per notizia che fa tutto** (classificazione, riassunto, titoli coinvolti), con il
  raggruppamento a parte. Scelto: una sola chiamata al modello per notizia, prompt unico versionato.
- B. Passaggi separati per ogni aggiunta. Scartato: tre volte le chiamate, versioni da tenere allineate.
- C. Ripasso solo delle notizie recenti. Scartato: Matteo vuole tutto l'archivio, che serve al Laboratorio.

## Lasciato a chi costruisce

Schema delle tabelle (colonne nuove o tabella dei titoli coinvolti e dei fatti), formato del prompt, soglie di
somiglianza, ordine dei passi. Questo lavoro parte dopo l'unione di `feat/gpu-rtx-pronti` (stessi file in
`newsllm/`), e il ripasso vero parte dopo l'arrivo della scheda e la valutazione.
