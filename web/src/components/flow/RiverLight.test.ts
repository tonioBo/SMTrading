/** The light renderer (05/12): cached layers, frame cap and stop, pause when hidden, pixel
 * density, comet budget and merging — the same drawing, less work. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { FlowEvent, FlowMap, FlowSummary } from "@/api/types";
import { fakeDisplay } from "@/test/fakeDisplay";
import { MAX_PULSES, MAX_PULSES_TV, REPLAY_DELAY_MS, RiverCanvas, type RiverOptions } from "./RiverCanvas";

/** a 2D context that counts its calls (per canvas) */
const calls = new Map<HTMLCanvasElement, Record<string, number>>();
function countingContext(c: HTMLCanvasElement): CanvasRenderingContext2D {
  const n: Record<string, number> = {};
  calls.set(c, n);
  const gradient = { addColorStop: () => {} };
  const target: Record<string, unknown> = {
    measureText: (s: string) => ({ width: s.length * 7 }),
    createLinearGradient: () => gradient,
    createRadialGradient: () => gradient,
  };
  return new Proxy(target, {
    get: (t, p: string) => {
      if (p in t) return t[p];
      return () => void (n[p] = (n[p] ?? 0) + 1);
    },
    set: (t, p: string, v) => {
      t[p] = v;
      return true;
    },
  }) as unknown as CanvasRenderingContext2D;
}

const MAP: FlowMap = {
  nodes: [
    { key: "agent:a1", label: "Portfolio Manager", kind: "agent", column: 0, description: "" },
    { key: "pc", label: "Paperclip", kind: "agent", column: 1, description: "" },
    { key: "mcp", label: "MCP SMTrading", kind: "core", column: 2, description: "" },
    { key: "eng", label: "Motore ordini", kind: "core", column: 3, description: "" },
  ],
  links: [
    ["agent:a1", "pc"],
    ["pc", "mcp"],
    ["mcp", "eng"],
  ],
};
const QUIET: FlowSummary = { links: {}, nodes: {}, head: { calls_per_min: 0, orders_today: 0, errors_window: 0, mcp_latency_ms: null } };
const T0 = Date.parse("2026-12-05T10:00:00Z");

function event(id: string, over: Partial<FlowEvent> = {}): FlowEvent {
  return { id, ts: new Date(T0).toISOString(), kind: "mcp", who: "agent:a1", path: ["agent:a1", "pc", "mcp", "eng"], hops: ["place_order", "place_order", "place_order"], outcome: "ok", latency_ms: 10, symbol: "SPY", ...over };
}

let river: RiverCanvas;
let main: HTMLCanvasElement;
let display: ReturnType<typeof fakeDisplay>;

function make(opts: RiverOptions = {}, dpr = 1) {
  vi.stubGlobal("devicePixelRatio", dpr);
  const host = document.createElement("div");
  Object.defineProperty(host, "clientWidth", { value: 1200 });
  Object.defineProperty(host, "clientHeight", { value: 560 });
  main = document.createElement("canvas");
  host.appendChild(main);
  display = fakeDisplay(60);
  river?.destroy();
  river = new RiverCanvas(main, document.createElement("canvas"), { env: display.env, ...opts });
  return river;
}

/** display time passes; the system clock follows it */
const run = (ms: number) => display.run(ms, (now) => vi.setSystemTime(T0 + now));

const mainCalls = () => calls.get(main) ?? {};

beforeEach(() => {
  calls.clear();
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(T0);
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(function (this: HTMLCanvasElement) {
    return countingContext(this) as never;
  });
});

afterEach(() => {
  river.destroy();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("light river", () => {
  it("caps the pixel density: 1.5 on the portal, 1 on the TV", () => {
    make({}, 2);
    expect(main.width).toBe(1800);
    make({ tv: true }, 2);
    expect(main.width).toBe(1200);
    make({}, 1);
    expect(main.width).toBe(1200);
  });

  it("stops drawing when nothing moves, and draws again on a change", () => {
    make();
    river.setMap(MAP);
    river.setSummary(QUIET);
    run(3000); // the bands settle
    expect(river.loopRunning()).toBe(false);
    const frames = river.loopFrames();
    run(10_000);
    expect(river.loopFrames()).toBe(frames); // idle: not one frame
    river.setHealth({ mcp: { state: "errore" } });
    run(100);
    expect(river.loopFrames()).toBe(frames + 1);
    expect(river.loopRunning()).toBe(false);
  });

  it("draws the still river once on its layers: an idle frame only copies them", () => {
    make();
    river.setMap(MAP);
    river.setSummary(QUIET);
    river.setHealth({ mcp: { state: "ok" } });
    run(3000);
    const layers = river.layerDraws;
    const before = { ...mainCalls() };
    river.drawFrame(display.now() + 100);
    river.drawFrame(display.now() + 200);
    const after = mainCalls();
    expect(river.layerDraws).toBe(layers); // nothing changed: no layer redrawn
    expect((after.drawImage ?? 0) - (before.drawImage ?? 0)).toBe(4); // two layers, two frames
    expect((after.fillText ?? 0) - (before.fillText ?? 0)).toBe(0); // names come from the cache
    expect((after.stroke ?? 0) - (before.stroke ?? 0)).toBe(0); // rings and bands too
  });

  it("redraws the layers on a change of data, focus, size or layout", () => {
    make();
    river.setMap(MAP);
    river.setSummary(QUIET);
    run(3000);
    const changes: [string, () => void][] = [
      ["health", () => river.setHealth({ eng: { state: "attenzione" } })],
      ["agents", () => river.setAgentStates({ "agent:a1": "dorme" })],
      ["badges", () => river.setBadges({ "agent:a1": "oggi 1 $" })],
      ["summary", () => river.setSummary({ ...QUIET, nodes: { pc: 3 } })],
      ["map", () => river.setMap({ ...MAP, links: MAP.links.slice(0, 2) })],
      ["focus", () => river.clickAt(river.nodePosition("mcp")!.x, river.nodePosition("mcp")!.y)],
      ["size", () => window.dispatchEvent(new Event("resize"))],
    ];
    for (const [what, change] of changes) {
      const before = river.layerDraws;
      change();
      river.drawFrame(display.now() + 50);
      if (what !== "size") expect(river.layerDraws, what).toBeGreaterThan(before); // jsdom has no ResizeObserver: the window's resize
      run(3000);
    }
  });

  it("merges comets leaving together on the same link into one, each event going on", () => {
    make();
    river.setMap(MAP);
    river.setSummary(QUIET);
    const launched: string[] = [];
    river.onLaunch((e) => launched.push(e.id));
    run(1000);
    const ts = new Date(T0 + 1000 + 200).toISOString();
    river.push([1, 2, 3, 4, 5].map((i) => event(`e${i}`, { ts })), new Date(T0 + 1000).toISOString());
    run(REPLAY_DELAY_MS + 300);
    expect(launched).toEqual(["e1", "e2", "e3", "e4", "e5"]);
    expect(river.pulseLoads()).toEqual([5]); // one comet, five events
    run(1200); // the next hop: still together
    expect(river.pulseLoads()).toEqual([5]);
    run(5000);
    expect(river.pulseCount()).toBe(0);
  });

  it("keeps an error comet (another colour) and a later one apart", () => {
    make();
    river.setMap(MAP);
    river.setSummary(QUIET);
    run(1000);
    const at = (ms: number) => new Date(T0 + 1000 + ms).toISOString();
    river.push([event("a", { ts: at(200), path: ["agent:a1", "pc"], hops: ["x"] }), event("b", { ts: at(200), path: ["agent:a1", "pc"], hops: ["x"], outcome: "error" }), event("c", { ts: at(600), path: ["agent:a1", "pc"], hops: ["x"] })], new Date(T0 + 1000).toISOString());
    run(REPLAY_DELAY_MS + 700);
    expect(river.pulseLoads().sort()).toEqual([1, 1, 1]);
  });

  it.each([
    [false, MAX_PULSES],
    [true, MAX_PULSES_TV],
  ])("draws at most the comet budget at once (TV %s)", (tv, cap) => {
    make({ tv });
    // 200 agents, each on its own link: nothing to merge
    const agents = Array.from({ length: 200 }, (_, i) => ({ key: `agent:${i}`, label: `A${i}`, kind: "agent", column: 0, description: "" }));
    river.setMap({ nodes: [...agents, ...MAP.nodes.slice(1)], links: [...agents.map((a) => [a.key, "pc"] as [string, string]), ...MAP.links.slice(1)] });
    river.setSummary(QUIET);
    run(1000);
    const ts = new Date(T0 + 1000 + 200).toISOString();
    river.push(agents.map((a) => event(`x${a.key}`, { ts, who: a.key, path: [a.key, "pc"], hops: ["x"] })), new Date(T0 + 1000).toISOString());
    run(REPLAY_DELAY_MS + 300);
    expect(river.pulseCount()).toBe(cap);
  });

  it("pauses while the page is hidden and resumes cleanly", () => {
    make();
    river.setMap(MAP);
    river.setSummary({ ...QUIET, links: { "pc|mcp": { calls: 30, errors: 0, top_tools: [] } } }); // particles: always moving
    run(1000);
    expect(river.loopRunning()).toBe(true);
    let state = "hidden";
    Object.defineProperty(document, "visibilityState", { configurable: true, get: () => state });
    document.dispatchEvent(new Event("visibilitychange"));
    const at = river.loopFrames();
    run(5000);
    expect(river.loopFrames()).toBe(at);
    river.push([event("h")], new Date(T0 + 6000).toISOString()); // a poll while hidden draws nothing
    run(1000);
    expect(river.loopFrames()).toBe(at);
    state = "visible";
    document.dispatchEvent(new Event("visibilitychange"));
    run(1000);
    expect(river.loopFrames() - at).toBeGreaterThanOrEqual(29);
    expect(river.loopFrames() - at).toBeLessThanOrEqual(31);
    delete (document as unknown as Record<string, unknown>).visibilityState;
  });

  describe("sprites", () => {
    const BUSY: FlowSummary = { ...QUIET, links: { "agent:a1|pc": { calls: 20, errors: 0, top_tools: [] }, "pc|mcp": { calls: 20, errors: 0, top_tools: [] } } };
    const traffic = (from: number, n = 6, over: Partial<FlowEvent> = {}) => river.push(Array.from({ length: n }, (_, i) => event(`t${from}-${i}`, { ts: new Date(T0 + from + i * 300).toISOString(), ...over })), new Date(T0 + from).toISOString());

    it("draws comets, particles and chips from sprites: made once, then only copied", () => {
      make();
      river.setMap(MAP);
      river.setSummary(BUSY);
      traffic(1000);
      run(REPLAY_DELAY_MS + 3000);
      const made = river.spritesMade();
      expect(made).toBeGreaterThan(0);
      const before = { ...mainCalls() };
      for (let k = 1; k <= 5; k++) {
        traffic(1000 + k * 5500);
        run(5500);
      }
      const after = mainCalls();
      expect((after.drawImage ?? 0) - (before.drawImage ?? 0)).toBeGreaterThan(100);
      // no gradient, dot, chip text or blurred halo drawn on the river's canvas any more
      expect((after.arc ?? 0) - (before.arc ?? 0)).toBe(0);
      expect((after.fillText ?? 0) - (before.fillText ?? 0)).toBe(0);
      // per colour 3 glow sizes and 16 quarter-pixel dots, per tool name 16 chips: bounded,
      // and once all made, none more
      expect(river.spritesMade()).toBeLessThan(150);
      const all = river.spritesMade();
      for (let k = 6; k <= 10; k++) {
        traffic(1000 + k * 5500);
        run(5500);
      }
      expect(river.spritesMade() - all).toBeLessThanOrEqual(8);
    });

    it("an error comet (another colour) gets its own sprites", () => {
      make();
      river.setMap(MAP);
      river.setSummary(QUIET);
      traffic(1000, 1);
      run(REPLAY_DELAY_MS + 3000);
      const ok = river.spritesMade();
      traffic(6000, 1, { outcome: "error" }); // its last hop red: a red head and tail
      run(REPLAY_DELAY_MS + 3000);
      expect(river.spritesMade() - ok).toBeGreaterThanOrEqual(2);
    });

    it("draws them again on a change of pixel density", () => {
      make({}, 1);
      river.setMap(MAP);
      river.setSummary(BUSY);
      run(1000);
      const made = river.spritesMade();
      run(1000);
      expect(river.spritesMade()).toBe(made);
      vi.stubGlobal("devicePixelRatio", 1.5);
      window.dispatchEvent(new Event("resize"));
      run(1000);
      expect(main.width).toBe(1800);
      expect(river.spritesMade()).toBeGreaterThan(made);
    });

    it("draws names, chips and layers again once the fonts have loaded", () => {
      const fonts = new EventTarget();
      Object.defineProperty(document, "fonts", { configurable: true, value: fonts });
      try {
        make();
        river.setMap(MAP);
        river.setSummary(QUIET);
        river.setAgentStates({ "agent:a1": "lavora" }); // a breathing agent: its names from a sprite
        run(6000); // a whole breath: its halos all made
        const made = river.spritesMade();
        const layers = river.layerDraws;
        run(500);
        expect(river.spritesMade()).toBe(made);
        fonts.dispatchEvent(new Event("loadingdone"));
        run(500);
        expect(river.layerDraws).toBeGreaterThan(layers);
        expect(river.spritesMade()).toBeGreaterThan(made);
      } finally {
        delete (document as unknown as Record<string, unknown>).fonts;
      }
    });

    it("a breathing agent reuses a few halos, never a blurred shadow per frame", () => {
      make();
      river.setMap(MAP);
      river.setSummary(QUIET);
      river.setAgentStates({ "agent:a1": "lavora" });
      run(2000);
      const made = river.spritesMade();
      const frames = river.loopFrames();
      run(20_000);
      expect(river.loopFrames() - frames).toBeGreaterThan(100);
      expect(river.spritesMade() - made).toBeLessThanOrEqual(4);
    });
  });

  it("wakes for a queued event after stopping, on the live clock", () => {
    make();
    river.setMap(MAP);
    river.setSummary(QUIET);
    const launched: string[] = [];
    river.onLaunch((e) => launched.push(e.id));
    run(3000);
    river.push([event("q", { ts: new Date(T0 + 3000 + 1500).toISOString() })], new Date(T0 + 3000).toISOString());
    run(100);
    expect(launched).toEqual([]);
    run(REPLAY_DELAY_MS + 1500); // due 4 s from now: the loop sleeps until then
    expect(launched).toEqual(["q"]);
  });
});
