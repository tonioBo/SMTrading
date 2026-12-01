import { afterEach, describe, expect, it, vi } from "vitest";
import type { FlowEvent, FlowMap, FlowNode } from "@/api/types";
import { RiverCanvas, SAT_R, SATELLITE_COLORS, satelliteColor, stackSatellites } from "./RiverCanvas";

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

function make(w = 1920, h = 900): RiverCanvas {
  fills = [];
  texts = [];
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(() => recording(fills, texts) as never);
  river = new RiverCanvas(sized(w, h), sized(700, 100));
  return river;
}

afterEach(() => {
  river?.destroy();
  river = null;
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe("stackSatellites", () => {
  it("centres a stack on its hub when there is room", () => {
    const [ys] = stackSatellites([{ y: 300, n: 3 }], 50, 800);
    expect(ys).toHaveLength(3);
    expect((ys[0] + ys[2]) / 2).toBeCloseTo(300);
    expect(ys[1] - ys[0]).toBeGreaterThanOrEqual(11);
  });

  it("never lets two stacks overlap and keeps them inside the canvas", () => {
    const [a, b] = stackSatellites([{ y: 600, n: 9 }, { y: 680, n: 10 }], 54, 700);
    expect(b[0]).toBeGreaterThan(a[a.length - 1]);
    expect(Math.min(...a)).toBeGreaterThanOrEqual(54);
    expect(Math.max(...b)).toBeLessThanOrEqual(700);
  });

  it("has nothing to place without satellites", () => {
    expect(stackSatellites([{ y: 10, n: 0 }], 0, 100)).toEqual([[]]);
  });
});

describe("connectors as satellites", () => {
  it("leaves the column nodes where they were", () => {
    const r = make();
    r.setMap({ nodes: CORE, links: CORE_LINKS });
    r.drawFrame(1000);
    const before = Object.fromEntries(CORE.map((n) => [n.key, r.nodePosition(n.key)]));
    r.setMap(FULL);
    r.drawFrame(1016);
    for (const n of CORE) expect(r.nodePosition(n.key)).toEqual(before[n.key]);
  });

  it("stacks each connector beside its hub, after the column's labels, never overlapping", () => {
    const r = make();
    r.setMap(FULL);
    r.drawFrame(1000);
    const px = r.nodePosition("px")!;
    const ds = r.nodePosition("ds")!;
    const ys = SATS.map((n) => r.nodePosition(n.key)!);
    const widest = "Motore ordini".length * 7;
    for (const p of ys) {
      expect(p.x).toBeGreaterThanOrEqual(px.x + widest + 16);
      expect(p.y).toBeGreaterThanOrEqual(54);
      expect(p.y).toBeLessThanOrEqual(900);
    }
    const sorted = ys.map((p) => p.y).sort((a, b) => a - b);
    for (let i = 1; i < sorted.length; i++) expect(sorted[i] - sorted[i - 1]).toBeGreaterThanOrEqual(2 * SAT_R + 2);
    // the price providers above the data sources, like their hubs
    const lastPx = Math.max(...PX.map(sat("px")).map((n) => r.nodePosition(n.key)!.y));
    const firstDs = Math.min(...DS.map(sat("ds")).map((n) => r.nodePosition(n.key)!.y));
    expect(px.y).toBeLessThan(ds.y);
    expect(lastPx).toBeLessThan(firstDs);
    expect(r.linkKeys()).toContain("conn:yahoo|px");
  });

  it("fits on a smaller screen too", () => {
    const r = make(1280, 600);
    r.setMap(FULL);
    r.drawFrame(1000);
    const ys = SATS.map((n) => r.nodePosition(n.key)!.y).sort((a, b) => a - b);
    expect(ys[0]).toBeGreaterThanOrEqual(54);
    expect(ys[ys.length - 1]).toBeLessThanOrEqual(600);
    for (let i = 1; i < ys.length; i++) expect(ys[i] - ys[i - 1]).toBeGreaterThanOrEqual(10.9);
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
    expect(texts).toContain("Frankfurter (ca…"); // long names cut short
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
