import { afterEach, describe, expect, it, vi } from "vitest";
import type { FlowEvent, FlowMap, FlowNode } from "@/api/types";
import type { FlowHealthState } from "@/api/types";
import { type Box, PILL_GLOW_MS, RiverCanvas, SATELLITE_COLORS, satelliteColor } from "./RiverCanvas";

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
/** the column nodes' bars (with their name's height around the centre) */
const bars = (r: RiverCanvas): Box[] =>
  CORE.map((n) => {
    const p = r.nodePosition(n.key)!;
    return { key: `bar:${n.key}`, x0: p.x - 9, y0: p.y - 11, x1: p.x + 9, y1: p.y + 11 };
  });

// a connector call exactly as the API sends it (live, 02/12)
const live = (who: string, ts: string): FlowEvent => ({
  id: "conn:1796189506228-0",
  ts,
  kind: "conn",
  who,
  path: [who, who.startsWith("conn:") && DS.some((l) => sat("ds")(l).key === who) ? "ds" : "px"],
  hops: ["prezzi"],
  outcome: "ok",
  latency_ms: null,
  symbol: null,
});

describe("the «Fonti» ribbon", () => {
  it("shows every connector as a pill with its full name, in two groups", () => {
    const r = make(1920, 1080);
    r.setMap(FULL);
    settle(r);
    const pills = r.pillBoxes();
    expect(pills.map((p) => p.key).sort()).toEqual(SATS.map((n) => n.key).sort());
    for (const n of SATS) expect(texts).toContain(n.label);
    expect(texts).toContain("PREZZI");
    expect(texts).toContain("FONTI DATI");
    // the price group before the data sources
    const maxPx = Math.max(...PX.map((l) => pills.find((p) => p.key === sat("px")(l).key)!.x0));
    const minDs = Math.min(...DS.map((l) => pills.find((p) => p.key === sat("ds")(l).key)!.x0));
    const rowOf = (k: string) => pills.find((p) => p.key === k)!.y0;
    expect(PX.every((l) => rowOf(sat("px")(l).key) === rowOf(sat("px")(PX[0]).key)) ? maxPx < minDs : true).toBe(true);
  });

  it("keeps the columns' spacing in the room above the ribbon", () => {
    const r = make(1920, 1080);
    r.setMap(FULL);
    r.setHealth(all("errore"));
    settle(r);
    const rh = r.ribbonHeight();
    expect(rh).toBeGreaterThan(0);
    const withPills = Object.fromEntries(CORE.map((n) => [n.key, r.nodePosition(n.key)]));
    r.destroy();
    const plain = make(1920, 1080 - rh - 10);
    plain.setMap({ nodes: CORE, links: CORE_LINKS });
    settle(plain);
    for (const n of CORE) expect(withPills[n.key], n.key).toEqual(plain.nodePosition(n.key));
  });

  for (const [w, h, tv] of [
    [1920, 1080, false],
    [1536, 864, true],
    [1280, 720, false],
    [1920, 720, true],
    [1536, 560, true],
    [1280, 480, true],
  ] as const) {
    it(`covers no name, no node and no other pill, inside the canvas (${w}×${h}${tv ? ", TV" : ""})`, () => {
      const r = make(w, h, tv);
      r.setMap(FULL);
      settle(r);
      const pills = r.pillBoxes();
      expect(pills).toHaveLength(SATS.length);
      const others = [...r.labelBoxes(), ...bars(r)];
      for (const p of pills) {
        for (const o of others) expect(meets(p, o), `${p.key} covers ${o.key}`).toBe(false);
        expect(p.x0, p.key).toBeGreaterThanOrEqual(0);
        expect(p.x1, p.key).toBeLessThanOrEqual(w);
        expect(p.y1, p.key).toBeLessThanOrEqual(h);
        const label = SATS.find((n) => n.key === p.key)!.label;
        expect(p.text === label || p.text.length >= 10, `${label} cut to ${p.text}`).toBe(true);
      }
      for (let i = 0; i < pills.length; i++) for (let j = i + 1; j < pills.length; j++) expect(meets(pills[i], pills[j]), `${pills[i].key} / ${pills[j].key}`).toBe(false);
      const rows = new Set(pills.map((p) => Math.round(p.y0)));
      expect(rows.size).toBeLessThanOrEqual(2);
    });
  }

  it("draws the TV pills larger", () => {
    const height = (tv: boolean) => {
      const r = make(1920, 1080, tv);
      r.setMap(FULL);
      settle(r);
      const b = r.pillBoxes()[0];
      r.destroy();
      return b.y1 - b.y0;
    };
    expect(height(true)).toBeGreaterThan(height(false));
  });

  it("puts each connector's health on its dot", () => {
    const r = make();
    r.setMap(FULL);
    r.setHealth({ [sat("px")("Kraken").key]: { state: "errore", reason: "HTTP 503" }, [sat("px")("CoinGecko").key]: { state: "attenzione", reason: "quota" }, [sat("px")("Yahoo").key]: { state: "ok", reason: "ok" } });
    settle(r);
    const rgb = (hex: string) => {
      const n = parseInt(hex.slice(1), 16);
      return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},`;
    };
    for (const st of ["ok", "errore", "attenzione", "sconosciuto"] as const) {
      expect(fills.some((f) => f.startsWith(rgb(SATELLITE_COLORS[st]))), st).toBe(true);
    }
    expect(satelliteColor(undefined)).toBe(SATELLITE_COLORS.sconosciuto);
  });

  it("lights a pill on a real served call and sends a comet to its hub, then fades", () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    const NOW = Date.parse("2026-12-02T05:46:00Z");
    vi.setSystemTime(NOW);
    const r = make();
    r.setMap(FULL);
    settle(r);
    const kraken = sat("px")("Kraken").key;
    const gdelt = sat("ds")("GDELT").key;
    expect(r.glowOf(kraken)).toBe(0);
    r.push([live(kraken, new Date(NOW - 1_000).toISOString()), { ...live(gdelt, new Date(NOW - 500).toISOString()), id: "conn:1796189506229-0", hops: ["lettura"] }], new Date(NOW).toISOString());
    expect(r.scheduledCount()).toBe(2); // valid paths: pill → hub
    for (let i = 0; i < 140; i++) {
      vi.setSystemTime(NOW + i * 25);
      r.drawFrame(1100 + i * 25);
    }
    expect(r.glowOf(kraken)).toBeGreaterThan(0.8);
    expect(r.glowOf(gdelt)).toBeGreaterThan(0.8);
    expect(r.glowOf(sat("px")("Yahoo").key)).toBe(0);
    vi.setSystemTime(NOW + PILL_GLOW_MS + 5_000);
    r.drawFrame(9000);
    r.drawFrame(9016);
    expect(r.glowOf(kraken)).toBe(0);
  });

  it("opens a pill's card on click", () => {
    const r = make();
    r.setMap(FULL);
    settle(r);
    const clicked: string[] = [];
    r.onNodeClick((k) => {
      clicked.push(k);
      return true;
    });
    const p = r.pillBoxes().find((b) => b.key === sat("px")("Yahoo").key)!;
    r.clickAt((p.x0 + p.x1) / 2, (p.y0 + p.y1) / 2);
    expect(clicked).toEqual([sat("px")("Yahoo").key]);
  });
});
