# Scheda «prima dei conti» — design

Uso n. 7 della lista `docs/idee/2026-12-09-usi-scheda-video-16gb.md` («Calendario dei risultati: scheda "prima dei
conti" per ogni titolo in portafoglio il giorno prima della trimestrale»), approvato da Matteo l'11/12 insieme agli usi
4–9: **costruito ora, acceso solo dopo le prove dei modelli** (il banco prova di `feat/banco-prova-modelli`).

## Intento

Il giorno prima che una società in un portafoglio reale pubblichi i conti, il modello locale prepara una scheda in
italiano con quello che serve sapere entrando nella trimestrale: quando escono, cosa si aspetta il mercato, come sono
andate le ultime sorprese, cosa dicono le notizie e i documenti recenti, quanto sono lontani stop e obiettivo della
posizione, i rischi principali. **Prepara e segnala, non decide**: nessun ordine, nessun consiglio formulato come
ordine, nessuna nuova scrittura su ordini o rischio.

## Quali titoli

- **In posizione**: posizioni aperte (qty ≠ 0) sui portafogli reali (`real_money_portfolio_ids`, REA, RIT…).
- **In osservazione**: titoli con un ordine d'ingresso in attesa su un portafoglio reale (acquisto, stato eseguibile,
  non reduce-only, non gamba OCO, ruolo `entry` o vuoto: la stessa regola della sentinella notizie). Le «proposte»
  come tabella a sé non esistono in SMTrading.
- **Nelle liste d'osservazione degli agenti** (decisione di Matteo dell'11/12): i simboli delle watchlist di tutti gli
  agenti, dopo i due gruppi sopra.

Ordine di priorità: in posizione, poi ordini d'ingresso, poi liste; ogni simbolo una volta sola; al massimo
`MAX_TITOLI` = 60 simboli (lo stesso tetto di `get_digest`): il taglio tocca solo le liste.

## Quando

Lavoro del worker «prima dei conti», un giro ogni 5 minuti; lavora solo **dalle 18:15 alle 23:00 (Roma)** nei giorni
feriali (orario confermato da Matteo l'11/12). Cerca nel calendario dei risultati gli eventi con data **dopo oggi e fino al prossimo giorno feriale** (il
venerdì: sabato, domenica e lunedì). Una scheda per (titolo, data dei conti), preparata una volta; se il modello non
risponde, la scheda esce comunque con i soli fatti e la sintesi viene ritentata ai giri successivi (al massimo 3
tentativi).

## Fonti (nessuna fonte esterna nuova)

| Dato | Fonte | Perché è ammessa |
|---|---|---|
| Data, ora (prima dell'apertura / dopo la chiusura), consenso EPS e ricavi | `router.get_calendar`, la stessa fonte di `get_earnings_calendar` (Finnhub, Yahoo) | già usata dagli agenti, alle condizioni già accettate per SMTrading |
| Sorprese passate (EPS effettivo contro stimato) | stessa chiamata, un anno indietro (Finnhub dà anche il passato); in mancanza la tabella `calendar_events` (storico dei dati) | dati già in casa |
| Notizie recenti | `news_items` + `news_classifications` (letture del modello locale, versione corrente), 14 giorni | dati già in casa |
| Documenti recenti | depositi SEC già in `calendar_events` (kind `filing`, scritti da `get_company_filings`, EDGAR) + le schede dei documenti dell'uso n. 6 tramite l'aggancio sotto | dati già in casa; EDGAR è una API pubblica aperta, già usata con User-Agent generico |
| Posizione, stop, obiettivo | `positions`, ordini di protezione aperti (`stop_loss`, `take_profit`), prezzo dalla cache delle quotazioni (nessuna chiamata) | dati di SMTrading |

Il lavoro non chiama nessun sito nuovo.

### Aggancio all'uso n. 6 (documenti societari)

`primadeiconti/documenti.py::documenti_recenti(session, symbol, giorni)` importa al momento della chiamata
`smtrading.documenti.schede.schede_recenti` (costante `AGGANCIO`) e restituisce `[]` se il modulo o la funzione non ci
sono o se sollevano errori. Contratto atteso dall'uso n. 6:

```python
async def schede_recenti(session: AsyncSession, symbol: str, *, giorni: int) -> list[dict]:
    # ogni dict: {"titolo": str, "data": "YYYY-MM-DD", "tipo": str | None, "sintesi": str | None, "link": str | None}
```

Se al merge il modulo dell'uso n. 6 ha un altro nome, basta cambiare `AGGANCIO`.

## Cosa produce

**Fatti** (scritti dal codice, ogni numero copiato dalla fonte): data e ora dei conti, consenso, ultime 4 sorprese
(con la sorpresa in % calcolata dal codice), notizie (titolo, data, tipo, direzione, grave, motivo del modello),
documenti, per ogni portafoglio: quantità, prezzo medio, prezzo, risultato %, stop e obiettivo con distanza %.

**Stop di ogni portafoglio solo al suo agente** (decisione di Matteo dell'11/12). La scheda si prepara una volta per
simbolo e la leggono più agenti, quindi:
- il modello **non vede nessun dato di portafoglio** (posizioni, stop, obiettivi, ordini d'ingresso, liste):
  `modello.fatti_testo` li toglie, e siccome ogni numero della sintesi deve stare nei fatti dati al modello, la sintesi
  non può contenere la distanza dallo stop di nessun portafoglio;
- `get_earnings_brief` calcola **al momento della chiamata** le posizioni (con stop, obiettivo e distanze, dal prezzo
  della cache) solo sui portafogli reali dell'agente che chiama (`fatti.posizioni`), filtra gli ordini d'ingresso ai
  suoi portafogli e aggiunge le sue liste (`liste`); i titoli solo in lista non hanno stop;
- la copia salvata della scheda tiene le posizioni di tutti i portafogli reali solo per il messaggio Telegram a
  Matteo.

**Sintesi del modello** (JSON `{notizie, documenti, rischi: [..]}`), in italiano: cosa dicono notizie e documenti, i
rischi principali verso la trimestrale. Controlli in codice:
- ogni numero scritto dal modello deve comparire nei fatti che gli sono stati dati (confronto normalizzato: virgola e
  punto, segno e `%` ignorati); un campo con un numero non verificato viene scartato (un rischio alla volta);
- frasi che suonano come ordini («compra», «vendi», «chiudi la posizione», «alleggerisci», «conviene»…) vengono
  scartate;
- un secondo tentativo con il motivo dello scarto; poi restano i soli fatti, con l'esito scritto nella scheda.

**Uscite**:
- MCP `get_earnings_brief(symbol?)` (sola lettura): le schede preparate (ultimi 4 giorni) dei titoli che l'agente ha in
  un suo portafoglio reale, con un ordine d'ingresso lì o in una sua lista; posizioni e stop calcolati alla chiamata
  solo per i suoi portafogli (vedi sopra); una scheda senza nulla dell'agente non viene mostrata. Più lo stato del
  lavoro (`spento`, `nessun modello scelto`, `nessun titolo da seguire`, …). Ruoli: Portfolio Manager, Risk
  Manager, Market Analyst, News Analyst (gli stessi di `get_earnings_calendar`).
- Telegram (facoltativo, interruttore a sé spento): un messaggio per scheda «📅 PRIMA DEI CONTI · AAPL · gio 11/12, dopo
  la chiusura», categoria `live`, origine `system:gpu`, mai suonante di notte, chiuso da «Informazione, non un ordine.»

Le schede vivono in `app_settings` (`primadeiconti.schede`, potate dopo 4 giorni), lo stato in `primadeiconti.stato`:
**nessuna migrazione**.

## Interruttori e modello (pagina «Elaborazioni GPU»)

- `prima_dei_conti` (spento per default): il lavoro; dipende anche dall'interruttore generale `modello`.
- `prima_dei_conti_telegram` (spento per default): l'invio su Telegram.
- Modello del lavoro `prima_dei_conti`: **non scelto per default** (nessun ripiego sul modello di un altro lavoro). Senza
  modello il lavoro non fa nulla e lo stato dice «nessun modello scelto». La scelta è nella scheda «Modelli» della
  pagina, con la voce «— nessuno —».

## Testo proposto per le istruzioni degli agenti (da pubblicare a cura di chi gestisce `docs/paperclip-agents`)

> **get_earnings_brief** (PM, RM, Market Analyst, News Analyst). La sera prima dei conti di un titolo in posizione o
> con un ordine d'ingresso su un conto reale, o in una tua lista d'osservazione, il modello locale prepara una «scheda prima dei conti»: data e ora,
> consenso, sorprese passate, notizie e documenti recenti, distanza di stop e obiettivo (solo dei tuoi portafogli),
> rischi. Leggila nel ciclo
> della sera e del mattino quando un titolo del tuo portafoglio ha i conti entro un giorno (`get_earnings_calendar`).
> I numeri vengono dalle fonti e sono controllati; la sintesi è l'opinione di un modello piccolo: verificala prima di
> usarla. È un'informazione, mai un segnale d'ordine: le decisioni restano tue e passano per le regole di sempre.

## Prove

- Unità (senza DB): finestra «giorno prima» (venerdì → lunedì), ora dei conti, sorpresa %, controllo dei numeri,
  scarto delle frasi da ordine, prompt e schema, testo Telegram (lunghezza), aggancio documenti assente/presente/rotto,
  distanza stop/obiettivo.
- Integrazione (Postgres/Redis di testcontainers, router e modello finti): impostazioni (default spento, modello non
  scelto), lavoro spento / senza modello (stato, nessuna chiamata), scheda completa con sintesi, sintesi scartata,
  modello irraggiungibile (scheda coi fatti), Telegram solo con l'interruttore, una volta; strumento MCP con filtro per
  portafoglio; rotte della pagina GPU.

## Decisioni dell'11/12 (Matteo), risolte su `feat/uso7-decisioni`

1. **Orario** 18:15–23:00 (Roma): resta così.
2. **Titoli**: anche i simboli delle liste d'osservazione degli agenti (prima le posizioni, poi gli ordini d'ingresso,
   poi le liste; ogni simbolo una volta; tetto 60).
3. **Distanza dallo stop**: ogni agente vede solo quella dei propri portafogli. Il modello non riceve più alcun dato di
   portafoglio; `get_earnings_brief` aggiunge alla lettura le posizioni (con stop) dei soli portafogli dell'agente che
   chiama. I titoli solo in lista non hanno stop.

Prove aggiunte: fatti per il modello senza dati di portafoglio (unità e richiesta reale al modello finto), testo con le
liste; titoli delle liste dopo quelli in posizione, senza doppioni, col tetto; lettura MCP con lo stop dei soli propri
portafogli (un agente che ha solo l'ordine d'ingresso non vede lo stop dell'altro portafoglio), stop letto alla
chiamata, scheda di un titolo in lista solo all'agente della lista e senza stop.
