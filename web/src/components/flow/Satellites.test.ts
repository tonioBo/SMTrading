import { afterEach, describe, expect, it, vi } from "vitest";
import type { FlowEvent, FlowMap, FlowNode } from "@/api/types";
import { type Box, RiverCanvas, SAT_MAX, SATELLITE_COLORS, satelliteColor, satelliteGrid } from "./RiverCanvas";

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

describe("satelliteGrid", () => {
  it("fills rows of the given columns", () => {
    const g = satelliteGrid(5, 2);
    expect(g.rows).toBe(3);
    expect(g.cells[4]).toEqual({ col: 0, row: 2 });
    expect(g.more).toBe(0);
  });

  it("shows at most SAT_MAX cells, the last a «+N» chip", () => {
    const g = satelliteGrid(SAT_MAX + 3, 3);
    expect(g.cells).toHaveLength(SAT_MAX);
    expect(g.more).toBe(4);
    expect(satelliteGrid(SAT_MAX, 3).more).toBe(0);
    expect(satelliteGrid(0, 2)).toEqual({ cells: [], rows: 0, more: 0 });
    const capped = satelliteGrid(10, 2, 4);
    expect(capped.cells).toHaveLength(4);
    expect(capped.rows).toBe(2);
    expect(capped.more).toBe(7);
  });
});

describe("connectors as satellites", () => {
  it("leaves the other columns where they were", () => {
    const r = make();
    r.setMap({ nodes: CORE, links: CORE_LINKS });
    settle(r);
    const before = Object.fromEntries(CORE.map((n) => [n.key, r.nodePosition(n.key)]));
    r.setMap(FULL);
    settle(r);
    for (const n of CORE.filter((c) => c.column !== 3)) expect(r.nodePosition(n.key)).toEqual(before[n.key]);
    expect(r.linkKeys()).toContain("conn:yahoo|px");
  });

  for (const [w, h, tv] of [
    [1920, 1080, false],
    [1920, 1080, true],
    [1280, 720, false],
  ] as const) {
    it(`never covers a node's name, and keeps to a narrow lane (${w}×${h}${tv ? ", TV" : ""})`, () => {
      const r = make(w, h, tv);
      r.setMap(FULL);
      settle(r);
      const labels = r.labelBoxes();
      const sats = r.satelliteBoxes();
      expect(sats.length).toBe(PX.length + DS.length);
      for (const s of sats) for (const l of labels) expect(meets(s, l), `${s.key} covers ${l.key}`).toBe(false);
      for (let i = 0; i < sats.length; i++) for (let j = i + 1; j < sats.length; j++) expect(meets(sats[i], sats[j]), `${sats[i].key} / ${sats[j].key}`).toBe(false);
      const px = r.nodePosition("px")!;
      const next = r.nodePosition("tg")!.x;
      for (const s of sats) {
        expect(s.x0).toBeGreaterThan(px.x);
        expect(s.x1).toBeLessThanOrEqual(px.x + (next - px.x) * 0.85);
        expect(s.y0).toBeGreaterThanOrEqual(0);
        expect(s.y1).toBeLessThanOrEqual(h);
      }
      // each grid right under its hub: the price providers between «Prezzi» and «Fonti dati»
      const ds = r.nodePosition("ds")!;
      for (const n of PX.map(sat("px"))) {
        const y = r.nodePosition(n.key)!.y;
        expect(y).toBeGreaterThan(px.y);
        expect(y).toBeLessThan(ds.y);
      }
    });
  }

  // the TV's river area (the counters, timeline and diary take the rest of the 1080)
  for (const [w, h] of [
    [1920, 720],
    [1920, 560],
    [1280, 480],
  ] as const) {
    it(`keeps every shown connector inside a short TV canvas (${w}×${h})`, () => {
      const r = make(w, h, true);
      r.setMap(FULL);
      settle(r);
      const sats = r.satelliteBoxes();
      for (const s of sats) {
        expect(s.y0, s.key).toBeGreaterThanOrEqual(0);
        expect(s.y1, s.key).toBeLessThanOrEqual(h);
      }
      for (const s of sats) for (const l of r.labelBoxes()) expect(meets(s, l), `${s.key} covers ${l.key}`).toBe(false);
      for (let i = 0; i < sats.length; i++) for (let j = i + 1; j < sats.length; j++) expect(meets(sats[i], sats[j])).toBe(false);
      // every connector is shown or counted in its hub's «+N» chip
      const chips = ["px", "ds"].reduce((a, k) => a + Number((r.chipOf(k) ?? "+0").slice(1)), 0);
      expect(sats.length + chips).toBe(PX.length + DS.length);
    });
  }

  it("goes to two columns when one is too tall, before hiding any", () => {
    const r = make(1920, 720, true);
    r.setMap(FULL);
    settle(r);
    const xs = new Set(r.satelliteBoxes().map((b) => Math.round(b.x0)));
    expect(xs.size).toBeGreaterThan(1);
  });

  it("draws the TV names larger", () => {
    const sizeOf = (tv: boolean) => {
      const r = make(1920, 1080, tv);
      r.setMap(FULL);
      settle(r);
      const b = r.satelliteBoxes()[0];
      r.destroy();
      return b.y1 - b.y0;
    };
    expect(sizeOf(true)).toBeGreaterThan(sizeOf(false));
  });

  it("puts the connectors beyond SAT_MAX behind a «+N» chip", () => {
    const many = Array.from({ length: SAT_MAX + 2 }, (_, i) => sat("ds")(`Fonte ${i}`));
    const r = make();
    r.setMap({ nodes: [...CORE, ...many], links: [...CORE_LINKS, ...many.map((n) => [n.key, "ds"] as [string, string])] });
    settle(r);
    expect(r.satelliteBoxes()).toHaveLength(SAT_MAX - 1);
    expect(r.chipOf("ds")).toBe("+3");
    expect(texts).toContain("+3");
    expect(r.chipOf("px")).toBeNull();
  });

  it("colours each connector by its health and writes its short name", () => {
    const r = make();
    r.setMap(FULL);
    r.setHealth({
      "conn:yahoo": { state: "ok", reason: "Yahoo regolare" },
      "conn:kraken": { state: "errore", reason: "errore: HTTP 503" },
      "conn:coingecko": { state: "attenzione", reason: "quota esaurita" },
    });
    r.drawFrame(1000);
    const rgb = (hex: string) => {
      const n = parseInt(hex.slice(1), 16);
      return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},`;
    };
    for (const st of ["ok", "errore", "attenzione", "sconosciuto"] as const) {
      expect(fills.some((f) => f.startsWith(rgb(SATELLITE_COLORS[st])))).toBe(true);
    }
    expect(satelliteColor(undefined)).toBe(SATELLITE_COLORS.sconosciuto);
    expect(texts).toContain("Yahoo");
    expect(texts.some((t) => t.startsWith("Frankfurter"))).toBe(true);
  });

  it("draws a connector's real call as a comet to its hub, and hits the satellite", () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    const NOW = "2026-12-01T10:00:00Z";
    vi.setSystemTime(new Date(NOW));
    const r = make();
    r.setMap(FULL);
    r.drawFrame(1000);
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
