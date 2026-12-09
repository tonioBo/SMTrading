# Modello locale per SMTrading (PC di casa, Windows)

SMTrading fa leggere i titoli delle notizie a un modello piccolo (Qwen3 4B Instruct 2507, Q4_K_M) che gira sulla
scheda video di questo PC. Lo serve **llama-swap v280**: accende `llama-server` alla prima richiesta e lo spegne
dopo 10 minuti senza richieste, così la GPU resta libera il resto del tempo. Ascolta solo su `127.0.0.1:8091`;
i container di SMTrading lo raggiungono come `http://host.docker.internal:8091`.

Spec: `docs/superpowers/specs/2026-12-08-notizie-modello-locale-design.md` (approvata da Matteo l'8/12).

## File

| File | Cosa fa |
|---|---|
| `config.yaml` | un modello, `qwen3-4b-instruct-2507`: `llama-server` di `D:\llm\llama.cpp-b13082`, modello in `D:\llm\models`, `-ngl 99 -c 4096 -fa on -ctk q8_0 -ctv q8_0 -ub 256`, `ttl` 600 s |
| `install.ps1` | installa e registra l'avvio; non avvia nulla senza `-StartNow` |

## Installazione

Da un PowerShell normale (non serve l'amministratore), in questa cartella:

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1            # installa e registra
powershell -ExecutionPolicy Bypass -File .\install.ps1 -StartNow  # … e avvia subito
```

Lo script:

1. tiene `D:\llm\llama-swap\llama-swap.exe` se è già il binario ufficiale v280 (SHA-256
   `72e4db88…f95d546`: quello già copiato lì l'8/12 lo è); altrimenti lo scarica dalla release ufficiale
   `github.com/mostlygeek/llama-swap/releases/tag/v280`, verifica lo zip (SHA-256 fisso
   `1ae52ba9…cef8b2c` e il file dei checksum della release) e il binario, poi lo copia. Un `llama-swap.exe` diverso
   non viene sovrascritto: lo script si ferma;
2. controlla che `llama-server.exe` e il file del modello ci siano;
3. scrive `D:\llm\llama-swap\config.yaml` e lo fa controllare a llama-swap (`-validate`);
4. registra l'attività pianificata **«SMTrading llama-swap»**: all'accesso dell'utente, senza finestra
   (`conhost --headless`), con il riavvio automatico di Utilità di pianificazione se l'attività finisce in errore.
   Che un llama-swap chiuso da Bitdefender o dal Task Manager conti come «errore» dietro `conhost` non è ancora
   provato: la prima volta, chiuderlo a mano e guardare se riparte entro un minuto; se no, basta disconnettersi e
   rientrare (o `Start-ScheduledTask -TaskName "SMTrading llama-swap"`).

Prova (sul PC): `curl http://127.0.0.1:8091/health` → `OK`; `http://127.0.0.1:8091/ui` mostra modelli e log.

Per togliere tutto: `Unregister-ScheduledTask -TaskName "SMTrading llama-swap"` e cancellare `D:\llm\llama-swap`.

## Eccezioni di Bitdefender

Bitdefender può mettere in quarantena o bloccare programmi appena scaricati che aprono porte. Prima del primo avvio,
in Bitdefender → Protezione → Antivirus → Impostazioni → Gestisci eccezioni → Aggiungi un'eccezione:

- **cartella** `D:\llm\llama-swap\` (llama-swap.exe e config.yaml): Antivirus (scansione all'accesso) e Advanced Threat Defense;
- **cartella** `D:\llm\llama.cpp-b13082\` (llama-server.exe e le sue DLL CUDA): Antivirus e Advanced Threat Defense;
- **cartella** `D:\llm\models\` (il file .gguf, 2,5 GB: la scansione all'apertura rallenta ogni caricamento): Antivirus;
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
