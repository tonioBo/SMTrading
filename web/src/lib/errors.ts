import { ApiError } from "@/api/client";

/**
 * Revisione 15/12 (1·I6, 2·I5): about a third of the server's messages are English (the
 * same texts the agents read) and the broker's refusals are its own words. The portal says
 * them in Italian: a known message by its pattern, an unknown English one by its error code;
 * the original stays as the «dettagli» (`errorDetail`, `<ErrorText>`). An Italian message is
 * shown as it is. «Neurograph» is never shown: it is «Sestante» in the portal.
 */

type Rule = [RegExp, string];

/** Known English texts (backend SMTError messages, broker refusals), first match wins. */
const KNOWN: Rule[] = [
  // Sestante (tools_forecast, tools_bracket)
  [/^Sestante is not configured or its tools are switched off/i, "Sestante non è configurato o è spento: vedi «Indirizzo di Sestante» in questa pagina"],
  [/^Sestante did not answer/i, "Sestante non risponde (il suo PC è acceso? la VPN è attiva?)"],
  [/^Sestante answered in an unexpected shape/i, "Sestante ha risposto in un formato inatteso"],
  // not found
  [/^portfolio not found$/i, "Portafoglio non trovato"],
  [/^order not found$/i, "Ordine non trovato"],
  [/^agent not found$|^unknown agent$/i, "Agente non trovato"],
  [/^journal not found$/i, "Movimento non trovato"],
  [/^alert not found$/i, "Avviso non trovato"],
  [/^halt not found$/i, "Blocco non trovato"],
  [/^watchlist not found$/i, "Lista non trovata"],
  [/^backtest not found$/i, "Prova sullo storico non trovata"],
  [/^research run not found$/i, "Analisi di ricerca non trovata"],
  [/^broker link .* not found$/i, "Collegamento al broker non trovato"],
  [/^connector .* not found$/i, "Connettore non trovato"],
  [/^(instrument|symbol) not found$|^unknown symbol /i, "Strumento non trovato"],
  [/^unknown market /i, "Mercato sconosciuto"],
  [/^no bars$/i, "Nessuna barra di prezzo disponibile"],
  [/^no fundamentals$/i, "Nessun dato di bilancio disponibile"],
  // amounts and orders
  [/^Notional must not be negative$/i, "Il controvalore non può essere negativo"],
  [/^amount must be positive$/i, "L'importo deve essere positivo"],
  [/^limit price required$/i, "Serve il prezzo limite"],
  [/^notional too small for one lot$/i, "Controvalore troppo piccolo per un lotto"],
  [/^side must be buy or sell$/i, "Il lato deve essere acquisto o vendita"],
  [/^a reversal needs a reason$/i, "Lo storno richiede una motivazione"],
  [/ must be positive$/i, "Il valore deve essere positivo"],
  [/ must be a price$/i, "Il valore deve essere un prezzo"],
  [/ is required$/i, "Campo obbligatorio"],
  [/must be in the future$/i, "Deve essere nel futuro"],
  [/already exists$/i, "Esiste già un elemento con questo nome"],
  // portfolio state
  [/^portfolio is reduce-only$/i, "Il portafoglio accetta solo ordini che riducono le posizioni"],
  [/^portfolio is locked$/i, "Il portafoglio è bloccato"],
  // market data
  [/^quote unavailable$|^quote has no usable price$/i, "Prezzo non disponibile in questo momento"],
  [/^fx rate unavailable$/i, "Cambio non disponibile in questo momento"],
  [/^market data is not available$/i, "Dati di mercato non disponibili"],
  [/^not enough bars/i, "Storico dei prezzi troppo corto per il calcolo"],
  // the broker's own words (order refusals)
  [/insufficient (buying power|funds|balance)/i, "Potere d'acquisto insufficiente presso il broker"],
  [/not tradable|asset .* is not active/i, "Titolo non negoziabile presso il broker"],
  [/market (is )?closed|outside (of )?(regular )?trading hours/i, "Mercato chiuso"],
  [/wash trade/i, "Rifiutato dal broker: si incrocerebbe con un altro ordine aperto sullo stesso titolo"],
  [/pattern day trad/i, "Rifiutato dal broker per la regola del pattern day trader"],
  [/^CSRF$/, "Sessione scaduta: ricarica la pagina"],
];

/** Italian by error code, for an English message not in KNOWN. */
const BY_CODE: Record<string, string> = {
  NOT_FOUND: "Elemento non trovato",
  FORBIDDEN: "Operazione non permessa",
  RATE_LIMITED: "Troppe richieste: riprova tra poco",
  VERSION_CONFLICT: "Qualcun altro ha modificato questi dati: ricarica e riprova",
  INVALID_ORDER: "Richiesta non valida",
  INVALID_AMOUNT: "Importo non valido",
  INVALID_REVERSAL: "Storno non valido",
  PROVIDER_UNAVAILABLE: "Servizio esterno non disponibile in questo momento",
  SYMBOL_NOT_FOUND: "Strumento non trovato",
  SYMBOL_NOT_ALLOWED: "Strumento non ammesso dal profilo di rischio",
  REDUCE_ONLY: "Il portafoglio accetta solo ordini che riducono le posizioni",
  PORTFOLIO_LOCKED: "Il portafoglio è bloccato",
  PORTFOLIO_ARCHIVED: "Il portafoglio è archiviato",
  INSUFFICIENT_BUYING_POWER: "Potere d'acquisto insufficiente",
  INSUFFICIENT_FUNDS: "Fondi insufficienti",
  RISK_LIMIT_EXCEEDED: "Oltre un limite di rischio",
  SHORT_NOT_ALLOWED: "Vendita allo scoperto non ammessa",
  STALE_QUOTE: "Prezzo troppo vecchio",
  KILL_SWITCH_ACTIVE: "Interruttore d'emergenza acceso: ordini fermi",
  TRADING_HALTED: "Operatività sospesa",
  OPTIONS_DISABLED: "Opzioni spente",
};

const ENGLISH =
  /\b(the|not|must|is|are|was|did|does|cannot|unknown|invalid|found|only|already|should|missing|required|allowed|answer|answered|unavailable|needs|too|no|of|for|with|has|have)\b/i;
const ITALIAN = /\b(non|il|lo|la|le|gli|è|di|del|della|per|che|una|un|nessun|nessuna|già|deve|devono|sono|con|alla|ai|dal|dei|errore|richiesta)\b/i;

function looksEnglish(text: string): boolean {
  return ENGLISH.test(text) && !ITALIAN.test(text);
}

/** «Neurograph» is «Sestante» in the portal; its environment variable is not shown either. */
function sanitize(text: string): string {
  return text
    .replace(/,?\s*SMT_NEUROGRAPH_[A-Z_]+/g, "")
    .replace(/Neurograph/g, "Sestante")
    .replace(/NEUROGRAPH/g, "SESTANTE");
}

/** A server or broker text for the portal: `text` in Italian, `detail` the original when
 * it was translated (null otherwise). */
export function serverText(code: string | null | undefined, message: string): { text: string; detail: string | null } {
  const clean = sanitize(message);
  for (const [pattern, italian] of KNOWN) {
    if (pattern.test(message)) return { text: italian, detail: clean };
  }
  if (looksEnglish(message)) {
    const italian = (code && BY_CODE[code]) || "Operazione non riuscita";
    return { text: italian, detail: clean };
  }
  return { text: clean, detail: null };
}

export function errorMessage(err: unknown, fallback = "Operazione non riuscita"): string {
  if (err instanceof ApiError && err.message) return serverText(err.code, err.message).text;
  return err instanceof Error && err.message ? sanitize(err.message) : fallback;
}

/** The server's original text of an error `errorMessage` translated, else null. */
export function errorDetail(err: unknown): string | null {
  if (err instanceof ApiError && err.message) return serverText(err.code, err.message).detail;
  return null;
}

/** The form field an API error refers to (`details.field`), if any. */
export function errorField(err: unknown): string | null {
  if (!(err instanceof ApiError) || typeof err.details !== "object" || err.details === null) return null;
  const field = (err.details as { field?: unknown }).field;
  return typeof field === "string" ? field : null;
}

/** Telegram's descriptions the outbox sees most (telegram/client.py puts them after
 * «Errore Telegram (codice N):»). */
const TELEGRAM: Rule[] = [
  [/message is too long/i, "Messaggio troppo lungo per Telegram"],
  [/can't parse entities/i, "Formattazione del messaggio non accettata da Telegram"],
  [/message text is empty/i, "Messaggio vuoto"],
  [/file is too big|request entity too large/i, "Documento troppo grande per Telegram"],
  [/bot was blocked|bot was kicked/i, "Il bot è stato bloccato o tolto dal gruppo"],
];

/**
 * An outbox error in Italian (revisione 15/12, 1·M9): the server's own texts are already
 * Italian; Telegram's English description after «Errore Telegram (codice N):» becomes a
 * known Italian phrase, or just the code, with the original as `detail`.
 */
export function telegramError(message: string): { text: string; detail: string | null } {
  const m = /^(Errore Telegram \(codice \d+\)):\s*(.*)$/s.exec(message);
  if (!m) return { text: message, detail: null };
  for (const [pattern, italian] of TELEGRAM) {
    if (pattern.test(m[2])) return { text: italian, detail: message };
  }
  return m[2] ? { text: m[1], detail: message } : { text: message, detail: null };
}

