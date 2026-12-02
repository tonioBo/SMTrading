import { afterEach, describe, expect, it, vi } from "vitest";
import type { FlowEvent, FlowMap, FlowNode } from "@/api/types";
import type { FlowHealthState, FlowSummary } from "@/api/types";
import { type Box, RiverCanvas, SAT_MAX, SATELLITE_COLORS, satelliteColor, visibleSatellites } from "./RiverCanvas";

/** jsdom has no 2D context: a stand-in recording the fill styles and texts */
function recording(fills: string[], texts: string[]): CanvasRenderingContext2D {
  const gradient = { addColorStop: () => {} };
  const t: Record<string, unknown> = {
    measureText: (s: string) => ({ width: s.length * 7 }),
    createLinearGradient: () => gradient,
    createRadialGradient: () => gradient,
  };
  return new Proxy(t, {
    get: (o, p: string) => {
      if (p === "fill") return () => fills.push(String(o.fillStyle));
      if (p === "fillText") return (s: string) => texts.push(s);
      return p in o ? o[p] : () => {};
    },
    set: (o, p: string, v) => {
      o[p] = v;
      return true;
    },
  }) as unknown as CanvasRenderingContext2D;
}

function sized(w: number, h: number) {
  const host = document.createElement("div");
  Object.defineProperty(host, "clientWidth", { value: w });
  Object.defineProperty(host, "clientHeight", { value: h });
  const c = document.createElement("canvas");
  host.appendChild(c);
  return c;
}

const CORE: FlowNode[] = [
  { key: "pc", label: "Paperclip", kind: "agent", column: 1, description: "" },
  { key: "mcp", label: "MCP SMTrading", kind: "core", column: 2, description: "" },
  { key: "ng", label: "Neurograph", kind: "ng", column: 3, description: "" },
  { key: "eng", label: "Motore ordini", kind: "core", column: 3, description: "" },
  { key: "db", label: "Database", kind: "db", column: 3, description: "" },
  { key: "px", label: "Prezzi", kind: "data", column: 3, description: "" },
  { key: "ds", label: "Fonti dati", kind: "data", column: 3, description: "" },
  { key: "tg", label: "Telegram", kind: "tg", column: 4, description: "" },
];
const CORE_LINKS: [string, string][] = [
  ["pc", "mcp"],
  ["mcp", "eng"],
  ["mcp", "px"],
  ["mcp", "ds"],
  ["mcp", "db"],
  ["mcp", "ng"],
  ["eng", "tg"],
];
const PX = ["Alpaca", "Binance", "CoinGecko", "Frankfurter (cambi)", "Kraken", "Notizie RSS", "Twelve Data", "Yahoo", "eToro"];
const DS = ["BCE", "CFTC", "Cboe", "Eurostat", "FINRA", "FRED", "ForexFactory", "GDELT", "SEC EDGAR", "alternative.me"];
const sat = (hub: string) => (label: string): FlowNode => ({
  key: `conn:${label.toLowerCase().replace(/\W/g, "")}`,
  label,
  kind: "conn",
  column: 3,
  hub,
  description: "Dà prezzi",
});
const SATS = [...PX.map(sat("px")), ...DS.map(sat("ds"))];
const FULL: FlowMap = { nodes: [...CORE, ...SATS], links: [...CORE_LINKS, ...SATS.map((n) => [n.key, n.hub!] as [string, string])] };

let river: RiverCanvas | null = null;
let fills: string[] = [];
let texts: string[] = [];

function make(w = 1920, h = 900, tv = false): RiverCanvas {
  fills = [];
  texts = [];
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(() => recording(fills, texts) as never);
  river = new RiverCanvas(sized(w, h), sized(700, 100), { tv });
  return river;
}

const meets = (a: Box, b: Box) => a.x0 < b.x1 && b.x0 < a.x1 && a.y0 < b.y1 && b.y0 < a.y1;
/** a few frames: the band widths settle */
const settle = (r: RiverCanvas) => {
  for (let i = 0; i < 5; i++) r.drawFrame(1000 + i * 16);
};

afterEach(() => {
  river?.destroy();
  river = null;
  vi.restoreAllMocks();
  vi.useRealTimers();
});

const all = (state: FlowHealthState) => Object.fromEntries(SATS.map((n) => [n.key, { state, reason: state }]));
const summaryOf = (links: Record<string, number>): FlowSummary => ({
  links: Object.fromEntries(Object.entries(links).map(([k, calls]) => [k, { calls, errors: 0, top_tools: [] }])),
  nodes: {},
  head: { calls_per_min: 0, orders_today: 0, errors_window: 0, mcp_latency_ms: null },
});
const key = (label: string) => sat("px")(label).key;
/** the column nodes' bars (with their name's height around the centre) */
const bars = (r: RiverCanvas): Box[] =>
  CORE.map((n) => {
    const p = r.nodePosition(n.key)!;
    return { key: `bar:${n.key}`, x0: p.x - 9, y0: p.y - 11, x1: p.x + 9, y1: p.y + 11 };
  });

describe("visibleSatellites", () => {
  const s = (k: string, over: Partial<{ state: FlowHealthState; calls: number; recent: boolean }> = {}) => ({ key: k, label: k, calls: 0, recent: false, ...over });

  it("hides the idle healthy connectors", () => {
    expect(visibleSatellites([s("a", { state: "ok" }), s("b"), s("c", { state: "sconosciuto" })])).toEqual([]);
  });

  it("shows those that served a call, or are in trouble", () => {
    expect(visibleSatellites([s("a", { calls: 2 }), s("b", { recent: true }), s("c", { state: "errore" }), s("d", { state: "attenzione" }), s("e", { state: "ok" })])).toEqual(["a", "b", "c", "d"]);
  });

  it("keeps at most SAT_MAX, trouble first, then the busiest", () => {
    const list = [s("q1", { calls: 1 }), s("q9", { calls: 9 }), s("q5", { calls: 5 }), s("err", { state: "errore" }), s("q3", { calls: 3 }), s("r", { recent: true })];
    expect(SAT_MAX).toBe(4);
    expect(visibleSatellites(list)).toEqual(["err", "q3", "q5", "q9"]);
    expect(visibleSatellites(list, 1)).toEqual(["err"]);
  });
});

describe("connectors as satellites", () => {
  it("leaves every column node where it was before the connectors", () => {
    const r = make();
    r.setMap({ nodes: CORE, links: CORE_LINKS });
    settle(r);
    const before = Object.fromEntries(CORE.map((n) => [n.key, r.nodePosition(n.key)]));
    r.setMap(FULL);
    r.setHealth(all("errore"));
    settle(r);
    for (const n of CORE) expect(r.nodePosition(n.key)).toEqual(before[n.key]);
    expect(r.linkKeys()).toContain("conn:yahoo|px");
  });

  it("collapses the idle healthy connectors into one chip per hub", () => {
    const r = make(1920, 1080);
    r.setMap(FULL);
    r.setHealth(all("ok"));
    settle(r);
    expect(r.satelliteBoxes()).toEqual([]);
    expect(r.chipOf("px")).toBe(`+${PX.length} connettori`);
    expect(r.chipOf("ds")).toBe(`+${DS.length} connettori`);
    expect(r.chipMembers("ds")).toHaveLength(DS.length);
    expect(texts).toContain(`+${PX.length} connettori`);
  });

  it("shows the ones in trouble or that served a call, at most four, the rest counted", () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    const NOW = Date.parse("2026-12-02T10:00:00Z");
    vi.setSystemTime(NOW);
    const r = make(1920, 1080);
    r.setMap(FULL);
    r.setHealth({ ...all("ok"), [key("Kraken")]: { state: "errore", reason: "HTTP 503" }, [key("CoinGecko")]: { state: "attenzione", reason: "quota" } });
    r.setSummary(summaryOf({ [`${key("Yahoo")}|px`]: 5 }));
    const ev: FlowEvent = {
      id: "conn:1-0",
      ts: new Date(NOW - 30_000).toISOString(),
      kind: "conn",
      who: key("Binance"),
      path: [key("Binance"), "px"],
      hops: ["prezzi"],
      outcome: "ok",
      latency_ms: null,
      symbol: null,
    };
    r.push([ev], new Date(NOW).toISOString());
    settle(r);
    const shown = r.satelliteBoxes().map((b) => b.key).sort();
    expect(shown).toEqual([key("Binance"), key("CoinGecko"), key("Kraken"), key("Yahoo")].sort());
    expect(r.chipOf("px")).toBe(`+${PX.length - 4} connettori`);
    expect(texts).toContain("Kraken"); // full names
  });

  for (const [w, h, tv] of [
    [1920, 1080, false],
    [1536, 864, true],
    [1280, 720, false],
    [1536, 560, true],
    [1280, 480, true],
  ] as const) {
    it(`covers no name, no node and no other satellite, inside the canvas (${w}×${h}${tv ? ", TV" : ""})`, () => {
      const r = make(w, h, tv);
      r.setMap(FULL);
      r.setHealth(all("errore")); // all wanting to be shown: the most crowded case
      settle(r);
      const sats = [...r.satelliteBoxes(), ...r.chipBoxes()];
      expect(r.satelliteBoxes().length).toBeLessThanOrEqual(2 * SAT_MAX);
      const others = [...r.labelBoxes(), ...bars(r)];
      for (const s of sats) {
        for (const o of others) expect(meets(s, o), `${s.key} covers ${o.key}`).toBe(false);
        expect(s.y0, s.key).toBeGreaterThanOrEqual(0);
        expect(s.y1, s.key).toBeLessThanOrEqual(h);
        expect(s.x0, s.key).toBeGreaterThanOrEqual(0);
      }
      for (let i = 0; i < sats.length; i++) for (let j = i + 1; j < sats.length; j++) expect(meets(sats[i], sats[j]), `${sats[i].key} / ${sats[j].key}`).toBe(false);
      // every connector is shown or counted in a chip, when its hub has room for one
      const counted = ["px", "ds"].reduce((a, k) => a + r.chipMembers(k).length, 0);
      if (r.chipOf("px") && r.chipOf("ds")) expect(r.satelliteBoxes().length + counted).toBe(SATS.length);
    });
  }

  it("draws the TV names larger", () => {
    const sizeOf = (tv: boolean) => {
      const r = make(1920, 1080, tv);
      r.setMap(FULL);
      r.setHealth(all("errore"));
      settle(r);
      const b = r.satelliteBoxes()[0];
      r.destroy();
      return b.y1 - b.y0;
    };
    expect(sizeOf(true)).toBeGreaterThan(sizeOf(false));
  });

  it("colours each shown connector by its health", () => {
    const r = make();
    r.setMap(FULL);
    r.setHealth({ [key("Kraken")]: { state: "errore", reason: "HTTP 503" }, [key("CoinGecko")]: { state: "attenzione", reason: "quota" }, [key("Yahoo")]: { state: "ok", reason: "ok" } });
    r.setSummary(summaryOf({ [`${key("Yahoo")}|px`]: 1, [`${key("Alpaca")}|px`]: 1 }));
    settle(r);
    const rgb = (hex: string) => {
      const n = parseInt(hex.slice(1), 16);
      return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},`;
    };
    for (const st of ["ok", "errore", "attenzione", "sconosciuto"] as const) {
      expect(fills.some((f) => f.startsWith(rgb(SATELLITE_COLORS[st]))), st).toBe(true);
    }
    expect(satelliteColor(undefined)).toBe(SATELLITE_COLORS.sconosciuto);
    expect(texts).toContain("Yahoo");
  });

  it("draws a connector's real call as a comet to its hub, and hits the satellite", () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    const NOW = "2026-12-01T10:00:00Z";
    vi.setSystemTime(new Date(NOW));
    const r = make();
    r.setMap(FULL);
    r.setHealth({ "conn:yahoo": { state: "errore", reason: "x" } });
    settle(r);
    const ev: FlowEvent = {
      id: "conn:1764583200000-0",
      ts: NOW,
      kind: "conn",
      who: "conn:yahoo",
      path: ["conn:yahoo", "px"],
      hops: ["prezzi"],
      outcome: "ok",
      latency_ms: null,
      symbol: null,
    };
    r.push([ev], NOW);
    expect(r.scheduledCount()).toBe(1);
    const clicked: string[] = [];
    r.onNodeClick((k) => {
      clicked.push(k);
      return true;
    });
    const y = r.nodePosition("conn:yahoo")!;
    r.clickAt(y.x, y.y);
    expect(clicked).toEqual(["conn:yahoo"]);
  });
});
