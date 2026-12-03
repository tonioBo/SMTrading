# Storico dei prezzi nel database: progetto

Data: 02/12/2026. Richiesta di Matteo: «questi prezzi vanno a finire sul db anche come storico? … ha senso, anche perché in futuro potremo esporre funzioni API o nel MCP per il recupero dello storico».

## Perché

Oggi nessun prezzo finisce nel database:
- i prezzi restano 5 secondi in Redis;
- le candele restano da 1 minuto a 6 ore;
- ogni prova storica, indicatore o strumento degli agenti riscarica tutto dai fornitori.

Ne seguono tre problemi:
- chiamate continue ai fornitori, con limiti esauriti (vedi il caso di Yahoo del 02/12);
- dipendenza da fornitori non ufficiali;
- nessuna base dati propria per un futuro Neurograph (oggi Sestante) in casa.

## Decisioni di Matteo (02/12)

1. **Cosa:** tutto. Ogni prezzo ricevuto, le candele al minuto e le candele giornaliere.
2. **Passato:** si recuperano 10 anni di candele giornaliere e 1 anno di candele al minuto.
3. **Chi legge:** solo uso interno.
   - SMTrading: prove storiche e indicatori.
   - Gli agenti, con uno strumento MCP per lo storico.
   - Neurograph, sempre e solo con l'invio standard da SMTrading: nessun accesso diretto al database e nessuna chiamata da Neurograph verso SMTrading (Matteo, 02/12).
   - Nessuna ridistribuzione a terzi: i termini dei fornitori lo vietano.

## Obiettivi

- Tre tabelle su Postgres 16, quello già in uso. Lo spazio libero è di 805 GB.
  - `price_ticks`: ogni prezzo accettato dal router, quindi già passato dal controllo di qualità. Contiene simbolo, istante, denaro, lettera, ultimo prezzo, volume se c'è, e fornitore.
  - `bars_1m`: candele al minuto, con simbolo, inizio, apertura, massimo, minimo, chiusura, volume e fornitore.
  - `bars_1d`: candele giornaliere, con gli stessi campi.
- **Scrittura dei prezzi senza rallentare il percorso dei prezzi:**
  - si raccolgono in memoria e si scrivono a blocchi ogni pochi secondi con COPY;
  - un prezzo uguale al precedente dello stesso simbolo non si scrive.
- **Candele al minuto per ogni simbolo seguito:**
  - dove il flusso in tempo reale le dà, si prendono da lì (Alpaca, cripto);
  - altrimenti si costruiscono dai prezzi raccolti.
- **Candele giornaliere** per tutto il catalogo, circa 900 strumenti, chieste ogni sera dopo la chiusura del mercato.
- **Recupero del passato** di notte, lento, nei limiti dei fornitori.
  - Si riprende da dove si era fermato, simbolo per simbolo.
  - Lo stato del recupero è visibile nel portale.
  - Fornitori: Alpaca per gli USA (candele al minuto con il flusso IEX), cripto dagli scambi, Yahoo e Twelve Data per Europa e cambi.
- **Lettura:**
  - il router chiede prima al database le candele chiuse e va dai fornitori solo per i buchi o per la candela in corso;
  - le prove storiche leggono dal database.
- **Nuovi strumenti MCP:**
  - `get_price_history(symbol, timeframe 1m|1d, da, a)`, con limite di righe;
  - opzionale `get_ticks(symbol, da, a)`, con finestra massima breve.
- **Neurograph riceve lo storico con il connettore standard degli invii**, lo stesso di esportazione notturna, barre1m, portafoglio e raccolta:
  - `POST {SMT_NEUROGRAPH_EXPORT_URL}/storico/{tipo}/{giorno}` con `Authorization: Bearer`, `X-SMT-Export-Id`, `X-SMT-Rows` e JSON Lines;
  - un giorno è segnato come inviato solo dopo la conferma 200 o 201, e un nuovo tentativo è sempre sicuro;
  - i tipi sono `1d`, `1m` e `prezzi`, e quali mandare si sceglie dalla pagina Neurograph;
  - l'invio parte di notte; il passato si manda a pezzi, un giorno per volta;
  - SMTrading resta l'unico che chiama: nessun accesso di Neurograph al database e nessuna interfaccia di lettura per lui.
- **Spazio e manutenzione:**
  - tabelle divise per mese;
  - stima: prezzi 30-40 GB l'anno, candele al minuto circa 5 GB l'anno, giornaliere trascurabili;
  - nella pagina dei servizi, spazio usato e righe del giorno;
  - copie di sicurezza: i prezzi esclusi dalla copia notturna pg_dump, perché troppo grandi, con una copia mensile a parte delle partizioni chiuse.

## Non obiettivi

- Nessuna vendita o ridistribuzione dei dati.
- Nessun cambio al percorso degli ordini: i controlli prima dell'ordine usano ancora il prezzo fresco.
- Nessuna nuova fonte a pagamento.

## Cosa non deve succedere

- Il percorso dei prezzi rallenta o perde prezzi perché il database è lento. Se la scrittura resta indietro, si scartano i prezzi più vecchi e si avvisa; il percorso dei prezzi non si blocca.
- Il recupero del passato consuma i limiti dei fornitori di giorno: si fa solo a mercati chiusi, con un tetto di chiamate.
- La copia notturna diventa enorme o lenta.

## Approcci considerati

1. **Postgres con tabelle divise per mese (scelto).** È il database che c'è già, con le stesse copie e la stessa manutenzione. Regge bene qualche miliardo di righe se diviso per mese e con indice (simbolo, istante).
2. **TimescaleDB**, un'estensione di Postgres. Comprime meglio, ma serve cambiare l'immagine del database in esercizio: rischio non necessario adesso, si può passare in seguito.
3. **File Parquet su disco.** Ottimi per l'analisi, ma senza interrogazioni semplici dal router e dagli strumenti; utili più avanti come esportazione per Neurograph.

## Lasciato a chi costruisce

- Nomi precisi, dimensione dei blocchi di scrittura, ordine di recupero dei simboli.
- Quale fornitore usare per simbolo e periodo, nei limiti dei termini.
- Come lo storico si combina con la «raccolta» di Luca, che già manda le barre sopra il minuto scaricate: per esempio la raccolta copre le barre in giornata e lo storico il recupero del passato, senza doppi.
- Voci di roadmap e glossario, mappa del Fiume con il nuovo nodo «Storico prezzi», istruzioni degli agenti. Le istruzioni degli agenti solo con il sì di Matteo.
