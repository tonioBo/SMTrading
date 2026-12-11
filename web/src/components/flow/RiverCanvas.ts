/**
 * The «Fiume dei flussi» renderer (Canvas 2D, no React): the drawing of the approved sketch
 * (docs/design-sketches/fiume-pro.html) on real data. Nodes and links come from the map
 * (GET /api/flow/map), band widths from the summary (`links[*].calls` over the window),
 * comets from the real events, each replayed `REPLAY_DELAY_MS` after its time on the server
 * clock, so the traffic flows smoothly between two polls. Nothing is invented: no event,
 * no comet; no traffic, thin bands.
 *
 * v2: a replay mode (a past window on its own clock, at 1×–300×, with jumps; the empty
 * stretches skipped, `idle.ts`), a click on
 * a comet (the page opens its story) or on a node (the page may open its lens), health
 * rings around the nodes and a spend badge under the agents.
 *
 * Connectors (01/12, «Fonti» ribbon 02/12): every enabled connector (a node with a `hub`,
 * `conn:<name>`) is a pill in the «Fonti» ribbon along the bottom of the river, in two
 * labelled groups, «Prezzi» and «Fonti dati»: its full name and a status dot (ok, errore,
 * attenzione = quota, sconosciuto). A pill glows when the connector served a call and fades
 * over PILL_GLOW_MS; each real call is a comet from the pill up to its hub along a gentle
 * curve, so a link shows only while it is used. The ribbon's height is kept out of the
 * columns (which keep their spacing in what is left); pills wrap to two rows and their type
 * shrinks a little, names are cut only below PILL_MIN_CHARS. The TV draws larger pills
 * (`{ tv: true }`).
 *
 * Light renderer (05/12, same drawing): what does not move (column heads and guides, the
 * bands, the nodes, their names and rings, the ribbon) is drawn once on two cached layers,
 * redrawn only when the map, the data, the layout, the focus or the size change; each
 * frame copies them and draws what moves (particles, comets, glows, flashes, chips). At
 * most FPS frames a second (FPS_TV on the TV), SLOW_FPS while only a slow animation runs,
 * none when nothing moves or the page is hidden (`frameLoop.ts`); pixel density capped
 * (DPR_MAX, DPR_MAX_TV); at most MAX_PULSES comets (MAX_PULSES_TV), and comets leaving
 * together on the same link merge into a thicker one (MERGE_T).
 */
import type { FlowEvent, FlowHealthState, FlowMap, FlowSummary } from "@/api/types";
import { browserEnv, FrameLoop, type FrameReport, type LoopEnv, type Motion } from "./frameLoop";
import { idleJump, SKIP_NOTE_MIN_MS } from "./idle";
import { blurStep, type Sprite, SpriteCache, spriteCanvas } from "./sprites";

/** colour per node kind (the sketch's palette) */
export const KIND_COLORS: Record<string, string> = {
  agent: "#7c9cff",
  core: "#34e0c4",
  broker: "#ffb347",
  data: "#5fd3ff",
  ng: "#d78bff",
  tg: "#4fc3f7",
  db: "#9fb4d9",
  conn: "#7fe3ff",
};
export const ERROR_COLOR = "#ff4d6d";
/** the health ring of a node */
export const HEALTH_COLORS: Record<FlowHealthState, string> = {
  ok: "rgba(52,224,196,.35)",
  attenzione: "#ffb347",
  errore: "#ff4d6d",
  sconosciuto: "rgba(139,153,195,.45)",
};
/** what an agent is doing in Paperclip (running / idle / paused / error) */
export type AgentState = "lavora" | "dorme" | "in pausa" | "errore";
export const AGENT_STATE_OF: Record<string, AgentState> = { running: "lavora", idle: "dorme", active: "dorme", paused: "in pausa", error: "errore" };
/** the agents' rings from their Paperclip status (the portal page and the TV screen) */
export function agentStatesOf(list: { key: string; status: string | null }[]): Record<string, AgentState> {
  const out: Record<string, AgentState> = {};
  for (const a of list) {
    const st = a.status ? AGENT_STATE_OF[a.status] : undefined;
    if (st) out[a.key] = st;
  }
  return out;
}
/** the fill of a connector's satellite, by its health */
export const SATELLITE_COLORS: Record<FlowHealthState, string> = {
  ok: "#34e0c4",
  attenzione: "#ffb347",
  errore: "#ff4d6d",
  sconosciuto: "#8b99c3",
};
export const satelliteColor = (state: FlowHealthState | undefined): string => SATELLITE_COLORS[state ?? "sconosciuto"];

/** the «Fonti» ribbon: pill type (portal / TV), the glow after a served call, the shortest
 * a name is ever cut to, at most two rows */
const PILL_FONT_PX = 12;
const PILL_FONT_TV_PX = 16;
export const PILL_GLOW_MS = 20_000;
const PILL_MIN_CHARS = 10;
const RIBBON_ROWS = 2;
const RIBBON_GROUPS: { hub: string; label: string }[] = [
  { hub: "px", label: "PREZZI" },
  { hub: "ds", label: "FONTI DATI" },
];

interface Pill {
  key: string;
  text: string;
  x: number;
  y: number;
  w: number;
  h: number;
}

export interface RiverOptions {
  /** the TV screen: satellites' names in larger type, readable from a few metres; a lighter
   * renderer (FPS_TV frames a second, DPR_MAX_TV, MAX_PULSES_TV comets at once) */
  tv?: boolean;
  /** the frame loop's clock and timers (tests); null: no loop, frames only by hand */
  env?: LoopEnv | null;
}

export interface Box {
  key: string;
  x0: number;
  y0: number;
  x1: number;
  y1: number;
}

export const kindColor = (kind: string): string => KIND_COLORS[kind] ?? KIND_COLORS.core;

/** the six columns, left to right (FlowNode.column) */
export const COLUMN_HEADS: { title: string; sub: string }[] = [
  { title: "AGENTI", sub: "chi decide" },
  { title: "ORCHESTRA", sub: "sveglia gli agenti" },
  { title: "PORTA MCP", sub: "ingresso in SMTrading" },
  { title: "MOTORE E DATI", sub: "controlli, archivio, prezzi" },
  { title: "USCITE", sub: "invio, simulazione, avvisi" },
  { title: "BROKER", sub: "dove si eseguono gli ordini" },
];

export type Origin = "agent" | "rules" | "system";
/** who starts an event, for the 2-minute timeline */
export const ORIGINS: { key: Origin; label: string; color: string }[] = [
  { key: "agent", label: "Agenti", color: "#8aa4ff" },
  { key: "rules", label: "Regole automatiche", color: "#34e0c4" },
  { key: "system", label: "Sistema", color: "#5fd3ff" },
];
export function originOf(e: FlowEvent): Origin {
  if (e.who.startsWith("agent:")) return "agent";
  return e.who === "rules" ? "rules" : "system";
}

/** an order on its way: an order sent to a broker, or an agent's place_* call */
export function isOrderEvent(e: FlowEvent): boolean {
  return e.kind === "order_sent" || (e.kind === "mcp" && /^place_/.test(e.hops[0] ?? ""));
}

export const REPLAY_DELAY_MS = 2_500;
/** a late event (its time already played) is spread over the next poll interval */
const SPREAD_MS = 2_000;
/** older than this behind the replay clock: history only (diary, timeline), no comet */
const LATE_MS = 15_000;
const KEEP_MS = 15 * 60_000;
const TIMELINE_S = 120;
/** comets drawn at once (portal, TV): beyond, an event joins the diary and the timeline
 * only; an event riding a merged comet does not count */
export const MAX_PULSES = 150;
export const MAX_PULSES_TV = 80;
/** a new comet on the same link, way and colour as one this young (0..1 of its run) rides
 * with it: one thicker, brighter comet for both, each event goes on along its own path */
export const MERGE_T = 0.15;
/** the busiest band's widest stroke (Matteo 10/12: prices and history, always busy, were
 * «troppo ciccioni»): bands grow with the square root of their traffic, up to this or 6% of
 * the river's height, whichever is smaller */
export const BAND_MAX_PX = 18;

/** a band's width: 1.5 px with no traffic, up to BAND_MAX_PX for the busiest link; the square
 * root keeps the quieter links readable next to it; `fit` shrinks all when a column overflows */
export function bandWidth(rate: number, maxRate: number, avail: number, fit: number): number {
  if (rate <= 0 || maxRate <= 0) return 1.5;
  const top = Math.min(BAND_MAX_PX, avail * 0.06) * fit;
  return 1.5 + top * Math.sqrt(Math.min(1, rate / maxRate));
}
/** frames a second at most (portal, TV), and while only a slow animation runs */
export const FPS = 30;
export const FPS_TV = 20;
export const SLOW_FPS = 8;
/** pixel density at most (portal, TV) */
export const DPR_MAX = 1.5;
export const DPR_MAX_TV = 1;
/** a glow or a heat below this is over (under half a colour step: invisible) */
const FADED = 0.002;
/** the longest step of a frame (s): a slower frame or a hidden tab moves no further */
const MAX_STEP_S = 0.15;
/** events waiting for their comet: beyond, the oldest join the history */
export const QUEUE_MAX = 500;
/** replay: comets started in one frame at most (a dense second at 300×), the rest join
 * the diary and the timeline */
export const REPLAY_BURST = 40;
/** a click this close to a comet's head selects it */
const COMET_HIT = 12;
/** events kept before the map arrives, and with a node the map does not have yet */
const WAITING_MAX = 2_000;
/** a comet's glow sprites: radii in device pixels (each drawn at most 3× smaller) */
const GLOW_TIERS = [6, 16, 48];
const PARTICLE_R = 1.4;
/** sprites copied on the device grid are drawn per quarter of a pixel past it */
const PHASES = 4;
const BW = 14; // node bar width
const TOP = 54; // below the column heads
const BOTTOM_PAD = 18;
const FONT = "Inter, system-ui, -apple-system, 'Segoe UI', sans-serif";
const MONO = "'JetBrains Mono', ui-monospace, Consolas, monospace";

export type HoverTarget = { node?: string; link?: string; x: number; y: number };
/** an empty stretch the replay jumped over: from → to (server ms, real times) */
export type ReplaySkip = { from: number; to: number; seq: number };

interface Port {
  y0: number;
  y1: number;
}
interface Particle {
  t: number;
  lat: number;
  v: number;
  f: boolean;
}
interface RNode {
  key: string;
  label: string;
  kind: string;
  column: number;
  /** a satellite's hub (a connector beside «Prezzi» or «Fonti dati»), else null */
  hub: string | null;
  /** a connector's pill in the «Fonti» ribbon (the node's x, y: its centre) */
  pill?: Pill;
  col: string;
  x: number;
  y: number;
  h: number;
  heat: number;
  right: RLink[];
  left: RLink[];
}
interface RLink {
  key: string;
  L: string;
  R: string;
  loop: boolean;
  /** a connector's link (L the hub, R the pill): never drawn, only its comets */
  spoke: boolean;
  w: number;
  wT: number;
  rate: number;
  glow: number;
  parts: Particle[];
  dirF: number;
  dirB: number;
  pL: Port | null;
  pR: Port | null;
  _pL: Port | null;
  _pR: Port | null;
  _geo?: Geo;
  _band?: Band;
}
interface Pulse {
  /** the events riding it (1, or more once merged) and the others' next hops */
  n: number;
  more: (() => void)[];
  evId: string;
  ev: FlowEvent;
  link: RLink;
  fwd: boolean;
  t: number;
  col: string;
  label: string;
  done: () => void;
}
interface Flash {
  key: string;
  col: string;
  t: number;
  bad: boolean;
}
interface Seen {
  t: number;
  ev: FlowEvent;
}
interface Queued {
  at: number;
  ev: FlowEvent;
}

/** a link's curve for the frame (`ver`: the layout it was taken from) */
interface Geo {
  ver: number;
  spoke: boolean;
  xa: number;
  xb: number;
  c1: number;
  c2: number;
  a: Port;
  b: Port;
}

/** a glowing band's shape and gradient, for the layout `ver` and the context `g` */
interface Band {
  ver: number;
  g: CanvasRenderingContext2D;
  grad: CanvasGradient;
  fill: Path2D;
  edge: Path2D;
}

/** per colour: a comet's glow (white-hot head, tail) by size tier, a particle */
interface Dots {
  head: (Sprite | null)[];
  tail: (Sprite | null)[];
  /** by quarter-pixel phase (y × 4 + x) */
  part: (Sprite | null)[];
}

/** a cached layer: an offscreen canvas and what it holds */
interface Layer {
  cv: HTMLCanvasElement;
  g: CanvasRenderingContext2D;
  key: string;
}

function sameSet(a: Set<string> | null, b: Set<string> | null): boolean {
  if (a === b) return true;
  if (!a || !b || a.size !== b.size) return false;
  for (const k of a) if (!b.has(k)) return false;
  return true;
}

function hexA(h: string, a: number): string {
  const n = parseInt(h.slice(1), 16);
  return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${a})`;
}
function cub(p0: number, p1: number, p2: number, p3: number, t: number): number {
  const u = 1 - t;
  return u * u * u * p0 + 3 * u * u * t * p1 + 3 * u * t * t * p2 + t * t * t * p3;
}

export class RiverCanvas {
  private readonly cv: HTMLCanvasElement;
  private readonly tl: HTMLCanvasElement;
  private readonly g: CanvasRenderingContext2D | null;
  private readonly tg: CanvasRenderingContext2D | null;
  private W = 0;
  private H = 0;
  private TW = 0;
  private TH = 0;
  private DPR = 1;
  private nodes = new Map<string, RNode>();
  private links = new Map<string, RLink>();
  private summary: FlowSummary | null = null;
  /** the width window in minutes (rates per minute, prevailing directions) */
  private win = 1;
  /** replay: the window and the next event of `recent` to play (in replay `recent` holds
   * every event loaded, in time order) */
  private replay: { from: number; to: number; speed: number; next: number; horizon: number } | null = null;
  private health: Record<string, { state: FlowHealthState }> = {};
  private badges: Record<string, string> = {};
  private agentStates: Record<string, AgentState> = {};
  private heads: { id: string; x: number; y: number; ev: FlowEvent }[] = [];
  private selectCb: ((e: FlowEvent) => void) | null = null;
  private nodeClickCb: ((key: string) => boolean) | null = null;
  private speed = 1;
  private paused = false;
  private follow = false;
  private run_: { id: string; set: Set<string> } | null = null;
  private hoverNode: string | null = null;
  private lockNode: string | null = null;
  private focus_: Set<string> | null = null;
  /** the nodes touched by the focused links */
  private focusNodes = new Set<string>();
  private pulses: Pulse[] = [];
  private flashes: Flash[] = [];
  private seen = new Set<string>();
  private waiting: FlowEvent[] = []; // pushed before the map arrived
  private unknown: FlowEvent[] = []; // a node the map does not have yet: retried on the next map
  private queue: Queued[] = [];
  private recent: Seen[] = [];
  private offset = 0; // server clock − local clock, ms
  private playT: number | null = null; // the replay clock, server ms
  private skip: ReplaySkip | null = null; // the last empty stretch skipped in replay
  private fit = 1; // shrinks the bands when a column would overflow
  private readonly satFont: number;
  private pillFont = PILL_FONT_PX;
  /** the «Fonti» ribbon: its height (kept out of the columns), group captions */
  private ribbon: { h: number; captions: { text: string; x: number; y: number }[] } = { h: 0, captions: [] };
  /** per connector: the river time of its last served call (the pill's glow) */
  private served = new Map<string, number>();
  private last = 0;
  private lastStats = -1e9;
  private hoverCb: ((h: HoverTarget | null) => void) | null = null;
  private launchCb: ((e: FlowEvent) => void) | null = null;
  private cometCb: ((e: FlowEvent) => void) | null = null;
  private followCb: ((e: FlowEvent | null) => void) | null = null;
  private observer: ResizeObserver | null = null;
  private readonly unlisten: (() => void)[] = [];
  private readonly maxPulses: number;
  private readonly dprMax: number;
  private readonly loop: FrameLoop | null = null;
  /** grows with every change of what the cached layers hold */
  private ver = 0;
  /** the layout needs computing (map, rates, size), or the bands still settle */
  private layoutDirty = true;
  private settling = false;
  private cols: RNode[][] = COLUMN_HEADS.map(() => []);
  private m = { left: 60, right: 60 };
  /** the cached layers: below the comets (heads, guides, bands), above them (nodes, ribbon) */
  private under: Layer | null = null;
  private over: Layer | null = null;
  /** the mini chart last drawn */
  private timelineKey = "";
  /** when the loop stopped with nothing moving (Date.now), null while it runs */
  private stillAt: number | null = null;
  /** the data last given per setter (`changed`) */
  private readonly lastData = new Map<string, string>();
  /** layer redraws and frames drawn (test and benchmark hooks) */
  layerDraws = 0;
  /** the sprites (comet and particle glows by colour; chips, halos, names by key), dropped
   * on a change of pixel density or once the fonts have loaded */
  private dots = new Map<string, Dots>();
  private readonly chips = new SpriteCache(64);
  private readonly halos = new SpriteCache(96);
  private readonly names = new SpriteCache(48);
  private dotsMade = 0;
  /** the links in drawing order, for the layout `orderVer` */
  private order: RLink[] = [];
  private orderVer = -1;
  private readonly calmQuery: MediaQueryList | null = typeof matchMedia !== "undefined" ? matchMedia("(prefers-reduced-motion: reduce)") : null;
  private readonly pt = { x: 0, y: 0 };
  private readonly snapped: [number, number] = [0, 0];
  private readonly chipWidths = new Map<string, number>();

  constructor(canvas: HTMLCanvasElement, timeline: HTMLCanvasElement, opts: RiverOptions = {}) {
    this.satFont = opts.tv ? PILL_FONT_TV_PX : PILL_FONT_PX;
    this.maxPulses = opts.tv ? MAX_PULSES_TV : MAX_PULSES;
    this.dprMax = opts.tv ? DPR_MAX_TV : DPR_MAX;
    this.cv = canvas;
    this.tl = timeline;
    this.g = canvas.getContext("2d");
    this.tg = timeline.getContext("2d");
    const resize = () => this.resize();
    if (typeof ResizeObserver !== "undefined") {
      this.observer = new ResizeObserver(resize);
      [canvas.parentElement, timeline.parentElement].forEach((el) => el && this.observer!.observe(el));
    } else {
      window.addEventListener("resize", resize);
      this.unlisten.push(() => window.removeEventListener("resize", resize));
    }
    this.listen(canvas, "mousemove", (e) => this.onMove(e as MouseEvent));
    this.listen(canvas, "mouseleave", () => {
      this.hoverNode = null;
      this.refreshFocus();
      canvas.style.cursor = "default";
      this.hoverCb?.(null);
    });
    this.listen(canvas, "click", (e) => this.clickAt((e as MouseEvent).offsetX, (e as MouseEvent).offsetY));
    // a font arriving late: names measured and drawn again with it
    const fonts = typeof document !== "undefined" ? (document as Document & { fonts?: EventTarget }).fonts : undefined;
    if (fonts?.addEventListener) this.listen(fonts, "loadingdone", () => this.fontsChanged());
    this.resize();
    const env = opts.env === undefined ? browserEnv() : opts.env;
    if (env) {
      this.loop = new FrameLoop((t) => this.step(t), { fps: opts.tv ? FPS_TV : FPS, slowFps: SLOW_FPS }, env);
      if (typeof document !== "undefined") {
        const vis = () => this.loop?.setHidden(document.visibilityState === "hidden");
        this.listen(document, "visibilitychange", vis);
        vis();
      }
      this.loop.wake();
    }
  }

  /** the frame loop's step: after a stop with nothing moving, the live clock first takes
   * the time gone by (as if it had run), then the frame */
  private step(now: number): FrameReport {
    if (this.stillAt !== null) {
      const gone = Date.now() - this.stillAt;
      this.stillAt = null;
      this.last = 0; // nothing moved meanwhile: no jump
      if (!this.replay && !this.paused && this.playT !== null) this.playT = Math.min(this.liveNow() - REPLAY_DELAY_MS, this.playT + gone * this.speed);
    }
    const r = this.drawFrame(now);
    if (r.motion === "still") this.stillAt = Date.now();
    return r;
  }

  /** the polls bring the same data again and again: true only when `v` differs from the
   * last value given for `what` */
  private changed(what: string, v: unknown): boolean {
    const s = JSON.stringify(v);
    if (this.lastData.get(what) === s) return false;
    this.lastData.set(what, s);
    return true;
  }

  /** something changed: the loop draws again */
  private wake(): void {
    this.loop?.wake();
  }

  /** new fonts: the text sprites and the layout again */
  fontsChanged(): void {
    this.chips.clear();
    this.chipWidths.clear();
    this.names.clear();
    this.bump(true);
  }

  /** sprites drawn so far (a test hook) */
  spritesMade(): number {
    return this.dotsMade + this.chips.made + this.halos.made + this.names.made;
  }

  /** what the cached layers hold changed (`layout`: the layout too) */
  private bump(layout = false): void {
    this.ver++;
    if (layout) this.layoutDirty = true;
    this.wake();
  }

  private get followRun(): { id: string; set: Set<string> } | null {
    return this.run_;
  }

  private set followRun(v: { id: string; set: Set<string> } | null) {
    if (v === this.run_) return;
    this.run_ = v;
    this.bump();
  }

  private get focus(): Set<string> | null {
    return this.focus_;
  }

  private set focus(v: Set<string> | null) {
    if (sameSet(v, this.focus_)) return;
    this.focus_ = v;
    this.focusNodes = new Set([...(v ?? [])].flatMap((k) => k.split("|")));
    this.bump();
  }

  // ------------------------------------------------------------------ public API

  setMap(m: FlowMap): void {
    const nodes = new Map<string, RNode>();
    for (const n of m.nodes) {
      const old = this.nodes.get(n.key);
      nodes.set(n.key, {
        key: n.key,
        label: n.label,
        kind: n.kind,
        column: n.column,
        hub: n.hub ?? null,
        col: kindColor(n.kind),
        x: old?.x ?? 0,
        y: old?.y ?? 0,
        h: old?.h ?? 22,
        heat: old?.heat ?? 0,
        right: [],
        left: [],
      });
    }
    // a satellite whose hub is absent from the map is an ordinary node of its column
    nodes.forEach((n) => {
      if (n.hub && !nodes.has(n.hub)) n.hub = null;
    });
    const links = new Map<string, RLink>();
    for (const [a, b] of m.links) {
      const A = nodes.get(a);
      const B = nodes.get(b);
      if (!A || !B) continue; // a link to a node the map does not have
      const key = `${a}|${b}`;
      const old = this.links.get(key);
      const spoke = (!!A.hub && A.hub === b) || (!!B.hub && B.hub === a);
      const [L, R] = spoke ? (A.hub ? [b, a] : [a, b]) : A.column <= B.column ? [a, b] : [b, a];
      links.set(key, {
        key,
        L,
        R,
        spoke,
        loop: !spoke && A.column === B.column,
        w: old?.w ?? 1.5,
        wT: old?.wT ?? 1.5,
        rate: old?.rate ?? 0,
        glow: old?.glow ?? 0,
        parts: old?.parts ?? [],
        dirF: old?.dirF ?? 0,
        dirB: old?.dirB ?? 0,
        pL: null,
        pR: null,
        _pL: null,
        _pR: null,
      });
    }
    this.nodes = nodes;
    this.links = links;
    this.pulses = this.pulses.filter((p) => links.get(p.link.key) === p.link);
    this.flashes = this.flashes.filter((f) => nodes.has(f.key));
    const fr = this.followRun;
    if (fr && !this.pulses.some((p) => p.evId === fr.id)) {
      this.followRun = null; // its comet was on a link the new map dropped
      this.followCb?.(null);
    }
    this.applySummary();
    this.bump(true);
    if (!nodes.size) return;
    const retry = [...this.waiting, ...this.unknown];
    this.waiting = [];
    this.unknown = [];
    if (retry.length) this.accept(retry, false); // still unknown now: dropped
  }

  setSummary(s: FlowSummary): void {
    this.summary = s;
    this.applySummary();
    if (this.changed("summary", s)) this.bump(true);
  }

  /** the width window of the summary in minutes (rates per minute, prevailing
   * directions): 1, 5, 15, the minutes since midnight («oggi»), or a replayed window */
  setWindow(minutes: number): void {
    const win = Math.max(1, minutes);
    this.lastStats = -1e9;
    if (win === this.win) return;
    this.win = win;
    this.applySummary();
    this.bump(true);
  }

  linkRate(key: string): number {
    return this.links.get(key)?.rate ?? 0;
  }

  /** live events; `serverNow` (the poll's server clock) sets the clock offset — events
   * from another read (Paperclip runs) come without it */
  push(events: FlowEvent[], serverNow?: string): void {
    if (this.replay) return; // the live traffic waits while a past window plays
    const server = serverNow ? Date.parse(serverNow) : NaN;
    if (Number.isFinite(server)) this.offset = server - Date.now();
    if (this.playT === null) this.playT = this.liveNow() - REPLAY_DELAY_MS;
    const fresh = events.filter((e) => !this.seen.has(e.id));
    if (fresh.length) this.wake(); // an empty poll: nothing to draw
    fresh.forEach((e) => this.seen.add(e.id));
    if (this.seen.size > 10_000) this.seen = new Set([...this.seen].slice(-5_000));
    if (!this.nodes.size) {
      this.waiting.push(...fresh);
      if (this.waiting.length > WAITING_MAX) this.waiting.splice(0, this.waiting.length - WAITING_MAX);
      return;
    }
    this.accept(fresh);
  }

  setPaused(b: boolean): void {
    this.paused = b;
    this.wake();
  }

  setSpeed(x: 0.5 | 1 | 2): void {
    this.speed = x;
    this.wake();
  }

  // ---- replay

  /** play [from, to] (server ms) instead of the live traffic: everything live is dropped,
   * the clock stands at `from` (paused or not, as set) */
  startReplay(from: number, to: number): void {
    this.clearTraffic();
    this.replay = { from, to, speed: this.replay?.speed ?? 1, next: 0, horizon: from };
    this.recent = [];
    this.playT = from;
    this.skip = null;
    this.wake();
  }

  /** a loaded page (or several): merged once each by id, in time order */
  addReplay(events: FlowEvent[]): void {
    const r = this.replay;
    if (!r) return;
    const fresh: Seen[] = [];
    for (const ev of events) {
      if (this.seen.has(ev.id)) continue;
      const t = Date.parse(ev.ts);
      if (!Number.isFinite(t)) continue;
      this.seen.add(ev.id);
      fresh.push({ t, ev });
    }
    if (!fresh.length) return;
    fresh.sort((a, b) => a.t - b.t);
    // the pages come in time order: a linear merge keeps a long window cheap
    const old = this.recent;
    const merged: Seen[] = new Array(old.length + fresh.length);
    let i = 0;
    let j = 0;
    let k = 0;
    while (i < old.length && j < fresh.length) merged[k++] = old[i].t <= fresh[j].t ? old[i++] : fresh[j++];
    while (i < old.length) merged[k++] = old[i++];
    while (j < fresh.length) merged[k++] = fresh[j++];
    this.recent = merged;
    r.next = this.upper(this.playT ?? r.from);
    this.lastStats = -1e9;
    this.wake();
  }

  /** how far the pages loaded so far reach (the window's end once all are read): the
   * clock waits there, so a page still to come is never skipped */
  setReplayHorizon(t: number): void {
    if (this.replay) this.replay.horizon = Math.min(this.replay.to, t);
    this.wake();
  }

  setReplaySpeed(x: number): void {
    if (this.replay) this.replay.speed = x;
    this.wake();
  }

  /** jump to `t` in the window: what lies before is history, no comet */
  seek(t: number): void {
    const r = this.replay;
    if (!r) return;
    this.playT = Math.max(r.from, Math.min(r.to, t));
    this.skip = null;
    this.pulses = [];
    this.flashes = [];
    this.followRun = null;
    r.next = this.upper(this.playT);
    this.lastStats = -1e9;
    this.wake();
  }

  /** back to the live traffic (the next push restarts the live clock) */
  stopReplay(): void {
    if (!this.replay) return;
    this.replay = null;
    this.clearTraffic();
    this.recent = [];
    this.playT = null;
    this.wake();
  }

  /** the time shown in replay (server ms), null live */
  replayClock(): number | null {
    return this.replay ? this.playT : null;
  }

  /** the last empty stretch the replay skipped (real times; `seq` grows with each), null
   * when none since the window started or the last jump by hand */
  lastSkip(): ReplaySkip | null {
    return this.replay ? this.skip : null;
  }

  replayEnded(): boolean {
    return !!this.replay && this.playT !== null && this.playT >= this.replay.to;
  }

  replayCount(): number {
    return this.replay ? this.recent.length : 0;
  }

  // ---- v2 decorations and clicks

  setHealth(h: Record<string, { state: FlowHealthState; reason?: string }>): void {
    this.health = h;
    if (this.changed("health", h)) this.bump();
  }

  /** which agents work, sleep or are paused («agent:<id>» → state); unknown: unchanged look */
  setAgentStates(states: Record<string, AgentState>): void {
    this.agentStates = states;
    if (this.changed("agents", states)) this.bump();
  }

  /** a short text under a node (the agents' spend) */
  setBadges(b: Record<string, string>): void {
    this.badges = b;
    if (this.changed("badges", b)) this.bump();
  }

  /** a comet clicked: its event */
  onSelect(cb: (e: FlowEvent) => void): void {
    this.selectCb = cb;
  }

  /** a node clicked: true when the page takes it (a lens), else it locks the focus */
  onNodeClick(cb: (key: string) => boolean): void {
    this.nodeClickCb = cb;
  }

  /** the comets' heads drawn in the last frame */
  cometHeads(): { id: string; x: number; y: number }[] {
    return this.heads.map(({ id, x, y }) => ({ id, x, y }));
  }

  nodePosition(key: string): { x: number; y: number } | null {
    const n = this.nodes.get(key);
    return n ? { x: n.x, y: n.y } : null;
  }

  clickAt(x: number, y: number): void {
    let best: (typeof this.heads)[number] | null = null;
    let bd = COMET_HIT;
    for (const h of this.heads) {
      const d = Math.hypot(h.x - x, h.y - y);
      if (d < bd) {
        bd = d;
        best = h;
      }
    }
    if (best) {
      this.selectCb?.(best.ev);
      return;
    }
    const h = this.hitTest(x, y);
    if (h.node && this.nodeClickCb?.(h.node)) return;
    this.lockNode = h.node && h.node !== this.lockNode ? h.node : null;
    this.refreshFocus();
    this.wake();
  }

  setFollow(b: boolean): void {
    this.follow = b;
    this.wake();
    if (!b && this.followRun) {
      this.followRun = null;
      this.followCb?.(null);
    }
  }

  onHover(cb: (h: HoverTarget | null) => void): void {
    this.hoverCb = cb;
  }

  /** an event starts its comet (or, too old for one, joins the history) */
  onLaunch(cb: (e: FlowEvent) => void): void {
    this.launchCb = cb;
  }

  /** an event starts its comet (never for history only): the TV's flow ticks */
  onComet(cb: ((e: FlowEvent) => void) | null): void {
    this.cometCb = cb;
  }

  /** «segui un ordine»: the order being followed, null when it has arrived */
  onFollow(cb: (e: FlowEvent | null) => void): void {
    this.followCb = cb;
  }

  /** the prevailing direction of a link in the window, [from, to], null with no traffic */
  linkDirection(key: string): [string, string] | null {
    const l = this.links.get(key);
    if (!l || l.dirF + l.dirB === 0) return null;
    return l.dirF >= l.dirB ? [l.L, l.R] : [l.R, l.L];
  }

  nodeKeys(): string[] {
    return [...this.nodes.keys()];
  }

  linkKeys(): string[] {
    return [...this.links.keys()];
  }

  /** events waiting for their replay time */
  scheduledCount(): number {
    return this.queue.length;
  }

  waitingCount(): number {
    return this.waiting.length;
  }

  pulseCount(): number {
    return this.pulses.length;
  }

  /** the events each comet carries (more than one: merged) */
  pulseLoads(): number[] {
    return this.pulses.map((p) => p.n);
  }

  /** the frame loop: frames drawn, running (test and benchmark hooks) */
  loopFrames(): number {
    return this.loop?.frames ?? 0;
  }

  loopRunning(): boolean {
    return !!this.loop?.isRunning();
  }

  /** events kept for the timeline, the directions and the focus (last 15 minutes) */
  historySize(): number {
    return this.recent.length;
  }

  particleCount(key: string): number {
    return this.links.get(key)?.parts.length ?? 0;
  }

  /** how far the replay clock is behind the live (server) clock, ms */
  replayLagMs(): number {
    return this.playT === null ? 0 : this.liveNow() - this.playT;
  }

  destroy(): void {
    this.loop?.destroy();
    this.observer?.disconnect();
    this.unlisten.forEach((f) => f());
    this.hoverCb = this.launchCb = this.followCb = this.cometCb = null;
    this.selectCb = null;
    this.nodeClickCb = null;
  }

  // ------------------------------------------------------------------ events

  private listen(el: EventTarget, type: string, f: (e: Event) => void): void {
    el.addEventListener(type, f);
    this.unlisten.push(() => el.removeEventListener(type, f));
  }

  private clearTraffic(): void {
    this.queue = [];
    this.served = new Map();
    this.pulses = [];
    this.flashes = [];
    this.heads = [];
    this.seen = new Set();
    this.waiting = [];
    this.unknown = [];
    if (this.followRun) {
      this.followRun = null;
      this.followCb?.(null);
    }
    this.lastStats = -1e9;
  }

  /** the first index of `recent` later than t (binary search) */
  private upper(t: number): number {
    let lo = 0;
    let hi = this.recent.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (this.recent[mid].t <= t) lo = mid + 1;
      else hi = mid;
    }
    return lo;
  }

  private liveNow(): number {
    return Date.now() + this.offset;
  }

  /** the link a hop a → b travels, and whether it goes forward on it */
  private hopLink(a: string, b: string): { link: RLink; fwd: boolean } | null {
    const link = this.links.get(`${a}|${b}`) ?? this.links.get(`${b}|${a}`);
    return link ? { link, fwd: link.L === a } : null;
  }

  private valid(e: FlowEvent): boolean {
    if (!e.path.length || !e.path.every((k) => this.nodes.has(k))) return false;
    for (let i = 0; i < e.path.length - 1; i++) if (!this.hopLink(e.path[i], e.path[i + 1])) return false;
    return true;
  }

  /** new events: a comet each when due, history only when too old or while paused; an
   * event with a node the map does not have is shown at once and, if `keepUnknown`,
   * retried on the next map */
  private accept(events: FlowEvent[], keepUnknown = true): void {
    const play = this.playT ?? this.liveNow() - REPLAY_DELAY_MS;
    const dated = events.filter((e) => Number.isFinite(Date.parse(e.ts)));
    const ok = dated.filter((e) => this.valid(e)).sort((a, b) => Date.parse(a.ts) - Date.parse(b.ts));
    if (keepUnknown) {
      const bad = dated.filter((e) => !this.valid(e));
      bad.forEach((e) => this.launchCb?.(e)); // the diary shows it meanwhile
      this.unknown.push(...bad);
      if (this.unknown.length > WAITING_MAX) this.unknown.splice(0, this.unknown.length - WAITING_MAX);
    }
    const late = ok.filter((e) => {
      const t = Date.parse(e.ts);
      return t < play && t >= play - LATE_MS;
    });
    let li = 0;
    for (const ev of ok) {
      const t = Date.parse(ev.ts);
      this.recent.push({ t, ev });
      if (this.paused) this.launchCb?.(ev); // paused: diary and timeline only
      else if (t >= play) this.queue.push({ at: t, ev });
      else if (t >= play - LATE_MS) this.queue.push({ at: play + (li++ / Math.max(1, late.length)) * SPREAD_MS, ev });
      else this.launchCb?.(ev); // history: in the diary and the timeline, no comet
    }
    this.queue.sort((a, b) => a.at - b.at);
    if (this.queue.length > QUEUE_MAX) {
      this.queue.splice(0, this.queue.length - QUEUE_MAX).forEach((q) => this.launchCb?.(q.ev));
    }
    this.recent.sort((a, b) => a.t - b.t);
    this.lastStats = -1e9;
  }

  private run(ev: FlowEvent): void {
    this.launchCb?.(ev);
    this.cometCb?.(ev);
    if (this.nodes.get(ev.who)?.hub) this.served.set(ev.who, Date.parse(ev.ts)); // its pill glows
    if (this.follow && !this.followRun && isOrderEvent(ev)) {
      this.followRun = { id: ev.id, set: new Set(ev.path) };
      this.followCb?.(ev);
    }
    const followed = this.followRun?.id === ev.id;
    const path = ev.path;
    let i = 0;
    const hop = () => {
      if (i >= path.length - 1) {
        if (this.followRun?.id === ev.id) {
          this.followRun = null;
          this.followCb?.(null);
        }
        return;
      }
      const a = path[i];
      const b = path[i + 1];
      const h = this.hopLink(a, b);
      const A = this.nodes.get(a);
      if (!h || !A) {
        i++;
        hop();
        return;
      }
      const bad = ev.outcome === "error" && i === path.length - 2;
      const col = bad ? ERROR_COLOR : A.col;
      const link = h.link;
      const first = i === 0;
      const next = () => {
        // the events of a merged comet arrive together: one ring
        if (!this.flashes.some((f) => f.t === 0 && f.key === b && f.col === col && f.bad === bad)) this.flashes.push({ key: b, col, t: 0, bad });
        const B = this.nodes.get(b);
        if (B) B.heat = 1;
        link.glow = 1;
        i++;
        hop();
      };
      // leaving with a young comet on the same link, way and colour: ride with it
      const mate = followed ? undefined : this.pulses.find((p) => p.link === link && p.fwd === h.fwd && p.col === col && p.t < MERGE_T && p.evId !== this.followRun?.id);
      if (mate) {
        mate.n++;
        mate.more.push(next);
        return;
      }
      if (first && !followed && this.pulses.length >= this.maxPulses) return; // too busy to draw one more
      this.pulses.push({
        n: 1,
        more: [],
        evId: ev.id,
        ev,
        link,
        fwd: h.fwd,
        t: 0,
        col,
        label: ev.hops[i] ?? "",
        done: next,
      });
    };
    hop();
  }

  // ------------------------------------------------------------------ layout

  private resize(): void {
    this.DPR = Math.min(this.dprMax, (typeof devicePixelRatio === "number" && devicePixelRatio) || 1);
    const size = (c: HTMLCanvasElement, ctx: CanvasRenderingContext2D | null) => {
      const host = c.parentElement;
      const w = host?.clientWidth ?? 0;
      const h = host?.clientHeight ?? 0;
      c.width = Math.max(1, Math.round(w * this.DPR));
      c.height = Math.max(1, Math.round(h * this.DPR));
      c.style.width = `${w}px`;
      c.style.height = `${h}px`;
      ctx?.setTransform(this.DPR, 0, 0, this.DPR, 0, 0);
      return [w, h];
    };
    [this.W, this.H] = size(this.cv, this.g);
    [this.TW, this.TH] = size(this.tl, this.tg);
    this.under = this.makeLayer(this.under);
    this.over = this.makeLayer(this.over);
    this.timelineKey = "";
    this.dots.clear();
    this.chips.clear();
    this.halos.clear();
    this.names.clear();
    this.bump(true);
  }

  /** an offscreen canvas the river's size (null without a document or a 2D context: the
   * river is then drawn straight on its canvas) */
  private makeLayer(old: Layer | null): Layer | null {
    if (typeof document === "undefined" || !this.g) return null;
    const cv = old?.cv ?? document.createElement("canvas");
    const g = old?.g ?? cv.getContext("2d");
    if (!g) return null;
    cv.width = this.cv.width;
    cv.height = this.cv.height;
    g.setTransform(this.DPR, 0, 0, this.DPR, 0, 0);
    return { cv, g, key: "" };
  }

  private applySummary(): void {
    const s = this.summary;
    this.links.forEach((l) => {
      const calls = s?.links[l.key]?.calls ?? 0;
      l.rate = calls / this.win;
    });
  }

  private labelWidth(n: RNode): number {
    if (!this.g) return n.label.length * 7.8;
    this.g.font = `600 13.5px ${FONT}`;
    return this.g.measureText(n.label).width;
  }

  /** the column nodes (the satellites stand beside their hubs, outside the columns) */
  private columns(): RNode[][] {
    const cols: RNode[][] = COLUMN_HEADS.map(() => []);
    this.nodes.forEach((n) => {
      if (!n.hub) cols[Math.max(0, Math.min(cols.length - 1, n.column))].push(n);
    });
    return cols;
  }

  private textWidth(text: string, px: number, weight = 500): number {
    if (!this.g) return text.length * px * 0.58;
    this.g.font = `${weight} ${px}px ${FONT}`;
    return this.g.measureText(text).width;
  }

  /** the «Fonti» ribbon: the pills of each group in a block of its own, the blocks side by
   * side, one row when everything fits, else two (blocks sized to their content), the type
   * a little smaller if needed, names cut last and never below PILL_MIN_CHARS */
  private sizeRibbon(): void {
    const groups = RIBBON_GROUPS.map((g) => ({ ...g, nodes: [...this.nodes.values()].filter((n) => n.hub === g.hub) })).filter((g) => g.nodes.length);
    this.ribbon = { h: 0, captions: [] };
    this.nodes.forEach((n) => {
      if (n.hub && !groups.some((g) => g.hub === n.hub)) n.pill = undefined;
    });
    if (!groups.length) return;
    const avail = Math.max(200, this.W - 24);
    const GAP = 6;
    const GROUP_GAP = 28;
    const tryLayout = (px: number, cut: number | null) => {
      const ph = px + 10;
      const text = (n: RNode) => (cut !== null && n.label.length > cut ? `${n.label.slice(0, cut - 1)}…` : n.label);
      const pw = (n: RNode) => this.textWidth(text(n), px) + px + 20; // dot, padding
      const capW = (g: { label: string }) => this.textWidth(g.label, Math.max(9, px - 2), 700) + 10;
      const content = groups.map((g) => capW(g) + g.nodes.reduce((a, n) => a + pw(n) + GAP, 0));
      const total = content.reduce((a, c) => a + c, 0) + GROUP_GAP * (groups.length - 1);
      const rows = total <= avail ? 1 : RIBBON_ROWS;
      const share = avail - GROUP_GAP * (groups.length - 1);
      const blocks = rows === 1 ? content : content.map((c) => (share * c) / content.reduce((a, b) => a + b, 0));
      // flow each group in its block
      const placed: { n: RNode; row: number; x: number; w: number }[] = [];
      const caps: { text: string; x: number; row: number }[] = [];
      let x0 = 0;
      let ok = true;
      groups.forEach((g, gi) => {
        caps.push({ text: g.label, x: x0, row: 0 });
        let x = x0 + capW(g);
        let row = 0;
        g.nodes.forEach((n) => {
          const w = pw(n);
          if (x + w > x0 + blocks[gi] + 0.5 && x > x0 + capW(g)) {
            row++;
            x = x0 + capW(g);
          }
          if (row >= rows) ok = false;
          placed.push({ n, row, x, w });
          x += w + GAP;
        });
        x0 += blocks[gi] + GROUP_GAP;
      });
      const width = rows === 1 ? total : avail;
      return { ok, rows, ph, placed, caps, width, text };
    };
    const base = this.satFont;
    let lay = null as ReturnType<typeof tryLayout> | null;
    for (const px of [base, base - 1, base - 2]) {
      lay = tryLayout(px, null);
      if (lay.ok) break;
    }
    for (let cut = 18; !lay!.ok && cut >= PILL_MIN_CHARS; cut--) lay = tryLayout(base - 2, cut);
    const L = lay!;
    const fontPx = L.ph - 10;
    this.pillFont = fontPx;
    const rowGap = 6;
    const h = L.rows * L.ph + (L.rows - 1) * rowGap + 14;
    const top = this.H - BOTTOM_PAD - h + 8;
    // centred under the columns of the hubs, inside the canvas
    const m = this.margins(this.columns());
    const centre = (this.colX(3, m) + this.colX(4, m)) / 2;
    const left = Math.max(12, Math.min(this.W - 12 - L.width, centre - L.width / 2));
    this.ribbon = { h, captions: L.caps.map((c) => ({ text: c.text, x: left + c.x, y: top + c.row * (L.ph + rowGap) + L.ph / 2 })) };
    L.placed.forEach(({ n, row, x, w }) => {
      const y = top + row * (L.ph + rowGap) + L.ph / 2;
      n.pill = { key: n.key, text: L.text(n), x: left + x, y: y - L.ph / 2, w, h: L.ph };
      n.x = left + x + w / 2;
      n.y = y;
      n.h = L.ph;
    });
  }

  /** test hooks: the boxes of the column nodes' names and of the connectors' pills */
  labelBoxes(): Box[] {
    const out: Box[] = [];
    this.nodes.forEach((n) => {
      if (n.hub) return;
      const w = this.labelWidth(n);
      const x = n.column === 0 ? n.x - 16 - w : n.x + 16;
      out.push({ key: n.key, x0: x, y0: n.y - 8, x1: x + w, y1: n.y + 8 });
    });
    return out;
  }

  pillBoxes(): (Box & { text: string })[] {
    const out: (Box & { text: string })[] = [];
    this.nodes.forEach((n) => {
      const p = n.pill;
      if (p) out.push({ key: n.key, text: p.text, x0: p.x, y0: p.y, x1: p.x + p.w, y1: p.y + p.h });
    });
    return out;
  }

  /** test hooks: the ribbon's height and a connector's glow (0..1) */
  ribbonHeight(): number {
    return this.ribbon.h;
  }

  glowOf(key: string): number {
    const t = this.served.get(key);
    const play = this.playT ?? this.liveNow();
    return t === undefined ? 0 : Math.max(0, Math.min(1, 1 - (play - t) / PILL_GLOW_MS));
  }

  private margins(cols: RNode[][]): { left: number; right: number } {
    const widest = (list: RNode[]) => list.reduce((m, n) => Math.max(m, this.labelWidth(n)), 0);
    const lastCol = cols.reduce((m, c, i) => (c.length ? i : m), 0);
    return {
      left: Math.max(60, widest(cols[0]) + 34),
      right: Math.max(60, widest(cols[lastCol]) + 34),
    };
  }

  private colX(i: number, m: { left: number; right: number }): number {
    return m.left + (i * Math.max(0, this.W - m.left - m.right)) / (COLUMN_HEADS.length - 1);
  }

  private bottom(): number {
    return Math.max(TOP + 120, this.H - BOTTOM_PAD - (this.ribbon.h ? this.ribbon.h + 10 : 0));
  }

  /** `steps`: the frame's length in 60 Hz frames (the bands ease at the same pace at any
   * frame rate); sets `settling` while a band width or the fit still moves */
  private layout(cols: RNode[][], m: { left: number; right: number }, steps = 1): void {
    this.sizeRibbon();
    const avail = this.bottom() - TOP;
    let maxR = 0;
    this.links.forEach((l) => (maxR = Math.max(maxR, l.rate)));
    const ease = 1 - Math.pow(0.92, steps);
    let moving = false;
    this.links.forEach((l) => {
      l.wT = l.spoke ? 1 : bandWidth(l.rate, maxR, avail, this.fit);
      l.w += (l.wT - l.w) * ease;
      if (Math.abs(l.wT - l.w) < 0.01) l.w = l.wT; // settled (under a hundredth of a pixel)
      else moving = true;
    });
    this.nodes.forEach((n) => {
      n.right = [];
      n.left = [];
    });
    this.links.forEach((l) => {
      if (l.spoke) return; // a satellite's spoke: its own ends (placeSatellites)
      const L = this.nodes.get(l.L)!;
      const R = this.nodes.get(l.R)!;
      L.right.push(l);
      if (l.loop) R.right.push(l);
      else R.left.push(l);
    });
    const sum = (side: RLink[]) => side.reduce((a, l) => a + l.w, 0);
    this.nodes.forEach((n) => {
      if (!n.hub) n.h = Math.max(22, sum(n.right), sum(n.left));
    });
    const room = (n: RNode) => n.h;
    let overflow = false;
    cols.forEach((c, i) => {
      if (!c.length) return;
      const x = this.colX(i, m);
      const tot = c.reduce((a, n) => a + room(n), 0);
      if (tot + 14 * (c.length + 1) > avail) overflow = true;
      const gap = Math.max(14, (avail - tot) / (c.length + 1));
      let y = TOP + gap;
      c.forEach((n) => {
        n.x = x;
        n.y = y + n.h / 2;
        y += room(n) + gap;
      });
    });
    const fit = overflow ? Math.max(0.15, this.fit * Math.pow(0.97, steps)) : Math.min(1, this.fit * Math.pow(1.01, steps));
    if (fit !== this.fit) moving = true;
    this.fit = fit;
    this.settling = moving;

    // ports, ordered by the other node's height
    this.nodes.forEach((n) => {
      const other = (l: RLink) => this.nodes.get(l.L === n.key ? l.R : l.L)!;
      (["right", "left"] as const).forEach((side) => {
        const list = side === "right" ? n.right : n.left;
        list.sort((a, b) => other(a).y - other(b).y);
        const tot = sum(list);
        let y = n.y - tot / 2;
        list.forEach((l) => {
          const p = { y0: y, y1: y + l.w };
          y += l.w;
          if (side === "left") l.pR = p;
          else if (l.L === n.key) l.pL = p;
          else l.pR = p;
        });
      });
    });
    this.links.forEach((l) => {
      if (l.spoke) {
        // from the hub's foot to the pill's top
        const hub = this.nodes.get(l.L)!;
        const pill = this.nodes.get(l.R)!;
        l.pL = { y0: hub.y + hub.h / 2, y1: hub.y + hub.h / 2 };
        l.pR = { y0: pill.y - pill.h / 2, y1: pill.y - pill.h / 2 };
      }
      l._pL = l.pL;
      l._pR = l.pR;
      l.pL = null;
      l.pR = null;
    });
  }

  private ends(l: RLink) {
    const A = this.nodes.get(l.L)!;
    const B = this.nodes.get(l.R)!;
    if (l.spoke) return { xa: A.x, xb: B.x, a: l._pL!, b: l._pR! };
    return { xa: A.x + BW / 2, xb: l.loop ? B.x + BW / 2 : B.x - BW / 2, a: l._pL!, b: l._pR! };
  }

  private ctrl(l: RLink, xa: number, xb: number): [number, number] {
    if (l.loop) return [xa + 110, xb + 110];
    const mid = (xa + xb) / 2;
    return [mid, mid];
  }

  private pointOn(l: RLink, t: number, lat: number): [number, number] {
    const p = this.at(this.geo(l), t, lat, { x: 0, y: 0 });
    return [p.x, p.y];
  }

  /** a link's curve, taken once per layout */
  private geo(l: RLink): Geo {
    const c = l._geo;
    if (c && c.ver === this.ver) return c;
    const { xa, xb, a, b } = this.ends(l);
    const [c1, c2] = l.spoke ? [0, 0] : this.ctrl(l, xa, xb);
    return (l._geo = { ver: this.ver, spoke: l.spoke, xa, xb, c1, c2, a, b });
  }

  /** the point at `t` along a curve, `lat` across its band, written in `out` */
  private at(G: Geo, t: number, lat: number, out: { x: number; y: number }): { x: number; y: number } {
    const { xa, xb, a, b } = G;
    if (G.spoke) {
      // hub foot → pill: leaves the hub a little to its right, then down to the pill
      const ya = a.y0;
      const yb = b.y0;
      const mid = (ya + yb) / 2;
      out.x = cub(xa, xa + 40, xb, xb, t);
      out.y = cub(ya, mid, mid, yb, t);
      return out;
    }
    const ya = a.y0 + (a.y1 - a.y0) * lat;
    const yb = b.y0 + (b.y1 - b.y0) * lat;
    out.x = cub(xa, G.c1, G.c2, xb, t);
    out.y = cub(ya, ya, yb, yb, t);
    return out;
  }

  // ------------------------------------------------------------------ sprites

  private dotsOf(col: string): Dots {
    let d = this.dots.get(col);
    if (!d) this.dots.set(col, (d = { head: [], tail: [], part: [] }));
    return d;
  }

  /** a comet's glow of radius `devR` device pixels: the radial gradient of the smallest
   * tier not below it (a white-hot head, or the colour fading out), copied at its size */
  private glowSprite(col: string, head: boolean, devR: number): Sprite | null {
    let i = 0;
    while (i < GLOW_TIERS.length - 1 && GLOW_TIERS[i] < devR) i++;
    const d = this.dotsOf(col);
    const list = head ? d.head : d.tail;
    if (list[i] === undefined) {
      const T = GLOW_TIERS[i];
      const c = spriteCanvas(2 * T, 2 * T);
      this.dotsMade++;
      if (c) {
        const gr = c.g.createRadialGradient(T, T, 0, T, T, T);
        gr.addColorStop(0, head ? "rgba(255,255,255,1)" : hexA(col, 1));
        gr.addColorStop(1, hexA(col, 0));
        c.g.fillStyle = gr;
        c.g.fillRect(0, 0, 2 * T, 2 * T);
      }
      list[i] = c ? { cv: c.cv, x: 0, y: 0, w: 2 * T, h: 2 * T } : null;
    }
    return list[i];
  }

  /** a particle: a dot of the colour at the pixel density, its centre `fx`, `fy` quarter
   * pixels past the sprite's middle pixel (copied on the device grid: the same pixels) */
  private particleSprite(col: string, fx: number, fy: number): Sprite | null {
    const d = this.dotsOf(col);
    const i = fy * PHASES + fx;
    if (d.part[i] === undefined) {
      const R = PARTICLE_R * this.DPR;
      const H = Math.ceil(R) + 1;
      const c = spriteCanvas(2 * H + 2, 2 * H + 2);
      this.dotsMade++;
      if (c) {
        c.g.fillStyle = hexA(col, 1);
        c.g.beginPath();
        c.g.arc(H + fx / PHASES, H + fy / PHASES, R, 0, 6.283);
        c.g.fill();
      }
      d.part[i] = c ? { cv: c.cv, x: H, y: H, w: 0, h: 0 } : null;
    }
    return d.part[i];
  }

  /** a soft halo (the shadow alone) of a rounded box `w` × `h` (radius `r`) filled with
   * `col` at `alpha`, blur `B` device pixels; wide halos at half the density (a blur
   * that wide hides it). Placed from the box's top-left corner. */
  private haloSprite(col: string, alpha: number, w: number, h: number, r: number, B: number): Sprite | null {
    if (B <= 0) return null;
    return this.halos.get(`${col}|${alpha}|${w}|${h}|${r}|${B}`, () => {
      const q = B >= 8 ? 0.5 : 1;
      const s = this.DPR * q; // sprite pixels per river unit
      const P = Math.ceil((1.5 * B + 2) * q);
      const cw = Math.ceil(w * s) + 2 * P;
      const ch = Math.ceil(h * s) + 2 * P;
      const c = spriteCanvas(cw, ch);
      if (!c) return null;
      const off = cw + 64; // the box off the sprite, its shadow on it
      c.g.shadowColor = col;
      c.g.shadowBlur = B * q;
      c.g.shadowOffsetX = off;
      c.g.fillStyle = hexA(col, alpha);
      this.roundRect(c.g, P - off, P, w * s, h * s, r * s);
      c.g.fill();
      return { cv: c.cv, x: -P / s, y: -P / s, w: cw / s, h: ch / s };
    });
  }

  /** a tool chip (dark pill, the tool's name in the comet's colour) placed `fx`, `fy`
   * quarter pixels into its first pixel; its `w`: the chip's width */
  private chipSprite(label: string, col: string, fx: number, fy: number): Sprite | null {
    return this.chips.get(`${label}\n${col}\n${fx}${fy}`, () => {
      const w = this.chipWidth(label);
      const D = this.DPR;
      const c = spriteCanvas((w + 2) * D + 1, 20 * D + 1);
      if (!c) return null;
      const g = c.g;
      g.setTransform(D, 0, 0, D, D + fx / PHASES, 10 * D + fy / PHASES);
      this.roundRect(g, 0, -9, w, 18, 9);
      g.fillStyle = "rgba(8,10,22,.8)";
      g.fill();
      g.strokeStyle = "rgba(255,255,255,.2)";
      g.lineWidth = 1;
      g.stroke();
      g.font = `600 11px ${MONO}`;
      g.textAlign = "left";
      g.textBaseline = "middle";
      g.fillStyle = col;
      g.fillText(label, 7, 0.5);
      return { cv: c.cv, x: -1, y: -10, w, h: 20 };
    });
  }

  /** a river coordinate on the device grid: the whole pixel and the quarter past it */
  private snap(v: number): [number, number] {
    const d = v * this.DPR;
    const i = Math.floor(d);
    const f = Math.round((d - i) * PHASES);
    const out = this.snapped; // read at once by the caller: no array per call
    out[0] = f === PHASES ? i + 1 : i;
    out[1] = f === PHASES ? 0 : f;
    return out;
  }

  /** a tool chip's width (its name measured once) */
  private chipWidth(label: string): number {
    let w = this.chipWidths.get(label);
    if (w === undefined) {
      this.g!.font = `600 11px ${MONO}`;
      w = this.g!.measureText(label).width + 14;
      this.chipWidths.set(label, w);
    }
    return w;
  }

  /** copies a sprite pixel for pixel, its top-left corner at device pixel `ix`, `iy` */
  private copy(g: CanvasRenderingContext2D, cv: HTMLCanvasElement, ix: number, iy: number): void {
    const D = this.DPR;
    g.drawImage(cv, ix / D, iy / D, cv.width / D, cv.height / D);
  }

  // ------------------------------------------------------------------ hover

  private riverOf(k: string): Set<string> {
    const s = new Set<string>();
    this.links.forEach((l) => {
      if (l.L === k || l.R === k) s.add(l.key);
    });
    // live: the last 15 minutes kept; replay: the 15 minutes before the time shown
    const play = this.playT ?? this.liveNow();
    const start = this.replay ? this.upper(play - KEEP_MS) : 0;
    const end = this.replay ? this.upper(play) : this.recent.length;
    for (let j = start; j < end; j++) {
      const { ev } = this.recent[j];
      if (!ev.path.includes(k)) continue;
      for (let i = 0; i < ev.path.length - 1; i++) {
        const h = this.hopLink(ev.path[i], ev.path[i + 1]);
        if (h) s.add(h.link.key);
      }
    }
    return s;
  }

  private refreshFocus(): void {
    const k = this.lockNode ?? this.hoverNode;
    this.focus = k ? this.riverOf(k) : null;
  }

  private labelHit(n: RNode, mx: number, my: number): boolean {
    if (n.hub) {
      const p = n.pill;
      return !!p && mx >= p.x && mx <= p.x + p.w && my >= p.y && my <= p.y + p.h;
    }
    const w = this.labelWidth(n) + 10;
    const left = n.column === 0;
    return Math.abs(my - n.y) < 12 && (left ? mx < n.x && mx > n.x - 16 - w : mx > n.x && mx < n.x + 16 + w);
  }

  private hitTest(mx: number, my: number): { node?: string; link?: string } {
    for (const n of this.nodes.values()) {
      if (n.hub) {
        if (this.labelHit(n, mx, my)) return { node: n.key };
        continue;
      }
      if ((Math.abs(mx - n.x) < BW / 2 + 6 && Math.abs(my - n.y) < n.h / 2 + 6) || this.labelHit(n, mx, my)) return { node: n.key };
    }
    let best: RLink | null = null;
    let bd = 1e9;
    this.links.forEach((l) => {
      if (!l._pL || !l._pR || l.spoke) return;
      for (let s = 0; s <= 24; s++) {
        const [x, y] = this.pointOn(l, s / 24, 0.5);
        const d = Math.hypot(x - mx, y - my);
        if (d < Math.max(6, l.w / 2 + 3) && d < bd) {
          bd = d;
          best = l;
        }
      }
    });
    return best ? { link: (best as RLink).key } : {};
  }

  private onMove(e: MouseEvent): void {
    const h = this.hitTest(e.offsetX, e.offsetY);
    const node = h.node ?? null;
    if (node !== this.hoverNode) {
      this.hoverNode = node;
      this.refreshFocus();
    }
    this.cv.style.cursor = h.node || h.link ? "pointer" : "default";
    this.hoverCb?.(h.node || h.link ? { ...h, x: e.offsetX, y: e.offsetY } : null);
  }

  // ------------------------------------------------------------------ frame

  /** one animation frame at time `now` (ms, performance clock); says how much still moves
   * (the frame loop's pace) */
  drawFrame(now: number): FrameReport {
    const raw = this.last ? Math.min(MAX_STEP_S, Math.max(0, (now - this.last) / 1000)) : 0;
    this.last = now;
    const dt = this.paused ? 0 : raw * (this.replay ? 1 : this.speed);
    this.advanceClock(raw);
    if (now - this.lastStats > 1000) this.stats(now);
    const g = this.g;
    if (!g || this.W <= 0 || this.H <= 0) {
      this.drawTimeline();
      return this.report(false, false);
    }
    if (this.layoutDirty || this.settling) {
      this.cols = this.columns();
      this.m = this.margins(this.cols);
      if (this.nodes.size) this.layout(this.cols, this.m, raw > 0 ? raw * 60 : 1);
      else this.settling = false;
      this.layoutDirty = false;
      this.ver++;
    }
    // glows and heats fade (what is left invisible is over)
    let glowing = false;
    this.links.forEach((l) => {
      l.glow *= Math.pow(0.15, dt);
      if (l.glow < FADED) l.glow = 0;
      else if (!l.spoke) glowing = true;
    });
    const calm = !!this.calmQuery?.matches;
    let hot = false;
    let breathing = false;
    const liveNodes: RNode[] = [];
    this.nodes.forEach((n) => {
      n.heat *= Math.pow(0.1, dt);
      if (n.heat < FADED) n.heat = 0;
      else hot = true;
      if (n.hub) return;
      const working = this.agentStates[n.key] === "lavora" && !calm;
      if (working) breathing = true;
      if (n.heat > 0 || working) liveNodes.push(n);
    });
    const livePills = [...this.nodes.values()].filter((n) => n.pill && this.glowOf(n.key) > 0);
    // below the comets: the cached heads, guides and still bands, then the glowing bands
    if (this.orderVer !== this.ver) {
      this.orderVer = this.ver;
      this.order = [...this.links.values()].filter((l) => l._pL && l._pR).sort((a, b) => a.w - b.w);
    }
    const order = this.order;
    const under = this.under;
    if (under) {
      const key = `${this.ver}|${order.filter((l) => l.glow > 0).map((l) => l.key)}`;
      if (under.key !== key) {
        under.key = key;
        this.layerDraws++;
        under.g.clearRect(0, 0, this.W, this.H);
        this.drawUnder(under.g, order.filter((l) => l.glow === 0));
      }
    }
    if (under) {
      // the still river replaces the last frame in one pass (no clearing first)
      g.globalCompositeOperation = "copy";
      g.drawImage(under.cv, 0, 0, this.W, this.H);
      g.globalCompositeOperation = "source-over";
      for (const l of order) if (l.glow > 0) this.drawBand(g, l, true);
    } else {
      g.clearRect(0, 0, this.W, this.H);
      this.drawUnder(g, order);
    }
    // ambient particles: count from the rate, direction from the share of real hops
    let flowing = false;
    g.globalCompositeOperation = "lighter";
    for (const l of order) if (!l.spoke && this.drawParticles(g, l, dt)) flowing = true;
    g.globalCompositeOperation = "source-over";
    // comets
    g.globalCompositeOperation = "lighter";
    const chips: [number, number, Pulse][] = [];
    const heads: typeof this.heads = [];
    for (let i = this.pulses.length - 1; i >= 0; i--) {
      const p = this.pulses[i];
      if (!p.link._pL || !p.link._pR) {
        this.pulses.splice(i, 1);
        continue;
      }
      p.t += dt * (p.link.loop ? 1.1 : 0.95);
      const u = Math.min(1, p.t);
      // merged: thicker and brighter with the events it carries
      const thick = Math.min(2, 1 + 0.25 * (p.n - 1));
      const bright = Math.min(1 / 0.9, 1 + 0.1 * (p.n - 1));
      const G = this.geo(p.link);
      const pt = this.pt;
      for (let k = 14; k >= 0; k--) {
        const s = Math.max(0, u - k * 0.022);
        const { x, y } = this.at(G, p.fwd ? s : 1 - s, 0.5, pt);
        const R = (k === 0 ? 5 : 4.2 * (1 - k / 16)) * thick * 3;
        const a = k === 0 ? 1 : 0.9 * bright * (1 - k / 15);
        // the glow's gradient drawn once per colour and size, copied with the alpha
        const sp = this.glowSprite(p.col, k === 0, R * this.DPR);
        if (sp) {
          g.globalAlpha = Math.min(1, a);
          g.drawImage(sp.cv, x - R, y - R, 2 * R, 2 * R);
          continue;
        }
        const gr = g.createRadialGradient(x, y, 0, x, y, R);
        gr.addColorStop(0, k === 0 ? "rgba(255,255,255,1)" : hexA(p.col, a));
        gr.addColorStop(1, hexA(p.col, 0));
        g.fillStyle = gr;
        g.beginPath();
        g.arc(x, y, R, 0, 6.283);
        g.fill();
      }
      g.globalAlpha = 1;
      const { x: hx, y: hy } = this.at(G, p.fwd ? u : 1 - u, 0.5, pt);
      chips.push([hx, hy, p]);
      heads.push({ id: p.evId, x: hx, y: hy, ev: p.ev });
      if (p.t >= 1) {
        this.pulses.splice(i, 1);
        p.done();
        p.more.forEach((d) => d());
      }
    }
    g.globalCompositeOperation = "source-over";
    this.heads = heads;
    // above the comets: the cached still nodes and pills, then the moving ones
    const over = this.over;
    if (over) {
      const key = `${this.ver}|${liveNodes.map((n) => n.key)}|${livePills.map((n) => n.key)}`;
      if (over.key !== key) {
        over.key = key;
        this.layerDraws++;
        over.g.clearRect(0, 0, this.W, this.H);
        const still = (n: RNode) => !liveNodes.includes(n) && !livePills.includes(n);
        this.nodes.forEach((n) => {
          if (!n.hub && still(n)) this.drawNode(over.g, n, calm);
        });
        this.drawRibbon(over.g, still);
      }
      g.drawImage(over.cv, 0, 0, this.W, this.H);
      liveNodes.forEach((n) => this.drawNode(g, n, calm, true));
      if (livePills.length) this.drawRibbon(g, (n) => livePills.includes(n), false, true);
    } else {
      this.nodes.forEach((n) => {
        if (!n.hub) this.drawNode(g, n, calm);
      });
      this.drawRibbon(g, () => true);
    }
    // flash rings
    for (let i = this.flashes.length - 1; i >= 0; i--) {
      const f = this.flashes[i];
      f.t += dt * 1.6;
      const n = this.nodes.get(f.key);
      if (n) {
        const r = 10 + f.t * 40;
        g.strokeStyle = hexA(f.bad ? ERROR_COLOR : f.col, Math.max(0, 0.8 * (1 - f.t)));
        g.lineWidth = f.bad ? 3 : 2;
        g.beginPath();
        g.ellipse(n.x, n.y, r * 0.7, Math.max(r, n.h / 2 + r * 0.5), 0, 0, 6.283);
        g.stroke();
      }
      if (f.t >= 1 || !n) this.flashes.splice(i, 1);
    }
    // tool chips over the comets
    for (const [hx, hy, p] of chips) {
      if (!p.label || p.link.spoke) continue; // a connector's call: the dot lights up, no chip
      const w0 = this.chipWidth(p.label);
      const [ix, fx] = this.snap(Math.min(hx + 10, this.W - w0 - 2) - 1);
      const [iy, fy] = this.snap(hy - 24 - 10);
      const sp = this.chipSprite(p.label, p.col, fx, fy);
      if (sp) {
        this.copy(g, sp.cv, ix, iy);
        continue;
      }
      g.font = `600 11px ${MONO}`;
      g.textAlign = "left";
      g.textBaseline = "middle";
      const w = g.measureText(p.label).width + 14;
      const x = Math.min(hx + 10, this.W - w - 2);
      const y = hy - 24;
      this.roundRect(g, x, y - 9, w, 18, 9);
      g.fillStyle = "rgba(8,10,22,.8)";
      g.fill();
      g.strokeStyle = "rgba(255,255,255,.2)";
      g.lineWidth = 1;
      g.stroke();
      g.fillStyle = p.col;
      g.fillText(p.label, x + 7, y + 0.5);
    }
    const scrolling = this.drawTimeline();
    const moving = this.pulses.length > 0 || this.flashes.length > 0 || flowing || glowing || hot;
    // paused: the river's clock stands (comets, glows, chart), a working agent still breathes
    return this.report(!this.paused && moving, breathing || (!this.paused && (livePills.length > 0 || scrolling)));
  }

  /** how much still moves after this frame (`fast`: comets, particles, glows; `slow`: a
   * breathing agent, a fading pill, the mini chart) and, when nothing does, in how many
   * ms the next queued event is due */
  private report(fast: boolean, slow: boolean): FrameReport {
    const r = this.replay;
    const replaying = !!r && !this.paused && this.playT !== null && this.playT < Math.min(r.to, r.horizon);
    const motion: Motion = fast || replaying || this.settling ? "active" : slow ? "slow" : "still";
    let dueInMs: number | null = null;
    if (motion === "still" && !r && !this.paused && this.queue.length && this.playT !== null) dueInMs = Math.max(0, (this.queue[0].at - this.playT) / this.speed);
    return { motion, dueInMs };
  }

  /** the still part below the comets: column heads, guides, `bands` in their order */
  private drawUnder(g: CanvasRenderingContext2D, bands: RLink[]): void {
    const cols = this.cols;
    const m = this.m;
    this.drawHeads(g, cols, m);
    const bot = this.bottom();
    // column guides
    cols.forEach((c, i) => {
      if (!c.length) return;
      const x = this.colX(i, m);
      const gr = g.createLinearGradient(0, TOP - 20, 0, bot);
      gr.addColorStop(0, "rgba(120,140,220,0)");
      gr.addColorStop(0.5, "rgba(120,140,220,.07)");
      gr.addColorStop(1, "rgba(120,140,220,0)");
      g.strokeStyle = gr;
      g.lineWidth = 1;
      g.beginPath();
      g.moveTo(x, TOP - 20);
      g.lineTo(x, bot + 10);
      g.stroke();
    });
    for (const l of bands) this.drawBand(g, l);
  }

  private linkInFocus(l: RLink): boolean {
    const fr = this.followRun;
    const focus = fr ? null : this.focus;
    return fr ? fr.set.has(l.L) && fr.set.has(l.R) : focus ? focus.has(l.key) : true;
  }

  private nodeInFocus(n: RNode): boolean {
    const fr = this.followRun;
    return fr ? fr.set.has(n.key) : this.focus ? this.focusNodes.has(n.key) : true;
  }

  /** a band (a connector's link: none, only its comets show); `live` (a glowing band,
   * every frame): its gradient and outline taken once per layout, the glow as an alpha */
  private drawBand(g: CanvasRenderingContext2D, l: RLink, live = false): void {
    if (l.spoke) return;
    const L = this.nodes.get(l.L)!;
    const inFocus = this.linkInFocus(l);
    // softer than before (Matteo 10/12: «un po' meno evidenti le connessioni», then «ancora
    // leggermente meno, poco poco»)
    // at rest the bands stay soft; what passes glows clearly, and the links of a node under
    // the pointer (or of a followed run) stand out (Matteo 10/12)
    const picked = inFocus && (this.focus != null || this.followRun != null);
    const alpha = (picked ? 0.42 : inFocus ? 0.19 : 0.035) + l.glow * 0.4 * (inFocus ? 1 : 0.3);
    const edge = hexA(L.col, picked ? 0.45 + l.glow * 0.4 : inFocus ? 0.14 + l.glow * 0.4 : 0.025);
    const c = live ? this.bandShape(g, l) : null;
    if (c) {
      // one alpha on both stops: the gradient at full alpha, faded as a whole (the same)
      g.globalAlpha = alpha;
      g.fillStyle = c.grad;
      g.fill(c.fill);
      g.globalAlpha = 1;
      g.strokeStyle = edge;
      g.lineWidth = 1;
      g.stroke(c.edge);
      return;
    }
    const R = this.nodes.get(l.R)!;
    const { xa, xb, a, b } = this.ends(l);
    const [c1, c2] = this.ctrl(l, xa, xb);
    const gr = g.createLinearGradient(xa, 0, xb + (l.loop ? 110 : 0), 0);
    gr.addColorStop(0, hexA(L.col, alpha));
    gr.addColorStop(1, hexA(R.col, alpha));
    g.beginPath();
    g.moveTo(xa, a.y0);
    g.bezierCurveTo(c1, a.y0, c2, b.y0, xb, b.y0);
    g.lineTo(xb, b.y1);
    g.bezierCurveTo(c2, b.y1, c1, a.y1, xa, a.y1);
    g.closePath();
    g.fillStyle = gr;
    g.fill();
    g.strokeStyle = edge;
    g.lineWidth = 1;
    g.beginPath();
    g.moveTo(xa, a.y0);
    g.bezierCurveTo(c1, a.y0, c2, b.y0, xb, b.y0);
    g.stroke();
  }

  /** a band's shape and full-alpha gradient for the current layout (null without Path2D) */
  private bandShape(g: CanvasRenderingContext2D, l: RLink): Band | null {
    if (typeof Path2D === "undefined") return null;
    const c = l._band;
    if (c && c.ver === this.ver && c.g === g) return c;
    const L = this.nodes.get(l.L)!;
    const R = this.nodes.get(l.R)!;
    const { xa, xb, a, b } = this.ends(l);
    const [c1, c2] = this.ctrl(l, xa, xb);
    const grad = g.createLinearGradient(xa, 0, xb + (l.loop ? 110 : 0), 0);
    grad.addColorStop(0, hexA(L.col, 1));
    grad.addColorStop(1, hexA(R.col, 1));
    const fill = new Path2D();
    fill.moveTo(xa, a.y0);
    fill.bezierCurveTo(c1, a.y0, c2, b.y0, xb, b.y0);
    fill.lineTo(xb, b.y1);
    fill.bezierCurveTo(c2, b.y1, c1, a.y1, xa, a.y1);
    fill.closePath();
    const edge = new Path2D();
    edge.moveTo(xa, a.y0);
    edge.bezierCurveTo(c1, a.y0, c2, b.y0, xb, b.y0);
    return (l._band = { ver: this.ver, g, grad, fill, edge });
  }

  /** a link's ambient particles (composite «lighter» set by the caller); true when any */
  private drawParticles(g: CanvasRenderingContext2D, l: RLink, dt: number): boolean {
    const L = this.nodes.get(l.L)!;
    const R = this.nodes.get(l.R)!;
    const inFocus = this.linkInFocus(l);
    const want = l.rate > 0 ? Math.min(70, Math.round(3 + l.rate * 1.6)) : 0; // no traffic, no trail
    const share = (l.dirF + 1) / (l.dirF + l.dirB + 2);
    while (l.parts.length < want) l.parts.push({ t: Math.random(), lat: 0.12 + Math.random() * 0.76, v: 0.12 + Math.random() * 0.18, f: Math.random() < share });
    if (l.parts.length > want) l.parts.length = want;
    if (!l.parts.length) return false;
    const G = this.geo(l);
    const pt = this.pt;
    const peak = inFocus ? 0.55 : 0.08;
    for (const p of l.parts) {
      p.t += dt * p.v * (l.loop ? 0.6 : 1);
      if (p.t > 1) {
        p.t -= 1;
        p.lat = 0.12 + Math.random() * 0.76;
        p.f = Math.random() < share;
      }
      const { x, y } = this.at(G, p.f ? p.t : 1 - p.t, p.lat, pt);
      const a = peak * Math.sin(Math.PI * p.t);
      // the dot drawn once per colour and quarter pixel, copied with the alpha
      const [ix, fx] = this.snap(x);
      const [iy, fy] = this.snap(y);
      const sp = this.particleSprite(p.f ? L.col : R.col, fx, fy);
      if (sp) {
        g.globalAlpha = a;
        this.copy(g, sp.cv, ix - sp.x, iy - sp.y);
        continue;
      }
      g.fillStyle = hexA(p.f ? L.col : R.col, a);
      g.beginPath();
      g.arc(x, y, PARTICLE_R, 0, 6.283);
      g.fill();
    }
    g.globalAlpha = 1;
    return true;
  }

  /** a column node: its bar (state, heat, breathing), name, badge, rate, health ring;
   * `live` (every frame, on the river's canvas): the halo and the marks from sprites */
  private drawNode(g: CanvasRenderingContext2D, n: RNode, calm: boolean, live = false): void {
    const al = this.nodeInFocus(n) ? 1 : 0.25;
    const st = this.agentStates[n.key];
    // sleeping: dimmed bar; paused: grey; working: full colour and a soft breathing glow
    const barCol = st === "in pausa" ? "#8b99c3" : n.col;
    const barAl = st === "dorme" ? al * 0.4 : st === "in pausa" ? al * 0.5 : al;
    const breath = st === "lavora" ? (calm ? 8 : 8 + 7 * Math.sin(this.last / 450)) : 0;
    const blur = (st === "dorme" || st === "in pausa" ? 4 : 18) + n.heat * 30 + breath;
    const x0 = n.x - BW / 2;
    const y0 = n.y - n.h / 2;
    const halo = live ? this.haloSprite(barCol, barAl, BW, n.h, 6, blurStep(blur)) : null;
    if (halo) g.drawImage(halo.cv, x0 + halo.x, y0 + halo.y, halo.w, halo.h);
    else {
      g.shadowColor = barCol;
      g.shadowBlur = blur;
    }
    g.fillStyle = hexA(barCol, barAl);
    this.roundRect(g, x0, y0, BW, n.h, 6);
    g.fill();
    g.shadowBlur = 0;
    g.fillStyle = hexA("#ffffff", (0.25 + n.heat * 0.6) * al);
    this.roundRect(g, n.x - 2, y0 + 3, 4, Math.max(0, n.h - 6), 2);
    g.fill();
    const marks = live ? this.marksSprite(n, al, st) : null;
    if (marks) g.drawImage(marks.cv, marks.x, marks.y, marks.w, marks.h);
    else this.drawMarks(g, n, al, st);
  }

  /** a node's name, sleep sign, badge, rate and health ring, drawn once per change on the
   * device pixel grid (copied whole pixel for whole pixel: the same pixels) */
  private marksSprite(n: RNode, al: number, st: AgentState | undefined): Sprite | null {
    const badge = this.badges[n.key] ?? "";
    const hs = this.health[n.key]?.state ?? "";
    return this.names.get(`${n.key}|${this.ver}|${al}|${st}|${badge}|${hs}|${n.x}|${n.y}|${n.h}`, () => {
      const g0 = this.g!;
      g0.font = `600 13.5px ${FONT}`;
      let tw = g0.measureText(n.label).width + 40;
      g0.font = `600 10.5px ${MONO}`;
      tw = Math.max(tw, g0.measureText(badge).width + 4, 120);
      const left = n.column === 0;
      const D = this.DPR;
      const xa = left ? n.x - 16 - tw : n.x - BW / 2 - 8;
      const xb = left ? n.x + BW / 2 + 8 : n.x + 16 + tw;
      const ya = Math.min(n.y - n.h / 2 - 8, n.y - 14);
      const yb = Math.max(n.y + n.h / 2 + 8, n.y + 44);
      const X = Math.floor(xa * D);
      const Y = Math.floor(ya * D);
      const c = spriteCanvas(Math.ceil(xb * D) - X, Math.ceil(yb * D) - Y);
      if (!c) return null;
      c.g.setTransform(D, 0, 0, D, -X, -Y);
      this.drawMarks(c.g, n, al, st);
      return { cv: c.cv, x: X / D, y: Y / D, w: c.cv.width / D, h: c.cv.height / D };
    });
  }

  private drawMarks(g: CanvasRenderingContext2D, n: RNode, al: number, st: AgentState | undefined): void {
    const left = n.column === 0;
    g.font = `600 13.5px ${FONT}`;
    g.textAlign = left ? "right" : "left";
    g.textBaseline = "middle";
    g.fillStyle = hexA("#e8eeff", al);
    g.fillText(n.label, n.x + (left ? -16 : 16), n.y);
    if (st === "dorme" || st === "in pausa") {
      const w = g.measureText(n.label).width + 8;
      g.fillStyle = hexA("#b9c6f2", al * 0.8);
      g.fillText(st === "dorme" ? "z" : "⏸", n.x + (left ? -16 - w : 16 + w), n.y);
    }
    const badge = this.badges[n.key];
    if (badge) {
      g.font = `600 10.5px ${MONO}`;
      g.fillStyle = hexA("#b9c6f2", al * 0.85);
      g.fillText(badge, n.x + (left ? -16 : 16), n.y + 16);
    }
    if (n.h > 46) {
      g.font = `11.5px ${FONT}`;
      g.fillStyle = hexA("#8b99c3", al);
      const pm = this.summary?.nodes[n.key] ?? 0;
      g.fillText(`${pm > 0 && pm < 1 ? pm.toLocaleString("it-IT", { maximumFractionDigits: 1 }) : Math.round(pm)} / min`, n.x + (left ? -16 : 16), n.y + (badge ? 31 : 17));
    }
    // health ring: the node's state (GET /api/flow/health), the reason in the card
    const hs = this.health[n.key]?.state;
    if (hs) {
      g.strokeStyle = HEALTH_COLORS[hs];
      g.lineWidth = hs === "ok" ? 1 : 2;
      g.setLineDash?.(hs === "sconosciuto" ? [3, 3] : []);
      this.roundRect(g, n.x - BW / 2 - 4, n.y - n.h / 2 - 4, BW + 8, n.h + 8, 9);
      g.stroke();
      g.setLineDash?.([]);
    }
  }

  /** the replay clock: moves with the speed, never ahead of the replay delay; when it
   * falls behind by more than delay + spread (a pause, a hidden tab, a slow frame) it snaps
   * back to the delay: what is too old joins the history, what was just behind is spread
   * over SPREAD_MS (no comet storm); due events start their comets */
  private advanceClock(raw: number): void {
    if (this.playT === null || this.paused) return;
    const r = this.replay;
    if (r) {
      const limit = Math.min(r.to, r.horizon);
      // an empty stretch is skipped: straight to just before the next event
      const next = r.next < this.recent.length ? this.recent[r.next].t : null;
      const jump = idleJump(this.playT, next, r.speed, limit, r.to);
      if (jump !== null) {
        if (jump - this.playT >= SKIP_NOTE_MIN_MS) this.skip = { from: this.playT, to: jump, seq: (this.skip?.seq ?? 0) + 1 };
        this.playT = jump;
      }
      if (this.playT < limit) this.playT = Math.min(limit, this.playT + Math.round(raw * 1000) * r.speed);
      let n = 0;
      while (r.next < this.recent.length && this.recent[r.next].t <= this.playT) {
        const ev = this.recent[r.next++].ev;
        if (n++ < REPLAY_BURST && this.valid(ev)) this.run(ev);
        else this.launchCb?.(ev); // diary and timeline only
      }
      return;
    }
    const live = this.liveNow();
    const target = live - REPLAY_DELAY_MS;
    this.playT = Math.min(this.playT + raw * 1000 * this.speed, target);
    if (target - this.playT > SPREAD_MS) {
      this.playT = target;
      const behind = this.queue.filter((q) => q.at < target);
      const ahead = this.queue.filter((q) => q.at >= target);
      const recent = behind.filter((q) => Date.parse(q.ev.ts) >= target - LATE_MS);
      behind.filter((q) => Date.parse(q.ev.ts) < target - LATE_MS).forEach((q) => this.launchCb?.(q.ev));
      recent.forEach((q, i) => (q.at = target + (i / recent.length) * SPREAD_MS));
      this.queue = [...recent, ...ahead].sort((a, b) => a.at - b.at);
    }
    while (this.queue.length && this.queue[0].at <= this.playT) this.run(this.queue.shift()!.ev);
  }

  /** once a second: drop old history, prevailing directions in the window, focus */
  private stats(now: number): void {
    this.lastStats = now;
    const play = this.playT ?? this.liveNow();
    if (!this.replay) {
      const keepFrom = this.liveNow() - KEEP_MS; // the live clock: trimmed during a pause too
      let cut = 0;
      while (cut < this.recent.length && this.recent[cut].t < keepFrom) cut++;
      if (cut) this.recent.splice(0, cut);
    }
    this.links.forEach((l) => {
      l.dirF = 0;
      l.dirB = 0;
    });
    // the pills' glow: the last served call of each connector, from the history kept
    for (let i = this.upper(play - PILL_GLOW_MS), end = this.upper(play); i < end; i++) {
      const { t, ev } = this.recent[i];
      if (this.nodes.get(ev.who)?.hub && t > (this.served.get(ev.who) ?? -Infinity)) this.served.set(ev.who, t);
    }
    const from = play - this.win * 60_000;
    for (let i = this.upper(from - 1), end = this.upper(play); i < end; i++) {
      const { t, ev } = this.recent[i];
      if (t < from) continue;
      for (let i = 0; i < ev.path.length - 1; i++) {
        const h = this.hopLink(ev.path[i], ev.path[i + 1]);
        if (!h) continue;
        if (h.fwd) h.link.dirF++;
        else h.link.dirB++;
      }
    }
    this.refreshFocus();
  }

  /** a connector beside its hub: a dot in its health colour (dashed ring: never checked),
   * its short name in small type */
  /** the «Fonti» ribbon: group captions and the pills (status dot, full name, glow) */
  private drawRibbon(g: CanvasRenderingContext2D, which: (n: RNode) => boolean, captions = true, live = false): void {
    if (!this.ribbon.h) return;
    const px = this.pillFont;
    g.textBaseline = "middle";
    g.textAlign = "left";
    g.font = `700 ${Math.max(9, px - 2)}px ${FONT}`;
    g.fillStyle = "#5f6f9e";
    if (captions) for (const c of this.ribbon.captions) g.fillText(c.text, c.x, c.y);
    this.nodes.forEach((n) => {
      const p = n.pill;
      if (!p || !which(n)) return;
      const state = this.health[n.key]?.state;
      const dot = satelliteColor(state);
      const glow = this.glowOf(n.key);
      // live (every frame): the fading halo from a sprite, in 32 steps
      const gq = Math.round(glow * 32) / 32;
      const halo = live ? this.haloSprite(KIND_COLORS.conn, 0.05 + gq * 0.22, p.w, p.h, p.h / 2, blurStep(gq * 16)) : null;
      if (halo) g.drawImage(halo.cv, p.x + halo.x, p.y + halo.y, halo.w, halo.h);
      else {
        g.shadowColor = KIND_COLORS.conn;
        g.shadowBlur = glow * 16;
      }
      this.roundRect(g, p.x, p.y, p.w, p.h, p.h / 2);
      g.fillStyle = hexA(KIND_COLORS.conn, 0.05 + glow * 0.22);
      g.fill();
      g.shadowBlur = 0;
      g.strokeStyle = hexA(state === "errore" ? ERROR_COLOR : KIND_COLORS.conn, 0.22 + glow * 0.6);
      g.lineWidth = 1;
      g.stroke();
      g.fillStyle = hexA(dot, state === "sconosciuto" || !state ? 0.6 : 1);
      g.beginPath();
      g.arc(p.x + 10, p.y + p.h / 2, Math.max(3, px / 4), 0, 6.283);
      g.fill();
      g.font = `500 ${px}px ${FONT}`;
      g.fillStyle = hexA("#e8eeff", 0.7 + glow * 0.3);
      g.fillText(p.text, p.x + 10 + px / 2 + 6, p.y + p.h / 2 + 0.5);
    });
  }

  private drawHeads(g: CanvasRenderingContext2D, cols: RNode[][], m: { left: number; right: number }): void {
    g.textAlign = "center";
    g.textBaseline = "alphabetic";
    const ls = "letterSpacing" in g;
    cols.forEach((c, i) => {
      if (!c.length) return;
      const x = this.colX(i, m);
      g.font = `700 11px ${FONT}`;
      if (ls) (g as unknown as { letterSpacing: string }).letterSpacing = "2px";
      g.fillStyle = "#5f6f9e";
      g.fillText(COLUMN_HEADS[i].title, x, 16);
      if (ls) (g as unknown as { letterSpacing: string }).letterSpacing = "0px";
      g.font = `500 11px ${FONT}`;
      g.fillStyle = "#4c5a85";
      g.fillText(COLUMN_HEADS[i].sub, x, 31);
    });
  }

  /** the 2-minute mini chart, redrawn only when its counts change; true while it holds
   * events (it scrolls) */
  private drawTimeline(): boolean {
    const tg = this.tg;
    const TW = this.TW;
    const TH = this.TH;
    if (!tg || TW <= 0 || TH <= 0) return false;
    const play = this.playT ?? this.liveNow() - REPLAY_DELAY_MS;
    const series = Array.from({ length: TIMELINE_S }, () => ({ agent: 0, rules: 0, system: 0 }));
    let any = false;
    for (let i = this.upper(play) - 1; i >= 0; i--) {
      const { t, ev } = this.recent[i];
      const ago = Math.floor((play - t) / 1000);
      if (ago >= TIMELINE_S) break;
      series[TIMELINE_S - 1 - ago][originOf(ev)]++;
      any = true;
    }
    const key = `${this.replay ? 1 : 0}|${series.map((s) => `${s.agent},${s.rules},${s.system}`).join(";")}`;
    if (key === this.timelineKey) return any;
    this.timelineKey = key;
    tg.clearRect(0, 0, TW, TH);
    const max = Math.max(3, ...series.map((s) => s.agent + s.rules + s.system));
    const dx = TW / (TIMELINE_S - 1);
    for (let y = 0; y <= 3; y++) {
      tg.strokeStyle = "rgba(255,255,255,.05)";
      tg.lineWidth = 1;
      tg.beginPath();
      tg.moveTo(0, TH - (y / 3) * TH + 0.5);
      tg.lineTo(TW, TH - (y / 3) * TH + 0.5);
      tg.stroke();
    }
    const base = series.map(() => 0);
    for (const o of ORIGINS) {
      tg.beginPath();
      series.forEach((s, i) => {
        const y = TH - ((base[i] + s[o.key]) / max) * (TH - 6);
        if (i) tg.lineTo(i * dx, y);
        else tg.moveTo(0, y);
      });
      for (let i = series.length - 1; i >= 0; i--) tg.lineTo(i * dx, TH - (base[i] / max) * (TH - 6));
      tg.closePath();
      const gr = tg.createLinearGradient(0, 0, 0, TH);
      gr.addColorStop(0, `${o.color}cc`);
      gr.addColorStop(1, `${o.color}22`);
      tg.fillStyle = gr;
      tg.fill();
      series.forEach((s, i) => (base[i] += s[o.key]));
    }
    tg.fillStyle = "#6f80b3";
    tg.font = `11px ${FONT}`;
    tg.textBaseline = "alphabetic";
    tg.textAlign = "right";
    tg.fillText(this.replay ? "ora mostrata" : "adesso", TW - 2, 12);
    tg.textAlign = "left";
    tg.fillText("−2 min", 2, 12);
    return any;
  }

  private roundRect(g: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, r: number): void {
    r = Math.max(0, Math.min(r, w / 2, h / 2));
    g.beginPath();
    g.moveTo(x + r, y);
    g.arcTo(x + w, y, x + w, y + h, r);
    g.arcTo(x + w, y + h, x, y + h, r);
    g.arcTo(x, y + h, x, y, r);
    g.arcTo(x, y, x + w, y, r);
    g.closePath();
  }
}
