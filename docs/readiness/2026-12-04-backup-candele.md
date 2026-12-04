# Backup senza candele e copia mensile — prova del 04/12/2026

Decisione di Matteo (04/12, punto 4 del [controllo dati](2026-12-04-controllo-dati.md)): il backup notturno resta
piccolo, le candele hanno una copia a parte una volta al mese. Codice nel ramo `feat/backup-candele`, **non in linea**.

## Cosa cambia

- **Backup notturno (03:30):** tutto come prima, tranne i dati di `price_ticks`, `bars_1m` e `bars_1d` (tutte le
  partizioni). Le tabelle restano nel file, vuote, così il ripristino le ricrea. Notizie, dati macro, sentiment,
  mercati di previsione, calendari e avanzamento del recupero restano nella copia di ogni notte. Le 42 copie
  (30 giornaliere + 12 mensili) e Paperclip non cambiano.
- **Copia mensile delle candele:** il 1° del mese alle 04:45, e subito al primo avvio dopo la messa in linea.
  `bars/bars-AAAAMMGG-HHMM.dump` con `.sha256` nelle stesse due cartelle (D: e OneDrive). Si tengono **le ultime 3**.
  Contiene solo i dati, caricati attraverso la tabella madre, quindi ogni riga torna nella partizione giusta anche se
  nel frattempo le partizioni sono cambiate. Una copia non riuscita o parziale manda un messaggio Telegram e si
  riprova una volta dopo il backup della notte successiva.
- **«Salute del sistema» → Backup:** nuova riga «Candele (copia mensile)» (data, nome, dimensione, esito) e, per
  ogni cartella, quante copie delle candele ci sono e quanto pesano. È **attenzione** se la copia non è mai stata
  fatta, se l'ultima non è riuscita o se la più recente riuscita ha più di 33 giorni.
- **Procedura di ripristino:** README, «Backup e ripristino». Prima il backup notturno, poi l'ultima copia delle
  candele (`pg_restore --data-only`). Le candele più recenti della copia le riprende lo storico.

## Prova di ripristino (contenitore usa e getta)

Dump fatti dalla produzione **in sola lettura** con il codice del ramo (`PgRunner.dump` e `dump_bars`). Il
ripristino è stato fatto in un Postgres 16 senza rete, poi contenitore e volume sono stati cancellati.

| | Dimensione | Tempo |
|---|---|---|
| Backup notturno con le nuove regole | **9 MB** (era 663 MB alle 03:30) | 1,4 s dump, 2 s ripristino |
| Copia delle candele | **1,35 GB** | 261 s dump, 436 s ripristino |

Conteggi: produzione letta in sola lettura, confrontata con il database ripristinato dopo il notturno più le candele.

| Tabella | Produzione | Ripristino |
|---|---|---|
| schema (alembic) | 0064 | 0064 |
| portafogli / ordini / esecuzioni / posizioni | 35 / 400 / 257 / 39 | uguali |
| strumenti / `price_backfill` | 4.883 / 9.764 | uguali |
| notizie / macro / sentiment / previsioni / calendari | 655 / 79 / 47 / 699 / 306 | uguali |
| `bars_1d` (di cui riserva) | 15.085.682 (3.933.242) | uguali |
| `bars_1m` prima delle 09:00 UTC | 80.582.696 | uguale |
| `bars_1m` in tutto | 80.583.301 | 80.583.240 (61 minuti scritti dopo la copia) |
| `price_ticks` | 3.675.816 | 0 (esclusi per scelta: copia mensile a parte) |
| partizioni | 35 | 35 |

**Esito: OK.**

## Partizioni «di riserva»: spostamento pronto, da lanciare

`python -m smtrading.storico.repartition` (`backend/src/smtrading/storico/repartition.py`). Senza `--apply` mostra
solo il piano. Con `--apply`, per ogni tabella: stacca la partizione di riserva e la rinomina `_default_old`, crea
una riserva nuova vuota e le partizioni mancanti (mesi per `bars_1m`, anni per `bars_1d`), sposta le righe a lotti
(7 giorni per i minuti, un anno per i giornalieri; ogni lotto è una transazione a sé) e alla fine elimina la tabella
vecchia vuota. Si può rilanciare: riparte da dove si è fermato. Un nuovo lancio sposta anche le righe vecchie che
arrivassero dopo nella riserva.

**Provato sulla copia ripristinata** (stessi dati della produzione): `bars_1d` 3.933.242 righe in 43 s, 29 anni;
`bars_1m` 20.282.229 righe in 204 s (~107.000 righe/s), 40 mesi. Totali identici prima e dopo, riserve vuote,
partizioni da 35 a 104. **In produzione si stima 5–10 minuti** (disco condiviso con il resto, `max_wal_size` di
fabbrica). Durante lo spostamento le candele ancora da spostare non si vedono nelle letture: va fatto di notte,
con agenti fermi e senza il recupero dello storico in corso.

```bash
docker compose stop worker                     # niente recupero dello storico nel frattempo (agenti già fermi)
docker compose run --rm --no-deps --entrypoint python backup -m smtrading.storico.repartition            # piano
docker compose run --rm --no-deps --entrypoint python backup -m smtrading.storico.repartition --apply    # ~10 min
docker compose up -d worker
```

Dopo lo spostamento conviene una copia delle candele nuova (la fa da sola il 1° del mese; non serve rifarla subito,
perché la copia si ripristina comunque attraverso la tabella madre).
