# Proposta: righe per le istruzioni degli agenti sulle nuove fonti di dati (fase 1) (applicata)

Applicata: le righe sono nelle istruzioni dei ruoli e nell'appendice dal 01/12/2026. Il testo sotto resta come storico.

Da approvare da Matteo prima della pubblicazione (spec `docs/superpowers/specs/2026-12-01-smtrading-nuove-fonti-dati-design.md`).
Questo file **non** viene caricato come istruzione (il caricamento prende solo `README.md`, `00-regole-comuni.md` e i file
`NN-<ruolo>.md`): le righe sotto entrano nei file dei ruoli solo dopo il sì, insieme alla messa in linea ad agenti fermi.

Strumenti nuovi, tutti in sola lettura: `get_economic_calendar` (calendario economico della settimana), `get_company_filings`
(documenti ufficiali e numeri di bilancio delle società USA), `get_macro` (quadro economico USA e area euro). Le righe sono
generiche: niente simboli, soglie o portafogli fissi; i valori arrivano da SMTrading a ogni ciclo.

## 03 · Risk Manager (`docs/paperclip-agents/03-risk-manager.md`)

Nell'elenco «Tool:» della sezione «Cosa puoi e non puoi fare in SMTrading», dopo `get_news`:

```
`get_economic_calendar`, `get_company_filings`, `get_macro`,
```

Nel ciclo di valutazione di una proposta, dopo il punto 8 (`get_earnings_calendar`), un punto in più:

```
8-bis. `get_economic_calendar` con `currency` = la valuta dello strumento (per le crypto `USD`), `min_importance` `high`,
   da oggi alla fine dell'orizzonte del trade (solo la settimana in corso): un dato «alta importanza» prima dell'uscita
   prevista va scritto nella valutazione con data e ora di Roma, e la perdita allo stop va valutata come se il prezzo
   potesse saltare lo stop all'uscita del dato. Non è un veto da solo. Se lo strumento non risponde, scrivilo e prosegui.
```

## 05 · Market Analyst (`docs/paperclip-agents/05-market-analyst.md`)

Nei «Tool consentiti», riga «Mercato», dopo `get_news`:

```
  `get_economic_calendar`, `get_company_filings`, `get_macro`
```

Nell'analisi, dopo `get_regime`:

```
   - `get_macro` (una volta per ciclo, non per simbolo): il contesto di tassi, curva, inflazione e spread della regione dello
     strumento (`us` per USA e crypto, `euro` per l'Europa). Riporta nell'analisi solo le serie che cambiano il quadro, con
     valore e data; è contesto, non un segnale. La parte USA può essere «non configurato»: scrivilo e prosegui.
   - `get_economic_calendar` (`min_importance` `medium`) per gli eventi della settimana sulla valuta dello strumento: data e
     ora di Roma nell'analisi, accanto agli eventi di `get_forecast`.
```

## 02 · Portfolio Manager (`docs/paperclip-agents/02-portfolio-manager.md`)

Nell'elenco «Tool:», dopo `get_dividends`:

```
`get_economic_calendar`, `get_company_filings`, `get_macro`,
```

Al punto 8 «Eventi societari», in coda:

```
   Per le azioni USA guarda anche `get_company_filings` (ultimi 8-K e Form 4) e, per tutti, `get_economic_calendar` con
   `min_importance` `high` sulla valuta dello strumento: un dato importante prima dell'ingresso o dentro l'orizzonte va
   scritto nei rischi della proposta, con data e ora di Roma.
```

## 06 · News Analyst (`docs/paperclip-agents/06-news-analyst.md`)

Nei «Tool consentiti», riga «Notizie ed eventi»:

```
- Notizie ed eventi: `get_news`, `get_earnings_calendar`, `get_dividends`, `get_fundamentals`, `get_economic_calendar`,
  `get_company_filings`, `get_macro`
```

Nella scansione pre-mercato, il punto 4 diventa:

```
4. Agenda macro del giorno: `get_economic_calendar` con `from_date` e `to_date` = oggi e `min_importance` `medium`
   (fonte: ForexFactory, orari di Roma), più il web per i dettagli, con fonte. Gli eventi `high` delle valute dei portafogli
   vanno nell'«AGENDA» con l'ora. Se lo strumento non risponde, usa solo il web e dichiaralo.
```

E una riga in più nella sorveglianza dei simboli:

```
- Per le azioni USA in portafoglio o proposte: `get_company_filings` (predefiniti 8-K, 10-Q, 10-K, Form 4); un 8-K o un
  Form 4 nuovo dall'ultimo ciclo è una notizia con fonte (SEC EDGAR) e data: materiale solo se il contenuto lo è.
```

## 07 · Quant Researcher (`docs/paperclip-agents/07-quant-researcher.md`)

Nei «Tool consentiti», riga «Dati», dopo `get_market_status`:

```
  `get_macro`, `get_company_filings`, `get_economic_calendar`
```

E una riga nelle regole di ricerca:

```
- `get_macro` e `get_economic_calendar` danno il contesto di oggi (tassi, inflazione, eventi della settimana): servono a
  descrivere quando una strategia ha lavorato, non a sceglierla; i numeri di `get_company_filings` sono gli ultimi
  pubblicati, non uno storico per i backtest.
```
