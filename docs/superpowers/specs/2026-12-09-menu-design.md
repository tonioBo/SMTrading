# Menu del portale riorganizzato (Matteo 09/12)

Decisione di Matteo: «niente proposte, fallo tu». Il menu va usato ogni giorno da Matteo (amministratore) e da Luca
(sola lettura), al computer e al telefono.

## Prima

Tre gruppi: «Trading» (11 voci, aperto), «Agenti» (11, chiuso), «Sistema» (11, chiuso). Problemi:

- «Trading» mescolava l'uso quotidiano (Dashboard, Segnali, Posizioni) con pagine di progetto (Roadmap, seconda voce) e
  di ricerca (Strategie, Campagne, Mercati).
- «Sistema» teneva insieme i conti col broker (Broker, Riconciliazione, Rischio, Commissioni) e l'amministrazione
  (Connettori, Impostazioni, Registro attività): per controllare i conti bisognava aprire il gruppo dell'amministrazione.
- «Agenti» conteneva anche le impostazioni Telegram (Notifiche), Sestante ed Elaborazioni GPU non c'entravano.
- I gruppi chiusi si richiudevano a ogni caricamento: chi usava ogni giorno «Agenti» lo riapriva ogni volta.
- Un utente in sola lettura vedeva i gruppi anche quando tutte le voci erano da amministratore.

## Dopo

Gruppi per quello che si fa, i più usati in alto; le pagine da amministratore restano in fondo al loro gruppo.

```
Oggi                      (aperto)
  Dashboard · Portafogli · Segnali · Posizioni · Diario operazioni
Conti e rischio           (aperto)
  Broker · Riconciliazione · Rischio e margine · Commissioni
Strategie e ricerca       (chiuso)
  Strategie · Obiettivi · Campagne · Sperimentatore · Regole automatiche*
Agenti                    (chiuso)
  Agenti · Istruzioni agenti · Costi agenti · Risultati agenti · Decisioni e lezioni · Lavori notturni · Log MCP ·
  Fiume dei flussi*
Dati e modelli            (chiuso)
  Mercati · Sestante* · Elaborazioni GPU*
Sistema                   (chiuso)
  Salute del sistema · Roadmap · Notifiche · Connettori · Schermo TV · Registro attività* · Registro denaro reale ·
  Impostazioni
```

`*` = solo amministratori (come prima: stesse cinque voci).

Regole:

- **Ogni gruppo si apre e si chiude dal titolo** e il portale **ricorda** quali gruppi sono aperti (per browser,
  `smt-menu-gruppi` in localStorage, lo stesso stato per barra laterale e menu del telefono). Il gruppo della pagina
  aperta si apre da solo (senza cambiare la scelta ricordata).
- **Sola lettura**: le voci da amministratore non compaiono; un gruppo senza voci visibili non compare.
- **Telefono**: lo stesso menu nel cassetto laterale, gruppi richiudibili; solo «Oggi» e «Conti e rischio» aperti
  all'inizio, così la lista è corta.
- **Barra a icone** (menu compresso al computer): i gruppi separati da una linea, il nome come suggerimento.
- **Nessun indirizzo cambiato**: tutte le pagine restano dove erano; i nomi delle voci restano quelli delle pagine.

## Pagine raggiungibili solo da un link

Elencate nel codice (`LINK_ONLY_PATHS` in `web/src/components/navConfig.ts`); un test controlla che ogni percorso della
tabella delle pagine sia nel menu oppure in quella lista:

- `portafogli/:id`, `diario-operazioni/:key`, `agenti/:id`: dettagli, aperti dalle liste;
- `neurograph`: vecchio indirizzo, porta a `/sestante`;
- `/tv`: lo schermo TV stesso (senza menu, col link della TV); `/login`; `*` (pagina inesistente → Dashboard).

## Dove sta nel codice

- `web/src/components/navConfig.ts`: gruppi, voci, icone, chi le vede, gruppi aperti all'inizio, pagine solo da link.
- `web/src/components/Sidebar.tsx`: disegna i gruppi; `web/src/lib/menuGroups.ts`: gruppi aperti ricordati.
- Test: `navConfig.test.ts` (copertura delle pagine, niente doppioni, voci da amministratore), `Sidebar.test.tsx`
  (sola lettura, gruppi ricordati), `Layout.test.tsx` (ordine e cassetto del telefono).
