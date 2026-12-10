/**
 * The TV's sounds (spec «Suoni»): synthesised with Web Audio (no file to download).
 *
 * Event sounds, for real events the server reports: fills, stop/target, health red/back to
 * ok, and (Matteo 10/12, «metti anche più suoni») an order refused, money moving on a real
 * account, a grave news item on a held symbol, a halt or the kill switch. At most one every
 * MIN_GAP_MS, the extra ones merged into the most important one (PRIORITY).
 *
 * Flow ticks (Matteo 10/12, «mi aspetto suoni anche nei flussi ad ogni flusso»): on the
 * Flow screen, a soft short tick for each comet, by flow type (FLOW_TICKS), FLOW_TICK_GAIN
 * of an event sound. Never over an event sound: none while one plays, is waiting or was
 * played within MIN_GAP_MS; at most one every FLOW_GAP_MS (a burst is one tick). Off with
 * the portal's «Suoni dei flussi» (`sound.flows`).
 *
 * Off by default; nothing during the quiet hours (the server says `quiet_now`).
 * A TV browser may keep the audio suspended until a key is pressed: `blocked()` tells the
 * page to show «premi OK sul telecomando per attivare i suoni», and `unlock()` resumes it.
 */
import type { FlowEvent } from "@/api/types";
import type { TvSound, TvSoundEvent, TvSoundKind } from "@/api/tvTypes";

export const MIN_GAP_MS = 4_000;
/** flow ticks: at most one every FLOW_GAP_MS */
export const FLOW_GAP_MS = 400;
/** a flow tick's loudness, against an event sound's 1 */
export const FLOW_TICK_GAIN = 0.12;
/** the master gain at volume 100: moderate */
export const MAX_GAIN = 0.5;
const SEEN_MAX = 1_000;

export interface Tone {
  freq: number;
  /** seconds from the sound's start */
  start: number;
  dur: number;
  type: OscillatorType;
  /** the peak, 0..1 of the master volume (default 1) */
  gain?: number;
}

const note = (freq: number, start: number, dur: number, type: OscillatorType = "sine", gain?: number): Tone => ({ freq, start, dur, type, ...(gain !== undefined ? { gain } : {}) });

/** buy/sell: one soft chime each (A5 / E5); stop: two notes down; target: two notes up;
 * health red: a low clear tone twice; back to ok: a gentle rising pair;
 * order refused: a short soft «no» (G4 then E♭4, round triangle); money on a real account:
 * a light coin (B5 then E6); grave news on a held symbol: a bell twice then a fifth below
 * (D5 D5 G4); halt / kill switch: three low pulses and a lower close (G3 G3 G3 D3), the
 * most serious */
export const TONES: Record<TvSoundKind, Tone[]> = {
  fill_buy: [note(880, 0, 0.45)],
  fill_sell: [note(659.25, 0, 0.45)],
  stop: [note(659.25, 0, 0.3), note(440, 0.28, 0.5)],
  target: [note(523.25, 0, 0.3), note(783.99, 0.28, 0.5)],
  health_bad: [note(220, 0, 0.5, "triangle"), note(220, 0.6, 0.6, "triangle")],
  health_ok: [note(523.25, 0, 0.25), note(659.25, 0.22, 0.45)],
  order_rejected: [note(392, 0, 0.18, "triangle"), note(311.13, 0.17, 0.4, "triangle")],
  cash_movement: [note(987.77, 0, 0.12, "sine", 0.8), note(1318.51, 0.09, 0.5, "sine", 0.8)],
  news_grave: [note(587.33, 0, 0.35, "triangle"), note(587.33, 0.4, 0.35, "triangle"), note(392, 0.8, 0.7, "triangle")],
  risk_halt: [note(196, 0, 0.28, "triangle"), note(196, 0.34, 0.28, "triangle"), note(196, 0.68, 0.28, "triangle"), note(146.83, 1.02, 0.75, "triangle")],
};

export const PRIORITY: Record<TvSoundKind, number> = {
  risk_halt: 7,
  health_bad: 6,
  stop: 5,
  news_grave: 5,
  order_rejected: 4,
  target: 3,
  cash_movement: 3,
  health_ok: 2,
  fill_sell: 1,
  fill_buy: 1,
};

// -- flow ticks ---------------------------------------------------------------------------

export type FlowTickKind = "agent" | "tool" | "order" | "source";

/** a soft tick per flow, the notes of one pentatonic chord (they never clash): agent ↔ agent
 * (a run, an exchange, a wake-up) G5; a tool call / MCP / the portal, a tiny high D6; an
 * order (sent, refused, filled, a place_* call) a round C5; news and sources (connectors,
 * the local model, the price history, Sestante) E5 */
export const FLOW_TICKS: Record<FlowTickKind, Tone[]> = {
  agent: [note(783.99, 0, 0.09, "sine", FLOW_TICK_GAIN)],
  tool: [note(1174.66, 0, 0.05, "sine", FLOW_TICK_GAIN * 0.8)],
  order: [note(523.25, 0, 0.11, "triangle", FLOW_TICK_GAIN)],
  source: [note(659.25, 0, 0.08, "sine", FLOW_TICK_GAIN)],
};

const AGENT_KINDS = new Set(["exchange", "run", "wake"]);
const ORDER_KINDS = new Set(["order_sent", "order_rejected", "fill", "auto", "twin"]);
const SOURCE_KINDS = new Set(["conn", "news_llm", "export", "lab"]);

/** the flow type of a river event (its comet) */
export function flowTickKind(ev: Pick<FlowEvent, "kind" | "hops">): FlowTickKind {
  if (ORDER_KINDS.has(ev.kind) || (ev.kind === "mcp" && /^place_/.test(ev.hops[0] ?? ""))) return "order";
  if (AGENT_KINDS.has(ev.kind)) return "agent";
  if (SOURCE_KINDS.has(ev.kind) || ev.kind.startsWith("storico") || ev.kind.startsWith("ng_")) return "source";
  return "tool";
}

function defaultContext(): AudioContext | null {
  try {
    const w = window as unknown as { AudioContext?: typeof AudioContext; webkitAudioContext?: typeof AudioContext };
    const C = w.AudioContext ?? w.webkitAudioContext;
    return C ? new C() : null;
  } catch {
    return null;
  }
}

export class TvSounds {
  private readonly create: () => AudioContext | null;
  private ctx: AudioContext | null = null;
  private master: GainNode | null = null;
  private sound: TvSound | null = null;
  private seen = new Set<string>();
  private lastPlay = -Infinity;
  private lastTick = -Infinity;
  private pending: TvSoundKind | null = null;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private listeners = new Set<() => void>();
  private readonly stateChanged = () => this.listeners.forEach((l) => l());

  constructor(opts: { createContext?: () => AudioContext | null } = {}) {
    this.create = opts.createContext ?? defaultContext;
  }

  /** the user's settings, from every selection poll */
  configure(sound: TvSound): void {
    const wasBlocked = this.blocked();
    this.sound = sound;
    if (!sound.enabled) {
      this.cancelPending();
      this.closeContext();
    } else if (!this.ctx) {
      this.ctx = this.create();
      if (this.ctx) {
        this.master = this.ctx.createGain();
        this.master.connect(this.ctx.destination);
        this.ctx.addEventListener("statechange", this.stateChanged);
      }
    }
    if (this.master) this.master.gain.value = (Math.max(0, Math.min(100, sound.volume)) / 100) * MAX_GAIN;
    if (sound.quiet_now) this.cancelPending();
    if (wasBlocked !== this.blocked()) this.stateChanged();
  }

  /** sounds on, but the browser keeps the audio suspended */
  blocked(): boolean {
    return !!this.sound?.enabled && this.ctx !== null && this.ctx.state !== "running";
  }

  onChange(cb: () => void): () => void {
    this.listeners.add(cb);
    return () => this.listeners.delete(cb);
  }

  /** a key or click: the browser lets the audio start */
  unlock(): void {
    if (this.ctx && this.ctx.state === "suspended") {
      this.ctx.resume().then(this.stateChanged, () => {});
    }
  }

  seenCount(): number {
    return this.seen.size;
  }

  /** the first look: these events are already known, none of them plays */
  baseline(events: TvSoundEvent[]): void {
    events.forEach((e) => this.seen.add(e.id));
  }

  /** a comet on the Flow screen: a soft tick, unless an event sound plays, waits or just
   * played, another tick is younger than FLOW_GAP_MS, or the flows' sounds are off */
  flowEvent(ev: Pick<FlowEvent, "kind" | "hops">): boolean {
    return this.flowTick(flowTickKind(ev));
  }

  flowTick(kind: FlowTickKind): boolean {
    if (!this.allowed() || this.sound?.flows === false) return false;
    if (typeof document !== "undefined" && document.hidden) return false;
    const now = Date.now();
    if (this.timer !== null || now - this.lastPlay < MIN_GAP_MS || now - this.lastTick < FLOW_GAP_MS) return false;
    this.lastTick = now;
    this.tones(FLOW_TICKS[kind]);
    return true;
  }

  /** the poll's sound events: each id once; dropped when off, quiet or blocked */
  handle(events: TvSoundEvent[]): void {
    let best: TvSoundKind | null = null;
    for (const e of events) {
      if (this.seen.has(e.id)) continue;
      this.seen.add(e.id);
      if (!(e.kind in TONES)) continue;
      if (best === null || PRIORITY[e.kind] > PRIORITY[best]) best = e.kind;
    }
    if (this.seen.size > SEEN_MAX) this.seen = new Set([...this.seen].slice(-SEEN_MAX / 2));
    if (best === null || !this.allowed()) return;
    const now = Date.now();
    if (this.timer === null && now - this.lastPlay >= MIN_GAP_MS) {
      this.play(best);
      return;
    }
    if (this.pending === null || PRIORITY[best] > PRIORITY[this.pending]) this.pending = best;
    if (this.timer === null) {
      this.timer = setTimeout(() => {
        this.timer = null;
        const kind = this.pending;
        this.pending = null;
        if (kind && this.allowed()) this.play(kind);
      }, Math.max(0, this.lastPlay + MIN_GAP_MS - now));
    }
  }

  destroy(): void {
    this.cancelPending();
    this.closeContext();
    this.listeners.clear();
  }

  private allowed(): boolean {
    return !!this.sound?.enabled && !this.sound.quiet_now && this.ctx !== null && this.ctx.state === "running" && this.master !== null;
  }

  private play(kind: TvSoundKind): void {
    this.lastPlay = Date.now();
    this.tones(TONES[kind]);
  }

  private tones(list: Tone[]): void {
    const ctx = this.ctx!;
    const t0 = ctx.currentTime + 0.02;
    for (const tone of list) {
      const osc = ctx.createOscillator();
      const env = ctx.createGain();
      osc.type = tone.type;
      osc.frequency.setValueAtTime(tone.freq, t0);
      const start = t0 + tone.start;
      env.gain.setValueAtTime(0.0001, start);
      env.gain.linearRampToValueAtTime(tone.gain ?? 1, start + Math.min(0.02, tone.dur / 4));
      env.gain.exponentialRampToValueAtTime(0.0001, start + tone.dur);
      osc.connect(env);
      env.connect(this.master!);
      osc.onended = () => {
        osc.disconnect();
        env.disconnect();
      };
      osc.start(start);
      osc.stop(start + tone.dur + 0.05);
    }
  }

  private cancelPending(): void {
    if (this.timer !== null) clearTimeout(this.timer);
    this.timer = null;
    this.pending = null;
  }

  private closeContext(): void {
    if (!this.ctx) return;
    this.ctx.removeEventListener("statechange", this.stateChanged);
    this.ctx.close().catch(() => {});
    this.ctx = null;
    this.master = null;
  }
}
