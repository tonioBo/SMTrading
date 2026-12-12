# Modello locale per SMTrading (PC di casa, Windows)

SMTrading fa leggere i titoli delle notizie (e raccontare le notizie del podcast) a un modello che gira sulla scheda
video di questo PC: sulla NVIDIA RTX 5060 Ti 16 GB (la Radeon RX 580 è stata tolta il 12/12: usata insieme
rallentava), una dozzina di modelli candidati (elenco più sotto), da provare e poi scegliere per ogni lavoro dalla pagina «Elaborazioni
GPU». Lo serve **llama-swap v280**: accende `llama-server` alla prima richiesta e lo spegne
dopo 10 minuti senza richieste, così la GPU resta libera il resto del tempo. Ascolta solo su `127.0.0.1:8091`;
i container di SMTrading lo raggiungono come `http://host.docker.internal:8091`.

Spec: `docs/superpowers/specs/2026-12-08-notizie-modello-locale-design.md` (approvata da Matteo l'8/12).

## File

| File | Cosa fa |
|---|---|
| `config.yaml` | i modelli serviti da llama-swap, `ttl` 600 s ciascuno: il 4B di oggi (`-ngl 99 -c 4096 -fa on -ctk q8_0 -ctv q8_0 -ub 256`, sul motore scelto con `-Motore`) e, solo col motore CUDA, i candidati per le notizie, due modelli per il codice e due per gli embedding (vedi sotto). Per ogni modello: memoria prevista, impostazioni del «ragionamento» e come regolare `--n-cpu-moe` / `-ngl`. I modelli con una parte sul processore (`--n-cpu-moe`, o `-ngl` sotto il totale degli strati) usano al massimo 4 dei 6 core (`-t 4 -tb 4`, Matteo 11/12): a SMTrading ne restano 2 |
| `install.ps1` | installa e registra l'avvio; `-Motore vulkan` (predefinito, la Radeon) o `-Motore cuda` (la NVIDIA, con whisper.cpp); `-CudaDir` la cartella della build CUDA; `-Scarica` scarica i file mancanti che hanno una fonte (modello per le immagini, modelli whisper); non avvia nulla senza `-StartNow` |
| `../previsione/` | il servizio di previsione (Chronos, TimesFM), a parte: vedi «Motori in più» sotto |

## Installazione

Da un PowerShell normale (non serve l'amministratore), in questa cartella:

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1                         # installa e registra (Radeon, Vulkan)
powershell -ExecutionPolicy Bypass -File .\install.ps1 -StartNow               # … e avvia subito
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Motore cuda -StartNow  # scheda NVIDIA: tutti i modelli su CUDA
```

Con `-Motore vulkan` (il predefinito: oggi non cambia nulla) il config contiene solo il modello 4B sulla build Vulkan
`D:\llm\llama.cpp-b13082`; con `-Motore cuda` tutti i modelli sulla build CUDA, una sola cartella scelta con
`-CudaDir`: predefinita `D:\llm\llama.cpp-b13132-cuda` (b13132 del 09/12, la più recente); se dà problemi, si torna
alla b13082 dell'08/12 con `-CudaDir D:\llm\llama.cpp-b13082-cuda` (entrambe ufficiali, CUDA 13.5, con le DLL
`cudart`). Un modello il cui file manca o non è ancora completo (download in corso) viene lasciato fuori dal config
con un avviso, e basta rilanciare lo script quando il file è finito; solo il 4B di oggi è obbligatorio. `-VerificaSha` controlla anche lo SHA-256 dei file dei modelli
(circa un minuto per i 18 GB del 30B); senza, ne controlla la dimensione esatta, che basta a scoprire un download non
finito.

Lo script:

1. tiene `D:\llm\llama-swap\llama-swap.exe` se è già il binario ufficiale v280 (SHA-256
   `72e4db88…f95d546`: quello già copiato lì l'8/12 lo è); altrimenti lo scarica dalla release ufficiale
   `github.com/mostlygeek/llama-swap/releases/tag/v280`, verifica lo zip (SHA-256 fisso
   `1ae52ba9…cef8b2c` e il file dei checksum della release) e il binario, poi lo copia. Un `llama-swap.exe` diverso
   non viene sovrascritto: lo script si ferma;
2. con `-Motore cuda` controlla che il driver NVIDIA ci sia (`nvidia-smi`);
3. controlla che ogni `llama-server.exe` nominato dal config ci sia, e che ogni file di modello ci sia (tutte le parti,
   per i modelli divisi in due file) della dimensione giusta; i modelli incompleti li lascia fuori;
4. scrive `D:\llm\llama-swap\config.yaml` e lo fa controllare a llama-swap (`-validate`);
5. registra l'attività pianificata **«SMTrading llama-swap»**: all'accesso dell'utente, senza finestra
   (`conhost --headless`), con il riavvio automatico di Utilità di pianificazione se l'attività finisce in errore.
   Che un llama-swap chiuso da Bitdefender o dal Task Manager conti come «errore» dietro `conhost` non è ancora
   provato: la prima volta, chiuderlo a mano e guardare se riparte entro un minuto; se no, basta disconnettersi e
   rientrare (o `Start-ScheduledTask -TaskName "SMTrading llama-swap"`).

Con `-StartNow` ferma prima llama-swap (e un `llama-server` acceso), così riparte col config nuovo.

Prova (sul PC): `curl http://127.0.0.1:8091/health` → `OK`; `http://127.0.0.1:8091/ui` mostra modelli e log.

Per togliere tutto: `Unregister-ScheduledTask -TaskName "SMTrading llama-swap"` e cancellare `D:\llm\llama-swap`.

## Eccezioni di Bitdefender

Bitdefender può mettere in quarantena o bloccare programmi appena scaricati che aprono porte. Prima del primo avvio,
in Bitdefender → Protezione → Antivirus → Impostazioni → Gestisci eccezioni → Aggiungi un'eccezione:

- **cartella** `D:\llm\llama-swap\` (llama-swap.exe e config.yaml): Antivirus (scansione all'accesso) e Advanced Threat Defense;
- **cartella** `D:\llm\llama.cpp-b13082\` (llama-server.exe Vulkan e le sue DLL): Antivirus e Advanced Threat Defense;
- **cartelle** `D:\llm\llama.cpp-b13132-cuda\` e `D:\llm\llama.cpp-b13082-cuda\` (llama-server.exe CUDA e le DLL
  `cudart`/`cublas`): Antivirus e Advanced Threat Defense; in più, come **file**, `llama-server.exe` di ciascuna;
- **cartella** `D:\llm\models\` (i file .gguf, da 0,25 a 38 GB: la scansione all'apertura rallenta ogni caricamento):
  Antivirus;
- **cartella** `D:\llm\whisper.cpp-b5907-cuda\` e, come **file**, il suo `whisper-server.exe`: Antivirus e Advanced
  Threat Defense;
- **cartella** `D:\llm\previsione\` (il servizio di previsione: `venv\Scripts\python.exe` e i modelli): Antivirus e
  Advanced Threat Defense;
- **Firewall**: nessuna regola in entrata. llama-swap ascolta solo su 127.0.0.1; se Bitdefender chiede di
  consentire `llama-swap.exe` o `llama-server.exe` sulla rete, rispondere **Consenti** solo per la rete privata.

Se l'attività parte ma `/health` non risponde, guardare prima la quarantena di Bitdefender.

## Accensione in SMTrading (dopo il deploy)

Dopo il deploy è tutto spento: SMTrading non chiama mai il PC finché non si accende.

1. Installare qui (sopra), con le eccezioni di Bitdefender, e verificare `/health`.
2. Dal container di SMTrading (worker): `curl -s http://host.docker.internal:8091/health` → `OK`.
3. Portale → **Elaborazioni GPU** (solo amministratori): accendere **Modello locale**, poi **Classificazione delle
   notizie**. Entro 15 minuti compare il primo giro (classificate, secondi per notizia); il «Fiume dei flussi»
   mostra il nodo «Modello locale (GPU)».
4. Dopo qualche giro con esiti sensati: accendere **Avvisi della sentinella** (notizie gravi su REA e RIT su Telegram).
5. Accendere **Recupero notturno**: fra le 00:30 e le 06:30 il modello legge le ~4.500 notizie passate, 15 al minuto
   (circa 5 ore, una o due notti); «Lavori notturni» mostra la notte e il risultato.

Se il PC è spento, SMTrading va avanti come sempre: i giri aspettano e riprendono da soli. Se durante l'orario di
borsa (USA o Milano) il modello non risponde per più di 2 ore, la sentinella di sistema manda una volta «sentinella
notizie ferma», e «di nuovo attiva» quando torna.

## I modelli (scheda NVIDIA)

Per le notizie (scelti dalla pagina «Elaborazioni GPU», nell'ordine in cui conviene valutarli: prima quelli che stanno
interi nella scheda, poi quelli che tengono una parte nella memoria del PC e sono più lenti):

| Nome in llama-swap | File | Note |
|---|---|---|
| `qwen3-4b-instruct-2507` | qwen3-4b-instruct-2507-q4_k_m-unsloth.gguf (2,5 GB) | quello di oggi: il termine di paragone |
| `qwen3.5-9b` | Qwen3.5-9B-Q4_K_M.gguf (5,7 GB) | ragionamento ibrido, spento |
| `gemma-4-12b-it` | gemma-4-12b-it-Q4_K_M.gguf (7,1 GB) | ragionamento ibrido, spento |
| `qwen3-14b` | Qwen3-14B-Q4_K_M.gguf (9 GB) | ragionamento ibrido, spento |
| `gpt-oss-20b` | gpt-oss-20b-F16.gguf (13,8 GB) | ragiona sempre: sforzo «basso» |
| `gemma-4-26b-a4b-it` | gemma-4-26B-A4B-it-UD-IQ4_XS.gguf (13,6 GB) | MoE, ragionamento spento |
| `lfm2.5-24b-a2b` | LFM2.5-24B-A2B-UD-Q4_K_XL.gguf (14,9 GB) | MoE, ragiona sempre: limitato a zero |
| `qwen3.6-35b-a3b` | Qwen3.6-35B-A3B-UD-IQ4_XS.gguf (17,7 GB) | MoE, ~4 GB nella RAM, ragionamento spento |
| `qwen3.8-27b` | Qwen3.8-27B-UD-IQ4_XS.gguf (14,4 GB) | denso, tutto sulla scheda dal 12/12 (27,8 token/s contro 8,3); la riempie quasi: il servizio voce deve stare sul processore |
| `qwen3.5-27b` | Qwen3.5-27B-IQ4_XS.gguf (15 GB) | denso, qualche strato in più sul processore |
| `qwen4-35b-a3b-iq3` | Qwen4-35B-A3B-UD-IQ3_XXS-0000{1,2}-of-00002.gguf (28,7 GB) | MoE, ~15 GB nella RAM |
| `qwen4-35b-a3b-q4` | Qwen4-35B-A3B-UD-Q4_K_M-0000{1,2}-of-00002.gguf (35,2 GB) | MoE, qualità migliore, ~22 GB nella RAM |

Non per le notizie (nel config, ma la pagina non li propone): `qwen3-coder-30b-a3b-instruct` e `qwen3-coder-next`
(assistenti per il codice), `qwen3-embedding-4b` e `embeddinggemma-2` (embedding, `--embedding`: per raggruppare
notizie simili, più avanti).

Altri usi (solo con `-Motore cuda`, la pagina delle notizie non li propone; li prova il «banco di prova»):

| Nome in llama-swap | File | Note |
|---|---|---|
| `qwen3-vl-8b-instruct` | Qwen3VL-8B-Instruct-Q8_0.gguf (8,7 GB) + mmproj-Qwen3VL-8B-Instruct-F16.gguf (1,2 GB) | **immagini** (grafici): `--mmproj`, ~11 GB sulla scheda |
| `whisper-large-v3-turbo` | ggml-large-v3-turbo.bin (1,6 GB, già in `D:\llm\models`) | **trascrizione**, il predefinito: veloce, ~2 GB |
| `whisper-large-v3` | ggml-large-v3.bin (3,1 GB, già in `D:\llm\models`) | trascrizione, più lento, a volte più preciso |

I due whisper li avvia llama-swap come gli altri (un modello alla volta), con il programma `whisper-server.exe` di
whisper.cpp (release ufficiale b5907, build CUDA 12.4, in `D:\llm\whisper.cpp-b5907-cuda`: lo scarica `install.ps1
-Motore cuda`, zip verificato con SHA-256). Rispondono su `POST /v1/audio/transcriptions` (forma OpenAI: campi `file`,
`model`, `language`, `response_format`), lo stesso indirizzo di llama-swap.

## Motori in più: trascrizione, immagini, previsioni

| Motore | Dove ascolta | Dai container di SMTrading | Chi lo avvia |
|---|---|---|---|
| llama-swap: notizie, embedding, **immagini**, **trascrizione** | `127.0.0.1:8091` | `http://host.docker.internal:8091` (`/v1/chat/completions`, `/v1/embeddings`, `/v1/audio/transcriptions`) | attività «SMTrading llama-swap» |
| **previsioni** (Chronos-Bolt small/base, Chronos-2, TimesFM 2.5) | `127.0.0.1:8093` | `http://host.docker.internal:8093` (`GET /salute`, `POST /prevedi`) | attività «SMTrading previsione» (`tools\windows\previsione\install.ps1`) |

La porta 8099 la usa solo `install.ps1` per qualche minuto (il primo avvio di whisper.cpp). Il servizio di previsione
tiene in memoria un modello alla volta (0,2–0,9 GB) e lo libera dopo 10 minuti senza richieste, come llama-swap; i
pesi li scarica da Hugging Face a una revisione fissa, con dimensione e SHA-256 controllati. Moirai 2.0 non c'è:
licenza non commerciale e una libreria che non funziona con la scheda nuova.

Nel banco di prova (`modelli-valuta`) la trascrizione va da sola a llama-swap; le previsioni vogliono
`--previsione-url http://host.docker.internal:8093` (oppure `SMT_PREVISIONE_URL` con lo stesso valore nel `.env`).

## Giorno dell'arrivo della scheda NVIDIA (RTX 5060 Ti 16 GB)

Tutto il resto è già pronto: la build CUDA di llama.cpp e i modelli sono in `D:\llm`, il config e lo script li
conoscono, SMTrading sa usare i modelli nuovi. Finché la scheda non c'è non cambia nulla.

### Cosa fa Matteo

1. **Spegnere il PC** e staccare la spina. SMTrading intanto si ferma (riparte da solo alla riaccensione).
2. **Togliere la Radeon RX 580**: sganciare il cavo di alimentazione della scheda, togliere la vite della staffa,
   premere il fermo dello slot e sfilarla.
3. **Montare la RTX 5060 Ti nello slot in alto, PCIEX16_1** (quello lungo più vicino al processore: è collegato
   direttamente alla CPU; **non** quello lungo in basso, che va solo a x4). Premere finché il fermo scatta, avvitare la
   staffa.
4. **Alimentazione**: collegare il cavo PCIe 8 pin dell'alimentatore (Corsair RM1000i) alla presa sul bordo della
   scheda, fino al clic. Se la scheda ha invece la presa piccola a 16 pin, usare l'adattatore che c'è nella scatola
   della scheda, inserito fino in fondo. Il monitor va attaccato alla scheda nuova.
5. **Riaccendere.** Windows parte con un driver di base (risoluzione bassa: è normale).
6. **Togliere il driver AMD**: Impostazioni → App → App installate → «AMD Software» (e ogni voce «AMD … Driver») →
   Disinstalla, poi riavviare. Facoltativo, per una pulizia completa: **DDU** (Display Driver Uninstaller, da
   guru3d.com) in modalità provvisoria, scegliendo «AMD» e «Pulisci e riavvia».
7. **Installare il driver NVIDIA** da nvidia.com/drivers (GeForce RTX 50 Series → RTX 5060 Ti → Windows 11): va bene
   lo **Studio** o il **Game Ready**, l'ultimo uscito. Installazione «Express», poi riavviare.
   Controllo: in un PowerShell `nvidia-smi` deve mostrare la scheda «RTX 5060 Ti», 16 GB, e in alto a destra
   **«CUDA Version: 13.5» o un numero più alto**. Se mostra meno di 13.5, il driver è troppo vecchio: aggiornarlo.
8. **Bitdefender**: aggiungere le eccezioni (Protezione → Antivirus → Impostazioni → Gestisci eccezioni) per le
   cartelle `D:\llm\llama.cpp-b13132-cuda\` e `D:\llm\llama.cpp-b13082-cuda\` e per il file `llama-server.exe` di
   ciascuna (Antivirus e Advanced Threat Defense), come per le altre cartelle di `D:\llm` sopra; lo stesso per
   `D:\llm\whisper.cpp-b5907-cuda\` (con `whisper-server.exe`) e `D:\llm\previsione\` (le crea lo script: se
   Bitdefender blocca qualcosa ai punti 9–11, aggiungerle e rilanciare).
9. **Il comando**: aprire un PowerShell normale in questa cartella (`tools\windows\llm` del repository) e lanciare

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\install.ps1 -Motore cuda -StartNow
   ```

   Deve finire con «Config scritto e valido (motore cuda)» e «llama-swap risponde: OK». Gli avvisi «Modello …
   lasciato fuori» vogliono dire che un download non è finito: rilanciare lo stesso comando più tardi. Se si ferma con
   un errore, dirlo a Claude. Da qui il modello 4B di oggi gira già sulla NVIDIA.
   La prima volta scarica anche whisper.cpp (735 MB) e lo «riscalda»: fino a 20 minuti di attesa, è normale.
10. **Il modello per le immagini** (9,9 GB, una volta sola), stesso PowerShell:

    ```powershell
    powershell -ExecutionPolicy Bypass -File .\install.ps1 -Motore cuda -Scarica -StartNow
    ```

    Scarica i file che mancano (`ok: … scaricato e verificato`); se il download si interrompe, rilanciarlo: riprende.
11. **Il servizio di previsione**: serve **Python 3.12** (da python.org, «Windows installer (64-bit)», con il «py
    launcher»; se c'è già, saltare). Poi, in un PowerShell normale nella cartella `tools\windows\previsione`:

    ```powershell
    powershell -ExecutionPolicy Bypass -File .\install.ps1 -Prova -StartNow
    ```

    Scarica torch (circa 3 GB) e i modelli (2,4 GB), li prova uno per uno (`ok: chronos-bolt-small su NVIDIA GeForce
    RTX 5060 Ti: …`) e deve finire con «Il servizio di previsione risponde». La riga «torch vede la scheda: NVIDIA
    GeForce RTX 5060 Ti» dice che usa la scheda.
12. Scrivere a Claude su Telegram «scheda montata».

### Cosa fa Claude

1. Controlla che SMTrading veda il PC (`/health` dal container) e che il 4B risponda sulla scheda nuova (pagina
   «Elaborazioni GPU» → Adesso: «caricato», secondi per notizia).
2. **Valutazione**, senza scrivere nulla nel database: dal container dell'API
   `python -m smtrading.cli newsllm-valuta --tutti --n 200` prova tutti i modelli per le notizie, uno dopo l'altro,
   nell'ordine della tabella sopra, sullo **stesso campione**: le 200 notizie più recenti già classificate dal 4B più 50
   gravi più vecchie. Per ogni modello: JSON validi, accordo su simbolo, tipo, direzione, importanza e «grave», secondi
   per notizia, token al secondo, memoria della scheda usata (dal log di llama-swap) e l'elenco delle notizie su cui il
   giudizio «grave» cambia; alla fine una tabella di confronto. Con 13 modelli sono alcune ore: si può anche fare a
   gruppi (`--modello qwen3.5-9b --modello gemma-4-12b-it …`) con lo stesso `--fino-a` stampato dal primo giro. Il 4B
   rivalutato contro se stesso dice quanto è stabile la misura. Per i modelli che tengono parte dei pesi nella RAM,
   se la memoria lo permette, prova a regolare `--n-cpu-moe` / `-ngl` (istruzioni nel config).
   **Tutti gli altri usi** (riassunti, documenti, chat, traduzione, podcast, voce, trascrizione, previsioni,
   grafici, ricerca per somiglianza…: le idee della scheda) con il «banco di prova», sempre senza scrivere nulla:
   `python -m smtrading.cli modelli-valuta --elenco` (usi, tipo di modello, candidati), poi
   `python -m smtrading.cli modelli-valuta --tutti-gli-usi --tutti --previsione-url http://host.docker.internal:8093
   --out /tmp/banco.json` (o `--uso … --modello …`; trascrizione e immagini passano da llama-swap);
   per ogni uso una tabella con punteggio, secondi, token/s, VRAM e un «consigliato» (un suggerimento). Spec:
   `docs/superpowers/specs/2026-12-11-banco-prova-modelli-design.md`.
3. Guarda a mano i disaccordi su «grave» (chi ha ragione, il 4B o il candidato?) e manda a Matteo su Telegram il
   riassunto con la proposta: quale modello per la classificazione e quale per il podcast.
4. Col sì di Matteo, **cambia il modello** dalla pagina «Elaborazioni GPU» → «Modelli». Per la classificazione è una
   nuova versione: dal giro successivo le notizie nuove le legge il modello nuovo, e il recupero notturno (se acceso)
   rilegge l'archivio nelle notti successive; il Laboratorio vede solo le letture del modello nuovo.
5. Il giorno dopo controlla i giri, gli errori e la sentinella; se qualcosa non va, si torna al 4B dalla stessa pagina.

Note: llama-swap tiene in memoria un modello alla volta; se classificazione e podcast usano modelli diversi, ogni
cambio costa qualche secondo di caricamento (di più per i modelli grandi). I modelli MoE più grandi tengono nella
memoria del PC da 4 a 26 GB (Qwen3 Coder Next); con la RAM del PC (48–64 GB) ci stanno, uno alla volta.
