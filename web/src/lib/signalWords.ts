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

const LEVEL_TYPES = new Set(["rsi_reversion", "momentum"]);

/** RSI / ROC levels with one decimal; prices and averages with 2 (4 below 10). */
function shown(v: string | null | undefined, level: boolean, scale?: number): string {
  const n = num(v);
  if (v == null || n == null) return "—";
  return formatDecimal(v, level ? 1 : Math.abs(scale ?? n) < 10 ? 4 : 2);
}

/** The entry rule in words on the newest value (the forming bar's when there is one):
 * «RSI 14 27,0 — sotto 30,0: segnale d'ingresso», «… — sopra 30,0: nessun segnale (manca
 * 15,2)», «SMA 20 101,00 — sopra SMA 50 (100,00): attende un nuovo incrocio». */
export function explainEntry(s: SignalSymbol, type?: string | null): string {
  const level = type != null && LEVEL_TYPES.has(type);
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
  const level = type != null && LEVEL_TYPES.has(type);
  const threshold = level ? "" : ` (${shown(s.exit.threshold, false)})`;
  const verdict = s.exit.triggered ? "segnale d'uscita" : "non ancora";
  return `uscita: ${s.exit.rule}${threshold} · attuale ${shown(s.exit.value, level)} — ${verdict}`;
}
