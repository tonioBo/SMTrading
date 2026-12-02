/** The TV «Fiume dei flussi»: the portal's river renderer full screen, with large
 * counters, no controls, no diary and no mini chart (Matteo 02/12: the room goes to the
 * river and its «Fonti» band at the bottom). One read every 3 s brings map, widths, health and the
 * new events (`after=<cursor>`). */
import { useEffect, useRef } from "react";
import type { TvFlowData } from "@/api/tvTypes";
import { RiverCanvas } from "@/components/flow/RiverCanvas";
import { num } from "@/components/flow/styles";
import { Waiting } from "@/tv/screens";
import { usePoll } from "@/tv/usePoll";

export const FLOW_TV_MS = 3_000;
/** the summary the display route reads (GET /api/flow/summary?window=5) */
const WINDOW_MIN = 5;

/** a cheap identity of the map: setMap only when nodes or links change */
const mapSig = (d: TvFlowData) => `${d.map.nodes.map((n) => n.key).join(",")}|${d.map.links.map((l) => l.join(">")).join(",")}`;

function Counter({ value, label }: { value: string; label: string }) {
  return (
    <div className="text-[1.05em] text-[#a9b5dc]">
      <b className="num block text-[2.4em] font-semibold leading-none text-white">{value}</b>
      {label}
    </div>
  );
}

export function FlowScreen() {
  const riverRef = useRef<HTMLCanvasElement>(null);
  const timelineRef = useRef<HTMLCanvasElement>(null);
  const river = useRef<RiverCanvas | null>(null);
  const sig = useRef("");

  useEffect(() => {
    const r = new RiverCanvas(riverRef.current!, timelineRef.current!, { tv: true }); // larger connector names
    river.current = r;
    r.setWindow(WINDOW_MIN);
    return () => {
      r.destroy();
      river.current = null;
    };
  }, []);

  const { data, failed } = usePoll<TvFlowData>(
    (prev) => (prev ? `/api/tv-display/flow?after=${encodeURIComponent(prev.cursor)}` : "/api/tv-display/flow"),
    FLOW_TV_MS,
    (d) => {
      const r = river.current;
      if (!r) return;
      const s = mapSig(d);
      if (s !== sig.current) {
        sig.current = s;
        r.setMap(d.map);
      }
      r.setSummary(d.summary);
      r.setHealth(d.health.nodes);
      r.push(d.events, d.now);
    },
  );

  const head = data?.summary.head;
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-[0.8em]">
      <div role="group" aria-label="Contatori" className="flex gap-[3em]">
        <Counter value={head ? num(head.calls_per_min) : "—"} label="chiamate al minuto" />
        <Counter value={head ? String(head.orders_today) : "—"} label="ordini oggi" />
        <Counter value={head ? String(head.errors_window) : "—"} label={`errori in ${WINDOW_MIN} min`} />
        <Counter value={head?.mcp_latency_ms != null ? `${num(head.mcp_latency_ms, 0)} ms` : "—"} label="tempo medio" />
      </div>
      <div className="relative min-h-0 flex-1">
        <canvas ref={riverRef} role="img" aria-label="Fiume dei flussi" className="absolute left-0 top-0" />
        {!data && (
          <div className="absolute inset-0 flex">
            <Waiting failed={failed} />
          </div>
        )}
      </div>
      {/* the renderer needs a timeline canvas: kept, never shown on the TV */}
      <div className="relative h-0 overflow-hidden" aria-hidden>
        <canvas ref={timelineRef} className="absolute left-0 top-0" />
      </div>
    </div>
  );
}
