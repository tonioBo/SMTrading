import { describe, expect, it } from "vitest";
import type { SignalSymbol } from "@/api/types";
import { explainEntry, explainExit, TYPE_WORDS } from "./signalWords";
import { STRATEGY_LABELS } from "./signals";

function sym(over: Partial<SignalSymbol>): SignalSymbol {
  return {
    symbol: "X", last: "100", indicator: null, value_closed: null, value_now: null, threshold: null,
    direction: null, distance: null, triggered_closed: false, triggered_now: false, as_of: null, ...over,
  };
}

describe("the strategy types added on 05/12", () => {
  it("have a word and a label for every new type", () => {
    for (const t of ["bollinger", "keltner", "macd_cross", "volume_breakout", "stochastic", "ibs",
      "down_streak", "high_52w", "supertrend", "turn_of_month"]) {
      expect(TYPE_WORDS[t]).toBeTruthy();
      expect(STRATEGY_LABELS[t]).toBeTruthy();
    }
  });

  it("shows counts as whole numbers and oscillators with one decimal", () => {
    const streak = sym({ indicator: "Chiusure in calo di fila", value_closed: "2", threshold: "3", direction: "above", distance: "1" });
    expect(explainEntry(streak, "down_streak")).toBe("Chiusure in calo di fila 2 — sotto 3: nessun segnale (manca 1)");
    const stoch = sym({ indicator: "Stocastico 14", value_closed: "12.345", threshold: "20", direction: "below", distance: "-7.655", triggered_closed: true });
    expect(explainEntry(stoch, "stochastic")).toBe("Stocastico 14 12,3 — sotto 20,0: segnale d'ingresso");
  });

  it("keeps the threshold in the words of a turn-of-month exit", () => {
    const s = sym({
      position: { qty: "1", avg_price: "100" },
      exit: { rule: "Dal giorno feriale 3 del mese", value: "1", threshold: "2", distance: "1", triggered: false },
    });
    expect(explainExit(s, "turn_of_month")).toBe("uscita: Dal giorno feriale 3 del mese · attuale 1 — non ancora");
  });
});

describe("the lab strategies (type lab)", () => {
  it("are «codice dello Sperimentatore» and read the code's nightly signal", () => {
    expect(TYPE_WORDS.lab).toBe("codice dello Sperimentatore");
    expect(STRATEGY_LABELS.lab).toBe("codice dello Sperimentatore");
    expect(explainEntry(sym({ last: null, triggered_closed: true, triggered_now: true }), "lab")).toBe("segnale d'ingresso del codice (stanotte)");
    expect(explainEntry(sym({ last: null }), "lab")).toBe("nessun segnale d'ingresso stanotte");
    expect(explainEntry(sym({ last: null, triggered_closed: null, triggered_now: null }), "lab")).toBe("nessun segnale stanotte");
    const held = sym({
      last: null,
      position: { qty: "2", avg_price: "50" },
      exit: { rule: "Segnale d'uscita del codice", value: null, threshold: null, distance: null, triggered: true },
    });
    expect(explainExit(held, "lab")).toBe("uscita: Segnale d'uscita del codice — segnale d'uscita (stanotte)");
  });
});
