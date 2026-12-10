# Avvisi e registro dei movimenti di soldi sui conti reali (design breve, 10/12/2026, approvato da Matteo)

## Perché
Matteo, 10/12: «mi interessa venire avvisati su telegram quando si muovono dei soldi sui conti reali … prelievi o immissioni
di soldi». Ha scelto «Avviso + registro automatico». Serve anche per gli interessi della liquidità Alpaca (High-Yield
Cash al 3,82% dall'11/12, accredito mensile), che altrimenti farebbero scattare una differenza nella riconciliazione.

## Cosa
1. **Alpaca (conto reale)**: ogni pochi minuti il worker legge le attività di cassa del conto: versamenti, prelievi,
   journal, interessi e dividendi, cioè i tipi CSD, CSW, JNLC, INT, DIV e affini (verificare l'elenco nella
   documentazione Alpaca).
   - Ogni movimento nuovo, identificato dall'id dell'attività Alpaca e mai elaborato due volte, manda un avviso
     Telegram. L'avviso suona anche di notte, come gli avvisi delle notizie gravi. Esempio: «💶 Versamento +500 USD su
     Portafoglio Reale Alpaca».
   - Lo stesso movimento entra in automatico nel nostro registro, con il flusso giusto:
     - versamento e prelievo come movimenti di capitale (`deposit` / `withdraw`), così i rendimenti non si falsano;
     - interessi e dividendi come entrate.
   - Niente doppioni: un dividendo già registrato dal modulo delle operazioni societarie non si registra di nuovo; va
     abbinato o saltato. Anche un movimento già registrato a mano dal portale (stessa cifra, stessa valuta, vicino nel
     tempo) va abbinato e non duplicato.
2. **eToro (conto reale)**: l'interfaccia non dà l'elenco dei movimenti.
   - Se i contanti del broker cambiano più della soglia di riconciliazione senza operazioni o commissioni che lo
     spieghino, parte l'avviso «movimento di cassa non spiegato» con la cifra e il conto.
   - Nessuna registrazione automatica, perché la cifra è dedotta. Nell'avviso c'è il collegamento al portale per
     registrarla.
3. **Portale**: anche i versamenti e i prelievi registrati a mano su un portafoglio legato a un conto reale mandano
   l'avviso Telegram.
4. **Pannello** (aggiunta di Matteo del 10/12): una pagina «Movimenti dei conti reali» nel gruppo «Conti e rischio»
   del portale.
   - Elenco dei movimenti rilevati, dal più recente, filtrabile per conto e per tipo. Colonne: data, conto, tipo
     (versamento / prelievo / interessi / dividendo / non spiegato), importo e valuta, id del broker e stato. Lo stato
     è uno tra: registrato automaticamente, abbinato a una registrazione esistente (con il collegamento), solo
     avviso, da registrare.
   - Sulle righe «da registrare» (eToro non spiegati e movimenti passati della prima esecuzione non presenti nel
     registro) un pulsante «Registra», solo per gli amministratori: chiede conferma in italiano, registra il
     movimento con i percorsi già esistenti di versamento e prelievo, una volta sola, e segna la riga come abbinata.
     C'è anche «Ignora», che chiede e conserva il motivo.
   - Due interruttori per gli amministratori, accesi in partenza: «Avvisi Telegram» e «Registrazione automatica
     (Alpaca)». Con il secondo spento i movimenti Alpaca diventano «da registrare».
   - Per ogni conto l'ultima lettura (ora ed esito) e l'ultimo errore, se c'è.
   - Chi ha solo la visione vede l'elenco, non i pulsanti né gli interruttori.

5. **Gli agenti se ne accorgono da soli** (Matteo, 10/12: «mi piacerebbe che gli agenti se ne accorgessero da soli»; ha
   scelto «Registro + sveglia al CEO»).
   - Ogni movimento di soldi su un conto reale finisce nel registro attività degli agenti (`get_activity_feed`) come avviso
     importante (`warning`), con il valore del conto in euro prima e dopo e la variazione in %. Vale per tutti i casi:
     registrato in automatico, abbinato, registrato dal pannello, versamento o prelievo dal portale, eToro non spiegato.
   - Se il movimento cambia il valore del conto di almeno il 10%, SMTrading apre da solo un compito al CEO in Paperclip,
     una volta per movimento. Il compito informa e chiede di rivedere dimensioni e ripartizione delle strategie di quel
     conto entro il profilo di rischio. Non chiede mai di aprire o chiudere posizioni.
   - È l'unica scrittura di SMTrading in Paperclip: un solo percorso consentito, la creazione di un compito assegnato al
     CEO. Se fallisce si segnala una volta e non blocca nient'altro. Nel pannello c'è un interruttore «Avvisa il CEO»,
     acceso in partenza.
   - Le istruzioni degli agenti spiegano cosa fare con l'avviso. PM e Risk Manager dimensionano sul nuovo valore. Il
     limite di perdita giornaliera resta sul valore d'apertura fino al giorno dopo. Il CEO rivede appena riceve il
     compito.

## Non obiettivi
- Nessun movimento di soldi fatto da SMTrading: si legge e si registra soltanto.
- I portafogli di prova sono esclusi.

## Vincoli
- Le chiamate al broker passano da `make_live_client` e rispettano i limiti di frequenza già in uso.
- Un errore di lettura non blocca nient'altro e viene segnalato una volta.
- Si registra solo con importo, valuta e id del broker certi. Se c'è un dubbio, solo l'avviso.
- Prima esecuzione: i movimenti passati del conto non mandano avvisi. Si segnano come già visti, e quelli non ancora
  presenti nel registro si elencano in un messaggio solo, che Matteo controlla.

## Approcci
- A (scelto): lettura delle attività di cassa per Alpaca e deduzione dalla cassa per eToro, con un solo componente per
  gli avvisi.
- B: solo deduzione dalla cassa per entrambi. Scartato: per Alpaca abbiamo i movimenti veri.
