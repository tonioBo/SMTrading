/**
 * «Fiume dei flussi», the «moviola» without empty stretches (pure): where the replay clock
 * jumps over a stretch with nothing to show, and how the jump is told on the replay bar.
 */
/** screen time (ms) beyond which a wait for the next event is skipped */
export const IDLE_GAP_MS = 1_500;
/** screen time (ms) left before the next event after a jump, so its comet is seen coming */
export const IDLE_LEAD_MS = 400;
/** a jump this long (real time) or more is told on the replay bar («salto di …») */
export const SKIP_NOTE_MIN_MS = 60_000;

/**
 * Where the replay clock jumps to skip an empty stretch, or null to play on: when the next
 * event (`next`, null when none is loaded after the clock) is more than IDLE_GAP_MS of
 * screen time away at `speed`, the clock goes to IDLE_LEAD_MS of screen time before it.
 * Never past `horizon` (the pages loaded so far: a page still to come may hold an event);
 * with nothing left once everything is loaded (`horizon` ≥ `end`), straight to `end`.
 * The clock stays real time: it only moves forward, faster over the empty stretch.
 */
export function idleJump(clock: number, next: number | null, speed: number, horizon: number, end: number): number | null {
  const s = Math.max(speed, 1e-9);
  let target: number;
  if (next !== null) target = next - IDLE_LEAD_MS * s;
  else if (horizon >= end) target = end;
  else return null; // the next page may hold an event: wait for it
  target = Math.min(target, horizon, end);
  return (target - clock) / s > IDLE_GAP_MS ? target : null;
}

/** «salto di 2 h 05 min», «salto di 12 min», «salto di 45 s»: real time skipped */
export function skipLabel(ms: number): string {
  const sec = Math.max(0, Math.round(ms / 1000));
  if (sec < 60) return `salto di ${sec} s`;
  const min = Math.round(sec / 60);
  if (min < 60) return `salto di ${min} min`;
  const h = Math.floor(min / 60);
  const m = min % 60;
  return m ? `salto di ${h} h ${String(m).padStart(2, "0")} min` : `salto di ${h} h`;
}
