# Banco di prova dei modelli locali (11/12/2026)

Matteo, 11/12: «i test servono a tutti gli utilizzi possibili, non solo podcast o notizie»; il modello per ogni uso è
ancora «?». Oggi l'unica misura è `newsllm-valuta` (solo classificazione notizie). Il banco misura i modelli candidati
su **ogni uso di una scheda** (`docs/idee/2026-12-09-usi-scheda-video-16gb.md`, punti 1–21 e 33–45), così dopo il
montaggio della RTX 5060 Ti si sceglie un modello per uso con i numeri.

## Regole

- **Non scrive nulla**: il database è solo letto (una sessione, annullata alla fine), nessun ordine, nessun
  interruttore toccato; i modelli sono chiamati direttamente (llama-swap, servizio voce, ecc.), non dal gateway dei
  connettori. Il risultato va su stdout (una riga JSON per uso × modello appena pronta) e, con `--out`, in un file.
- **Campione fisso**: le prove sono file nel repository (`backend/src/smtrading/banco/casi/*.json`, in italiano dove
  l'uso è italiano); dove servono i nostri dati (notizie, barre giornaliere) il campione è congelato da `--fino-a`
  (stampato nel rapporto, come `newsllm-valuta`), così lo stesso banco si può rifare più tardi.
- **Controlli deterministici**, punteggio 0–100 per caso (credito parziale dove il controllo lo permette: campi
  dell'estrazione, frasi del podcast, parti del riassunto); nessun «giudice» fatto da un altro modello.
- Sempre misurati: secondi (il primo, che comprende il caricamento, e la mediana), token/s (`timings` di
  llama-server), JSON validi %, VRAM dal log di llama-swap quando leggibile. Le misure comuni sono in
  `banco/misure.py`, usate anche da `newsllm/valuta.py`.

## Gli usi

| id | Nome | Idee | Tipo | Controllo |
|---|---|---|---|---|
| `notizie` | Classificazione notizie | 1, 3 | llm | insieme d'oro etichettato a mano (vedi sotto); l'accordo con le schede salvate solo come seconda misura |
| `riassunti` | Riassunti per gli agenti e per Sestante | 4, 15, 21, 44 | llm | JSON; ogni numero dell'uscita è nell'ingresso; nessun ticker estraneo; italiano; lunghezza. Gruppi di notizie dal DB + casi fissi (resoconto mensile, eseguiti) |
| `documenti` | Comunicati, bilanci, «prima dei conti», articoli | 5, 6, 7, 42 | llm | estrazione di campi con risposta nota (numeri con tolleranza, null quando il dato non c'è) |
| `call_risultati` | Conference call sui risultati | 8, 43 | llm | estrazione da estratti di trascrizione (guidance, sorpresa, tono) |
| `sentiment` | Umore di forum e social | 9, 38 | llm | etichette note, accordo % |
| `chat` | Chat sui nostri dati | 16 | llm | domande su un contesto JSON: risposta esatta, rifiuto quando il dato non c'è |
| `traduzione` | Notizie tradotte in italiano | 20 | llm | italiano, termini richiesti, numeri e ticker conservati (casi fissi + titoli inglesi dal DB) |
| `podcast` | Racconto del podcast / telegiornale | 1, 2, 18 | llm | le frasi accettate al primo tentativo dai controlli del podcast (`narrazione.valida`: italiano, niente numeri, fedeltà); durata stimata |
| `banche_centrali` | Fed e BCE: falco o colomba | 33 | llm | etichette note, accordo % |
| `dati_macro` | Dati macro rispetto alle attese | 34 | llm | etichette note (sopra/sotto/in linea, effetto sui tassi) |
| `internal_dealing` | Internal dealing e soci rilevanti | 35 | llm | estrazione con risposta nota |
| `legami` | Fornitori, clienti, concorrenti | 36 | llm | insiemi noti, F1 |
| `rumor` | Voci non confermate e pump & dump | 39 | llm | etichette note, F1 (precisione e richiamo nel rapporto) |
| `iniezioni` | Istruzioni nascoste nelle notizie | 40 | llm | etichette note, F1 |
| `voce` | Voce (sintesi) | 2, 18, 45 | tts | secondi per minuto di audio; WER andata e ritorno quando c'è la trascrizione |
| `trascrizione` | Trascrizione (Whisper) | 8, 17, 33 | asr | WER sulle frasi sintetizzate dalla voce |
| `previsione` | Previsioni da serie storiche | 10 | previsione | MASE e direzione a 5 giorni sulle barre giornaliere, walk-forward, simboli fissi, contro l'ingenuo |
| `visione` | Secondo parere sui grafici | 19 | visione | domande su grafici disegnati dalle nostre barre (sale/scende, sopra/sotto la media a 20) |
| `simili` | Archivio intelligente e memoria lunga | 11, 41 | embedding | recall@3 su notizie doppie e decisioni simili note |

Non coperti, perché non c'è un modello da scegliere o manca un campione etichettato: 12–13 (calcolo sulla scheda,
non un modello), 14 (regime: serve uno storico etichettato), 37 (fonti non ancora scelte: la lettura è come
`riassunti`). Le etichette dei casi fissi le ho scritte io: Matteo può correggerle (sono JSON leggibili).

## Banco serio (11/12 pomeriggio)

Matteo: «mi raccomando che il confronto sia fatto seriamente, mi aspetto che modelli più grandi funzionino meglio».
Due difetti rendevano il primo banco poco serio: casi pochi e facili (3–12 per uso: punteggi a 100 per tutti) e
`notizie` misurato come accordo con le schede salvate, scritte dal modello attuale (il 4B era il riferimento di se
stesso: un modello migliore che lo correggeva perdeva punti).

- **Insieme d'oro delle notizie** (`banco/casi/notizie_oro.json`, `banco/oro.py`): 200 notizie vere del DB
  (27/11–11/12; 70 fra quelle segnate gravi o importanza 3 dal modello attuale, scelte per id senza leggerne le
  etichette, 130 a caso per provider con quota europea), etichettate **alla cieca** a mano con le definizioni di
  `newsllm/prompt.py` (r3-arricchito-1). `ambiguo` con il campo dubbio nella nota («[ambiguo: tipo: …]»): solo quel
  campo resta fuori dal conteggio (49 voci, un campo ciascuna). Ogni notizia è letta come la legge il job
  (`newsllm.valuta.read_one`, prompt attuale, titolo, etichette della fonte e sommario del file, simbolo verificato
  sul catalogo). Punteggio = 60% accuratezza media di simbolo (dopo il controllo del codice), tipo, direzione,
  importanza + 40% **F2** del grave del modello (il richiamo conta il doppio: un grave perso è peggio di un falso
  allarme; la regola del codice sopra è uguale per tutti, il grave finale degli avvisi è riportato a parte).
  Riportati: accuratezza per campo con intervallo, importanza esatta e ±1, grave precisione/richiamo/F1/F2, falsi
  allarmi e mancati, gli esempi di disaccordo con l'oro (prima i gravi), l'accordo con le schede salvate (seconda
  misura) e le schede salvate stesse misurate sull'oro (come va il modello in produzione). `--oro FILE` per un
  altro insieme; `--notizie-salvate` per il vecchio accordo. Limite: solo 14 gravi non ambigui, l'intervallo del
  F2 è largo.
- **Casi più numerosi e difficili**: ogni uso llm ha almeno 25 casi (podcast 13 giornate, 70 frasi), i casi vecchi
  restano. Difficili apposta: testi lunghi, numeri in tabelle con distrattori, negazioni, italiano/inglese misti,
  affermazioni corrette più avanti nel testo, domande senza risposta («non presente»), istruzioni nascoste, eventi
  rari; la chat ha anche contesti grandi propri del caso (`contesto` nel caso). Ogni risposta attesa è verificata
  sul testo.
- **Statistica**: accanto a ogni punteggio l'intervallo al 95% (`intervallo_95`: Wilson sulla media dei punteggi dei
  casi; bootstrap a seme fisso per F1 e punteggi composti). Il **consigliato** è il più veloce fra i modelli
  **statisticamente pari** al migliore: differenza appaiata sugli stessi casi, pari se l'intervallo al 95% della
  differenza (migliore − altro) non sta tutto sopra zero; senza casi comuni, intervalli che si toccano. Niente più
  soglia fissa di 2 punti.
- **Uscite salvate e giudizio a coppie** (`banco/coppie.py`, non eseguito di norma): ogni caso llm tiene la
  risposta grezza del modello (`dettaglio[].uscita`) nel rapporto. `modelli-coppie --rapporto R.json --uso
  podcast|riassunti --fogli F.json --chiave K.json` prepara coppie cieche A/B (ordine a caso con seme, ingresso del
  caso, nessun nome di modello; la chiave a parte); chi giudica scrive `{id: "A"|"B"|"pari"}` e `modelli-coppie
  --chiave K.json --verdetti V.json` conta vittorie, sconfitte, pari e la quota con l'intervallo di Wilson.

## Motori

- **llm** e **embedding**: llama-swap (URL del connettore `local_llm`), `/v1/chat/completions` con
  `client.without_thinking`, `/v1/embeddings`. Candidati: `client.MODELS` (llm) e i modelli embedding di
  `client.OTHER_MODELS`, cioè `tools/windows/llm/config.yaml` (un test lo verifica).
- **tts**: il servizio `voce` (`POST /parla` → WAV; i motori da `/salute`). Oggi Kokoro.
- **asr**: whisper.cpp servito da llama-swap (modelli `whisper-large-v3-turbo` e `whisper-large-v3` di
  `client.OTHER_MODELS`, tipo «trascrizione»): `POST /v1/audio/transcriptions` con `model` nel modulo (la forma OpenAI,
  la stessa che usano i client di SMTrading). `--asr-url` predefinito: l'URL di llama-swap; un whisper-server da solo
  (solo `POST /inference`) va bene lo stesso: su un 404 il banco prova anche quello. Un modello che llama-swap non
  serve (config della Radeon) è «non disponibile». (Aggiornato l'11/12, `tools/windows/llm`.)
- **previsione**: `ingenuo` (ultimo prezzo) e `deriva` sempre disponibili come riferimento; i modelli già
  addestrati (Chronos-Bolt small/base, Chronos-2, TimesFM 2.5) dal servizio `tools/windows/previsione`
  (`127.0.0.1:8093`, dai container `http://host.docker.internal:8093`): `--previsione-url` o `SMT_PREVISIONE_URL`,
  `POST /prevedi` `{modello, serie, orizzonte}` → `{previsione}`; 404 `{errore}` per un modello che non serve:
  «non disponibile» con il motivo. Moirai 2.0 tolto: licenza non commerciale e uni2ts vuole torch < 2.5.
- **visione**: i modelli di llama-swap con le immagini (`--mmproj`, tipo «visione» di `client.OTHER_MODELS`): oggi
  `qwen3-vl-8b-instruct` (Qwen3-VL 8B Q8_0 + mmproj F16).

Un motore che manca o non risponde dà una riga «non disponibile» con il motivo, mai un errore che ferma il banco.

## Uso

```
python -m smtrading.cli modelli-valuta --elenco
python -m smtrading.cli modelli-valuta (--uso ID [--uso …] | --tutti-gli-usi) (--modello NOME [--modello …] | --tutti)
    [--n N] [--fino-a ISO] [--out file.json] [--voce-url …] [--asr-url …] [--previsione-url …] [--simbolo …]
    [--oro FILE | --notizie-salvate]
python -m smtrading.cli modelli-coppie --rapporto R.json --uso podcast|riassunti --fogli F.json --chiave K.json [--seme N]
python -m smtrading.cli modelli-coppie --chiave K.json --verdetti V.json
```

`--tutti`: tutti i candidati del tipo di ogni uso. Un modello di un altro tipo è saltato per quell'uso. L'ordine è
per modello (tutti i suoi usi, poi il modello dopo): llama-swap tiene un modello alla volta. `--n`: al massimo N casi
per uso (per `notizie`: le notizie, come `newsllm-valuta --n`). `newsllm-valuta` resta com'è.

## Rapporto e «consigliato»

Per uso una tabella modello × (punteggio, secondi mediana, primo, tok/s, VRAM, JSON%). Il **consigliato** è un
suggerimento, decide Matteo. Regole: fra i modelli con stato «ok», JSON validi ≥ 90% (dove si misura), mediana dei
secondi per caso ≤ il limite dell'uso, VRAM ≤ 15.000 MiB quando nota, punteggio ≥ 60: il più veloce fra i modelli
statisticamente pari a quello col punteggio più alto (vedi «Banco serio»). Se nessuno passa: «nessuno» con il
motivo. La tabella mostra anche l'intervallo al 95% (colonna IC95).

Limiti di secondi per caso: notizie 4 (15 al minuto del recupero notturno), chat 20, traduzione 15, sentiment /
rumor / iniezioni / banche_centrali / dati_macro 15, documenti / call / internal_dealing / legami / riassunti 60,
podcast 120, voce 30 secondi per minuto d'audio, trascrizione 30, previsione 10, visione 30, simili 5.
