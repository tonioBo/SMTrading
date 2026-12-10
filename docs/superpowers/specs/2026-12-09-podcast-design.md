# Podcast audio giornaliero su Telegram — design

Richiesta di Matteo del 09/12 (Telegram, approvata): un podcast audio quotidiano nel gruppo Telegram, «deve
assomigliare in tutto e per tutto ad un podcast anche con aperture, siglette e musichette», voce femminile, «al meglio
delle nostre possibilità attuali». Poi (09/12 19:00): una sezione Podcast completa nella pagina «Elaborazioni GPU».

## Edizioni

| Edizione | Ora (Roma) | Limite | Calendario | Mercati | Conti |
|---|---|---|---|---|---|
| 🇮🇹 Borsa Italiana | 18:00 (chiusura 17:30) | 20:00 | MTA | MTA | eToro / Trading 212 reali (RIT) |
| 🇺🇸 Wall Street | 22:30 (chiusura 22:00) | 22:55 | NYSE | NYSE, NASDAQ | Alpaca reale (REA) |

Solo nei giorni di borsa del calendario dell'edizione (`market_hours.session_on`, chiusure manuali comprese). Entrambe
prima delle 23:00: nessuna ricade nelle ore di silenzio. Un worker che riparte dopo il limite salta il giorno.

## Flusso (`backend/src/smtrading/podcast/`)

1. **Fatti** (`fatti.py`, sola lettura, solo conti reali `real_money_portfolio_ids`): indici (ETF SPY, QQQ, DIA /
   ETFMIB.MI via `router.get_day_changes`), risultato del giorno dei conti dell'edizione (`day_pnl_detail`, come la
   dashboard: al netto dei versamenti), posizioni aperte sui mercati dell'edizione con P&L e stop più stretto, eseguiti
   del giorno, ordini d'ingresso in attesa, segnali dalla cache della pagina «Segnali» (mai ricalcolati), decisioni del
   giorno degli agenti, notizie classificate dal modello locale (prima i titoli nostri, poi le gravi, poi per
   importanza; al massimo 6, una per titolo). Ogni parte che non si legge resta vuota e finisce in `mancanti`.
2. **Narrazione** (`narrazione.py`): il modello locale scrive solo due pezzi *senza numeri*: l'«in breve» d'apertura e
   il racconto delle notizie in italiano. Una risposta con cifre, parole di numeri, markdown, troppo corta/lunga o non
   italiana viene scartata e resta il testo dei modelli. Modello spento o irraggiungibile: solo modelli.
3. **Copione** (`copione.py`): cinque segmenti (apertura → i nostri conti → segnali e decisioni → notizie → chiusura con
   «informazione, non consiglio d'investimento»). Numeri sempre in parole italiane (`parole.py`: «più uno virgola sei
   per cento», «dodici euro e quaranta», nomi dei titoli senza suffissi legali). Didascalia Telegram scritta con le
   cifre.
4. **Voce** (servizio `voce`, container a sé): Kokoro-82M (Apache-2.0) con la voce italiana femminile `if_sara`, su CPU;
   sigle, stacchi e tappeto musicale sintetizzati in codice (numpy, deterministici per edizione e giorno: nessuna
   musica scaricata), ducking sotto la voce, loudness a circa -16 LUFS, MP3 mono 96 kbps. Un episodio di ~3.500
   caratteri: circa 90 s di calcolo, circa 4 minuti di audio.
5. **Invio**: riga `podcast_episodes` (copione, didascalia, MP3, durata, esito) e, se richiesto, riga dell'outbox
   Telegram con `document_meta.kind = audio` inviata con `sendAudio` (titolo «SMTrading · Wall Street · 09/12»,
   interprete «SMTrading»): si ascolta col lettore di Telegram. Origine `system:gpu`, categoria `daily`.

## Pianificazione (`job.py`)

Job del worker dietro il cancello d'avvio, un giro ogni 30 s. Per edizione: dall'ora, in un giorno di borsa, con gli
interruttori `podcast` e `podcast_<edizione>` accesi e Telegram pronto, un episodio; deduplica in `job_runs`
(`podcast.ita` / `podcast.usa`, chiave = data) nella stessa transazione dell'invio. Se il servizio voce non risponde al
primo tentativo non si invia nulla e si riprova dopo 5 minuti; l'ultimo tentativo (il secondo, o uno a meno di 12
minuti dal limite) invia la sola didascalia scritta con la riga «senza voce».

## Portale

`GET /api/podcast` (edizioni, stato della voce), `GET /api/podcast/episodi`, `GET /api/podcast/episodi/{id}/audio`,
`POST /api/podcast/{edizione}/genera {invia, modello}` (admin, in background, 409 se un episodio è già in preparazione;
mai rivendicato in `job_runs`: l'edizione programmata parte comunque). Pagina «Elaborazioni GPU», scheda «Podcast audio
su Telegram»: interruttori (tutto il podcast, ciascuna edizione; accesi di default, indipendenti dal modello locale),
orari, voce installata (una sola: nulla da scegliere), ultimi episodi con lettore, stato e copione, «Genera ora
(prova)» e «Genera e invia» per gli admin; i viewer leggono soltanto.

## Fuori scopo

Più voci o una durata configurabile (oggi una voce sola, durata data dal contenuto: 3–5 minuti), musica vera, un feed
RSS. Nessun ordine viene mai piazzato o modificato.

## Voce: valutazione del 09/12

Confrontate sullo stesso testo, su CPU: Kokoro-82M `if_sara` (circa 1,5 minuti per un episodio di 4 minuti, Apache-2.0),
Coqui XTTS-v2 (circa 11 minuti, licenza CPML non commerciale), Chatterbox Multilingual (circa 30 minuti, sillabe perse).
Scelta di Matteo dopo l'ascolto: **Kokoro**. Nell'immagine `voce` c'è solo Kokoro; l'API accetta un `motore` ma
elenca e usa solo quelli installati. Ritocchi di naturalezza: velocità 0,93, pause fra frasi e paragrafi, leggero
calore (equalizzazione e compressione) sulla voce, uno stacchetto diverso per ogni capitolo.

## Voce sulla scheda video (pronta dal 10/12, da attivare all'arrivo della RTX 5060 Ti)

Stessa immagine `voce` in variante GPU: `onnxruntime-gpu` 1.32.0 (CUDA 13 + cuDNN 9 dai pacchetti `nvidia-*`, supporta le
Blackwell sm_120) al posto di `onnxruntime` CPU (`voce/requirements-gpu.txt`, argomento di build `VARIANTE=gpu`). Senza
l'override l'immagine resta quella CPU di sempre. All'avvio il modello prova CUDA e, se non parte (nessuna scheda vista,
driver o librerie mancanti), ricade da solo sulla CPU; `VOCE_PROVIDER=cpu` forza la CPU. `GET /salute` dice dove gira:
`"provider": "CUDAExecutionProvider"` (scheda) o `"CPUExecutionProvider"`, e in `"provider_nota"` il motivo per cui non è
sulla scheda.

Il giorno dell'arrivo:

1. Driver NVIDIA aggiornato su Windows (serve il ramo ≥ 580 per CUDA 13); Docker Desktop con backend WSL2. Prova:
   `docker run --rm --gpus all ubuntu nvidia-smi` deve mostrare la RTX 5060 Ti.
2. Dalla cartella del progetto: `docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d --build voce`
   (immagine `smtrading-voce:gpu`, circa 3 GB in più per le librerie CUDA).
3. Verifica: `docker compose exec voce python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:8095/salute').read().decode())"`
   → `"provider": "CUDAExecutionProvider"`; nei log (`docker compose logs voce`) la riga «kokoro loaded (…, provider
   CUDAExecutionProvider …)».
4. Tempo: «Genera ora» dal portale e, nei log, la riga «episode …: …s audio, tts …s, total …s» (oggi su CPU circa 90 s
   per un episodio di 4 minuti); da confrontare con le puntate precedenti.
5. Se qualcosa non va: `docker compose up -d voce` torna all'immagine CPU (`smtrading-voce:local`). Se il provider resta
   CPU con l'immagine GPU, il podcast funziona lo stesso: leggere `provider_nota`. Se invece il container non parte
   («nvidia-container-cli: … no adapters were found») Docker non vede la scheda: tornare all'immagine CPU e controllare
   driver e Docker Desktop (punto 1). Provata il 10/12 senza scheda: l'immagine GPU si costruisce, i test passano e, senza
   `gpus`, sintetizza sulla CPU con `provider_nota` «CUDA non avviato».

Con la voce sulla scheda si potranno riprovare voci più naturali (XTTS, Chatterbox: troppo lente su CPU il 09/12), vedi
`docs/idee/2026-12-09-usi-scheda-video-16gb.md`, punto 2.
