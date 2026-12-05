/**
 * «Fiume dei flussi», the frame loop: at most `fps` frames a second while something moves,
 * `slowFps` while only a slow animation runs (a breathing agent, the pills' fading glow,
 * the mini chart scrolling), none when nothing moves (restarted by `wake`), none while the
 * page is hidden. The clock and the timers come from `env` (tests use fake ones).
 */
export type Motion = "active" | "slow" | "still";

/** what a frame reports: how much moves, and (when still) in how many ms something is due */
export interface FrameReport {
  motion: Motion;
  dueInMs?: number | null;
}

export interface LoopEnv {
  raf: (cb: (t: number) => void) => number;
  caf: (id: number) => void;
  setTimer: (cb: () => void, ms: number) => unknown;
  clearTimer: (id: unknown) => void;
}

export interface LoopOptions {
  fps: number;
  slowFps: number;
}

/** a frame comes a little early on a display refresh not a multiple of the rate */
const EARLY = 0.85;

export function browserEnv(): LoopEnv | null {
  if (typeof requestAnimationFrame === "undefined") return null;
  return {
    raf: (cb) => requestAnimationFrame(cb),
    caf: (id) => cancelAnimationFrame(id),
    setTimer: (cb, ms) => setTimeout(cb, ms),
    clearTimer: (id) => clearTimeout(id as ReturnType<typeof setTimeout>),
  };
}

export class FrameLoop {
  private raf = 0;
  private timer: unknown = null;
  private lastDraw = -1e9;
  private motion: Motion = "active";
  private hidden = false;
  private dead = false;
  /** frames drawn (a test and benchmark hook) */
  frames = 0;

  constructor(
    private readonly step: (now: number) => FrameReport,
    private readonly opts: LoopOptions,
    private readonly env: LoopEnv,
  ) {}

  /** something changed: draw soon (no-op while hidden or already running) */
  wake(): void {
    if (this.dead || this.hidden) return;
    if (this.motion !== "active") {
      this.motion = "active";
      this.clearTimer();
    }
    if (!this.raf && !this.timer) this.raf = this.env.raf(this.tick);
  }

  /** the page or the TV screen is hidden: no frame until shown again */
  setHidden(b: boolean): void {
    if (this.hidden === b) return;
    this.hidden = b;
    if (b) this.stop();
    else this.wake();
  }

  isRunning(): boolean {
    return !!this.raf || !!this.timer;
  }

  isHidden(): boolean {
    return this.hidden;
  }

  destroy(): void {
    this.dead = true;
    this.stop();
  }

  private stop(): void {
    if (this.raf) this.env.caf(this.raf);
    this.raf = 0;
    this.clearTimer();
  }

  private clearTimer(): void {
    if (this.timer !== null) this.env.clearTimer(this.timer);
    this.timer = null;
  }

  private interval(): number {
    return 1000 / (this.motion === "slow" ? this.opts.slowFps : this.opts.fps);
  }

  private readonly tick = (now: number): void => {
    this.raf = 0;
    if (this.dead || this.hidden) return;
    if (now - this.lastDraw < this.interval() * EARLY) {
      this.raf = this.env.raf(this.tick); // too soon for the cap: skip this refresh
      return;
    }
    this.lastDraw = now;
    this.frames++;
    const r = this.step(now);
    this.motion = r.motion;
    if (r.motion === "active") this.raf = this.env.raf(this.tick);
    else if (r.motion === "slow") this.later(this.interval());
    else if (r.dueInMs != null) this.later(Math.max(0, r.dueInMs));
    // still with nothing due: the loop stops until the next wake
  };

  private later(ms: number): void {
    this.timer = this.env.setTimer(() => {
      this.timer = null;
      if (!this.dead && !this.hidden) this.raf = this.env.raf(this.tick);
    }, ms);
  }
}
