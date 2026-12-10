/** The TV «Fiume dei flussi»: the portal's river renderer full screen, with large
 * counters, no controls, no diary and no mini chart (Matteo 02/12: the room goes to the
 * river and its «Fonti» band at the bottom). Its flows are the portal page's (Matteo 04/12,
 * `flow.live` on the server): the same map with the agent ↔ agent links, the summary of
 * the page's default window (1 min) with the exchanges between agents, the database's
 * events with the Paperclip runs and exchanges between agents, health and agents' rings.
 * One read every 2 s (the page's events poll) brings all of it (`after=<cursor>`).
 * `onFlow`: each comet as it starts (the page's soft flow tick, tv/sounds); only while this
 * screen is shown (off the rotation it unmounts). */
import { useEffect, useRef } from "react";
import type { FlowEvent } from "@/api/types";
import type { TvFlowData } from "@/api/tvTypes";
import { agentStatesOf, RiverCanvas } from "@/components/flow/RiverCanvas";
import { num } from "@/components/flow/styles";
import { Waiting } from "@/tv/screens";
import { usePoll } from "@/tv/usePoll";

export const FLOW_TV_MS = 2_000;
/** the portal page's default window (its first button, «1 min») */
export const WINDOW_MIN = 1;
const BASE = `/api/tv-display/flow?window=${WINDOW_MIN}`;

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

export function FlowScreen({ onFlow }: { onFlow?: (ev: FlowEvent) => void } = {}) {
  const riverRef = useRef<HTMLCanvasElement>(null);
  const flowCb = useRef(onFlow);
  flowCb.current = onFlow;
  const timelineRef = useRef<HTMLCanvasElement>(null);
  const river = useRef<RiverCanvas | null>(null);
  const sig = useRef("");

  useEffect(() => {
    // larger connector names, the light renderer (20 frames a second, no high-density
    // pixels, 80 comets at once); off the rotation the screen unmounts: no frame at all
    const r = new RiverCanvas(riverRef.current!, timelineRef.current!, { tv: true });
    river.current = r;
    r.setWindow(WINDOW_MIN);
    r.onComet((ev) => flowCb.current?.(ev));
    return () => {
      r.destroy();
      river.current = null;
    };
  }, []);

  const { data, failed } = usePoll<TvFlowData>(
    (prev) => (prev ? `${BASE}&after=${encodeURIComponent(prev.cursor)}` : BASE),
    FLOW_TV_MS,
    (d) => {
      const r = river.current;
      if (!r) return;
      const s = mapSig(d);
      if (s !== sig.current) {
        sig.current = s;
        r.setMap(d.map);
      }
      if (d.window) r.setWindow(d.window);
      r.setSummary(d.summary);
      r.setHealth(d.health.nodes);
      r.setAgentStates(d.agents?.available ? agentStatesOf(Object.entries(d.agents.states).map(([key, status]) => ({ key, status }))) : {});
      r.push(d.events, d.now);
    },
  );

  const head = data?.summary.head;
  const win = data?.window ?? WINDOW_MIN;
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-[0.8em]">
      <div role="group" aria-label="Contatori" className="flex gap-[3em]">
        <Counter value={head ? num(head.calls_per_min) : "—"} label="chiamate al minuto" />
        <Counter value={head ? String(head.orders_today) : "—"} label="ordini oggi" />
        <Counter value={head ? String(head.errors_window) : "—"} label={`errori in ${win} min`} />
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
