import type { SignalSymbol } from "@/api/types";
import { formatDecimal } from "@/lib/format";
import { signalBadge } from "@/lib/signals";

/** The strategy types in a word or two («Segnali» page: one compact row per strategy). */
export const TYPE_WORDS: Record<string, string> = {
  rsi_reversion: "rimbalzo",
  momentum: "forza relativa",
  breakout: "rottura",
  sma_cross: "incrocio di medie",
  donchian: "canali",
  buy_and_hold: "compra e tieni",
  bollinger: "bande di Bollinger",
  keltner: "canale di Keltner",
  macd_cross: "incrocio MACD",
  volume_breakout: "rottura con volume",
  stochastic: "stocastico",
  ibs: "forza della giornata",
  down_streak: "giorni in calo",
  high_52w: "vicino ai massimi",
  supertrend: "supertrend",
  turn_of_month: "fine mese",
  lab: "codice dello Sperimentatore",
};

export type SymbolState = "ready" | "held" | "waiting";

function num(value: string | null | undefined): number | null {
  if (value == null || value.trim() === "") return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}

/** A symbol's place in a strategy's counts: ready to enter (the entry fires now or on the
 * close, no position nor resting entry), in position, or waiting (everything else). */
export function symbolState(s: SignalSymbol, type?: string | null): SymbolState {
  const tone = signalBadge(s, type).tone;
  if (tone === "held") return "held";
  return tone === "now" || tone === "closed" ? "ready" : "waiting";
}

/** The exit rule fires while in position. */
export function exitFires(s: SignalSymbol): boolean {
  return s.position != null && s.exit?.triggered === true;
}

const LEVEL_TYPES = new Set(["rsi_reversion", "momentum", "stochastic", "ibs"]);
/** Entry values that are counts (days), shown as whole numbers. */
const COUNT_TYPES = new Set(["down_streak", "turn_of_month"]);
/** Exit rules whose threshold is already in the rule's words (levels, days of the month). */
const WORDED_EXIT_TYPES = new Set([...LEVEL_TYPES, "turn_of_month"]);

type Scale = boolean | "count";

/** RSI / ROC levels with one decimal; counts whole; prices and averages with 2 (4 below 10). */
function shown(v: string | null | undefined, level: Scale, scale?: number): string {
  const n = num(v);
  if (v == null || n == null) return "—";
  if (level === "count") return formatDecimal(v, 0);
  return formatDecimal(v, level ? 1 : Math.abs(scale ?? n) < 10 ? 4 : 2);
}

/** The entry rule in words on the newest value (the forming bar's when there is one):
 * «RSI 14 27,0 — sotto 30,0: segnale d'ingresso», «… — sopra 30,0: nessun segnale (manca
 * 15,2)», «SMA 20 101,00 — sopra SMA 50 (100,00): attende un nuovo incrocio». */
export function explainEntry(s: SignalSymbol, type?: string | null): string {
  if (type === "lab") {
    // the code's signal of the last night: no values, no «se chiudesse ora»
    if (s.triggered_closed == null) return "nessun segnale stanotte";
    return s.triggered_closed ? "segnale d'ingresso del codice (stanotte)" : "nessun segnale d'ingresso stanotte";
  }
  const level: Scale = type != null && COUNT_TYPES.has(type) ? "count" : type != null && LEVEL_TYPES.has(type);
  const current = s.value_now ?? s.value_closed;
  const distance = num(s.distance);
  if (num(current) == null || num(s.threshold) == null || s.direction == null || distance == null) return "dati non disponibili";
  const v = shown(current, level);
  const t = shown(s.threshold, level);
  const fired = s.triggered_now === true || s.triggered_closed === true;
  const blocked = !fired && distance <= 0 && (s.filters ?? []).some((f) => !f.passed);
  const gap = shown(String(Math.abs(distance)), level, num(s.threshold) ?? undefined); // decimals of the threshold
  if (s.direction === "cross_up") {
    const [fast, slow = "la lenta"] = (s.indicator ?? "veloce / la lenta").split(" / ");
    const verdict = fired
      ? "incrocio al rialzo: segnale d'ingresso"
      : blocked
        ? "bloccato dal filtro"
        : distance <= 0
          ? "attende un nuovo incrocio"
          : `nessun segnale (manca ${gap})`;
    return `${fast} ${v} — ${distance <= 0 ? "sopra" : "sotto"} ${slow} (${t}): ${verdict}`;
  }
  const past = distance <= 0;
  const side = s.direction === "below" ? (past ? "sotto" : "sopra") : past ? "sopra" : "sotto";
  const verdict = fired
    ? "segnale d'ingresso"
    : blocked
      ? "soglia raggiunta, bloccato dal filtro"
      : past
        ? "soglia raggiunta, nessun segnale nuovo"
        : `nessun segnale (manca ${gap})`;
  return `${s.indicator ?? "valore"} ${v} — ${side} ${t}: ${verdict}`;
}

/** The exit rule in words while in position: «uscita: RSI 14 sopra 70 · attuale 75,5 — segnale d'uscita». */
export function explainExit(s: SignalSymbol, type?: string | null): string | null {
  if (!s.position || !s.exit) return null;
  if (type === "lab") return `uscita: ${s.exit.rule} — ${s.exit.triggered ? "segnale d'uscita (stanotte)" : "non ancora"}`;
  const worded = type != null && WORDED_EXIT_TYPES.has(type);
  const level: Scale = type === "turn_of_month" ? "count" : worded;
  const threshold = worded ? "" : ` (${shown(s.exit.threshold, false)})`;
  const verdict = s.exit.triggered ? "segnale d'uscita" : "non ancora";
  return `uscita: ${s.exit.rule}${threshold} · attuale ${shown(s.exit.value, level)} — ${verdict}`;
}
