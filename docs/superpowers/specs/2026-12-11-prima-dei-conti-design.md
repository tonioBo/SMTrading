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
  come tabella a sé non esistono in SMTrading; le watchlist degli agenti non sono legate a un conto reale e restano
  fuori (si possono aggiungere dopo, se Matteo vuole).

## Quando

Lavoro del worker «prima dei conti», un giro ogni 5 minuti; lavora solo **dalle 18:15 alle 23:00 (Roma)** nei giorni
feriali. Cerca nel calendario dei risultati gli eventi con data **dopo oggi e fino al prossimo giorno feriale** (il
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

**Sintesi del modello** (JSON `{notizie, documenti, rischi: [..]}`), in italiano: cosa dicono notizie e documenti, i
rischi principali verso la trimestrale. Controlli in codice:
- ogni numero scritto dal modello deve comparire nei fatti che gli sono stati dati (confronto normalizzato: virgola e
  punto, segno e `%` ignorati); un campo con un numero non verificato viene scartato (un rischio alla volta);
- frasi che suonano come ordini («compra», «vendi», «chiudi la posizione», «alleggerisci», «conviene»…) vengono
  scartate;
- un secondo tentativo con il motivo dello scarto; poi restano i soli fatti, con l'esito scritto nella scheda.

**Uscite**:
- MCP `get_earnings_brief(symbol?)` (sola lettura): le schede preparate (ultimi 4 giorni), solo per i portafogli a cui
  l'agente ha accesso (le righe dei portafogli che l'agente non vede vengono tolte; una scheda senza portafogli visibili
  non viene mostrata), più lo stato del lavoro (`spento`, `nessun modello scelto`, …). Ruoli: Portfolio Manager, Risk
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
> con un ordine d'ingresso su un conto reale, il modello locale prepara una «scheda prima dei conti»: data e ora,
> consenso, sorprese passate, notizie e documenti recenti, distanza di stop e obiettivo, rischi. Leggila nel ciclo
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
