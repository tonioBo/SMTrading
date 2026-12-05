import type { LoopEnv } from "@/components/flow/frameLoop";

/** a display refreshing at `hz` and timers, on a clock moved by hand (`run`) */
export function fakeDisplay(hz = 60) {
  let now = 0;
  let id = 0;
  const rafs = new Map<number, (t: number) => void>();
  const timers = new Map<number, { at: number; cb: () => void }>();
  const env: LoopEnv = {
    raf: (cb) => {
      rafs.set(++id, cb);
      return id;
    },
    caf: (i) => void rafs.delete(i),
    setTimer: (cb, ms) => {
      timers.set(++id, { at: now + ms, cb });
      return id;
    },
    clearTimer: (i) => void timers.delete(i as number),
  };
  /** `ms` of display refreshes; `tick` runs before each (a test moves its clock there) */
  const run = (ms: number, tick?: (now: number) => void) => {
    const end = now + ms;
    while (now + 1000 / hz <= end + 1e-9) {
      now += 1000 / hz;
      tick?.(now);
      for (const [k, t] of [...timers]) {
        if (t.at <= now) {
          timers.delete(k);
          t.cb();
        }
      }
      const due = [...rafs.values()];
      rafs.clear();
      due.forEach((cb) => cb(now));
    }
  };
  return { env, run, pending: () => rafs.size + timers.size, now: () => now };
}
