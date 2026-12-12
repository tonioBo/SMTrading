import { Cpu, Fan, MonitorCog, Thermometer } from "lucide-react";
import { Link } from "react-router-dom";
import { useGpuAdesso } from "@/api/hooks/gpu";
import { useSensoriPc } from "@/api/hooks/sensori";
import { pcStrip, type StripItem } from "@/lib/plancia";
import { cn } from "@/lib/utils";

const ICON = { cpu: Cpu, gpu: Thermometer, ventole: Fan, modello: MonitorCog } as const;

const VALUE_TONE: Record<StripItem["tone"], string> = { ok: "text-fg", info: "text-fg", neutral: "text-fg", warn: "text-warn", danger: "text-loss" };

/** The PC's state under the title: CPU and GPU temperature, the fans, the local model reachable; each links to its
 * page («Sensori del PC», the model's to «Elaborazioni GPU» for an admin). */
export function PcStrip({ admin }: { admin: boolean }) {
  const sensors = useSensoriPc().data;
  const model = useGpuAdesso().data?.modello.stato;
  const items = pcStrip(sensors, model);
  return (
    <ul aria-label="Stato del PC" className="flex flex-wrap gap-2">
      {items.map((item) => {
        const Icon = ICON[item.key];
        const to = item.key === "modello" && admin ? "/elaborazioni-gpu" : "/sensori-pc";
        return (
          <li key={item.key}>
            <Link
              to={to}
              className="flex min-h-[32px] items-center gap-1.5 rounded-md border border-border px-2.5 py-1 text-sm text-muted hover:bg-card"
            >
              {item.key === "modello" ? (
                <span aria-hidden className={cn("h-2 w-2 rounded-full", item.tone === "ok" ? "bg-gain" : item.tone === "danger" ? "bg-loss" : "bg-muted")} />
              ) : (
                <Icon className="h-3.5 w-3.5" aria-hidden />
              )}
              {item.label}
              <strong className={cn("num font-medium", VALUE_TONE[item.tone])}>{item.value}</strong>
            </Link>
          </li>
        );
      })}
    </ul>
  );
}
