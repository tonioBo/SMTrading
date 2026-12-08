/** Options in the portal (spec opzioni §3): quantities are share-equivalents, 1 contract =
 * 100 shares. The one place a contract count becomes an order qty is `toOptionQty`; the
 * order form never shows `qty` for an option. */
import { addDecimal, multiplyDecimal, subtractDecimal } from "@/lib/decimal";

export const OPTION_MULTIPLIER = 100;

/** Whole contracts (a positive integer, as typed) → the order's qty, else null. */
export function toOptionQty(contracts: number | string): string | null {
  const text = String(contracts).trim();
  if (!/^\d+$/.test(text)) return null;
  const n = Number(text);
  if (!Number.isSafeInteger(n) || n <= 0) return null;
  return String(n * OPTION_MULTIPLIER);
}

/** A buy to open: the premium paid (price × 100 × contracts), its maximum loss (the
 * premium, fees apart) and the breakeven at expiry (call: strike + price; put: strike −
 * price). Plain decimal strings in the contract's currency (USD). */
export function optionFacts({ right, strike, price, contracts }: { right: "call" | "put"; strike: string; price: string; contracts: number }): {
  premium: string | null;
  maxLoss: string | null;
  breakeven: string | null;
} {
  const qty = toOptionQty(contracts);
  const premium = qty ? multiplyDecimal(price, qty) : null;
  const breakeven = right === "call" ? addDecimal(strike, price) : subtractDecimal(strike, price);
  return { premium, maxLoss: premium, breakeven };
}

/** «1 contratto», «2 contratti» (the sign dropped: the side says it). */
export function contractsLabel(contracts: number): string {
  const n = Math.abs(contracts);
  return `${n} ${n === 1 ? "contratto" : "contratti"}`;
}
