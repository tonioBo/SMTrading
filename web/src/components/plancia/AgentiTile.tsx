import { Link } from "react-router-dom";
import { Users } from "lucide-react";
import { useIsAdmin } from "@/api/hooks/auth";
import { useAgents } from "@/api/hooks/agents";
import { useFlowAgents, useFlowHealth } from "@/api/hooks/flow";
import { useLabIstantanea } from "@/api/hooks/labIstantanea";
import type { FlowHealthState } from "@/api/types";
import { formatClock } from "@/lib/format";
import { formatDay } from "@/lib/goals";
import { cn } from "@/lib/utils";
import { Quiet, Tile, TileBadge } from "./Tile";

const RUNNING = new Set(["running", "active"]);


function Dot({ tone }: { tone: "ok" | "warn" | "danger" | "neutral" }) {
  return (
    <span
      aria-hidden
      className={cn("h-2 w-2 shrink-0 rounded-full", tone === "ok" ? "bg-gain" : tone === "warn" ? "bg-warn" : tone === "danger" ? "bg-loss" : "bg-muted")}
    />
  );
}

function AgentRow({ name, tone, text }: { name: string; tone: "ok" | "warn" | "danger" | "neutral"; text: string }) {
  return (
    <li className="flex flex-wrap items-center justify-between gap-x-3 gap-y-0.5 border-t border-border py-1.5 text-sm">
      <span className="flex items-center gap-2">
        <Dot tone={tone} />
        {name}
      </span>
      <span className="text-right text-xs text-muted">{text}</span>
    </li>
  );
}

/** Admin: the agents as Paperclip runs them (state, last impulse). */
function PaperclipAgents() {
  const { data, isError } = useFlowAgents();
  if (isError) return <Quiet error>Agenti non disponibili</Quiet>;
  if (!data) return <Quiet>Caricamento…</Quiet>;
  if (!data.available) return <Quiet>{data.note ?? "Paperclip non risponde"}</Quiet>;
  return (
    <ul aria-label="Agenti">
      {data.agents.map((a) => {
        const run = a.runs[0];
        const tone = a.status && RUNNING.has(a.status) ? "ok" : a.status === "error" ? "danger" : a.status === "paused" ? "warn" : "neutral";
        const last = run ? `${run.reason_it} · ${formatClock(run.ts)}` : "nessun avvio recente";
        return <AgentRow key={a.key} name={a.name} tone={tone} text={`${a.status_it ?? "stato sconosciuto"} · ${last}`} />;
      })}
    </ul>
  );
}

/** A «Sola lettura» user: the agents as SMTrading knows them (active, last seen). */
function PortalAgents() {
  const { data, isError } = useAgents();
  if (isError) return <Quiet error>Agenti non disponibili</Quiet>;
  if (!data) return <Quiet>Caricamento…</Quiet>;
  if (data.length === 0) return <Quiet>Nessun agente</Quiet>;
  return (
    <ul aria-label="Agenti">
      {data.map((a) => (
        <AgentRow
          key={a.id}
          name={a.name}
          tone={a.active ? "ok" : "neutral"}
          text={`${a.active ? "attivo" : "disattivato"} · ${a.last_seen_at ? `visto ${formatClock(a.last_seen_at)}` : "mai visto"}`}
        />
      ))}
    </ul>
  );
}

const NG_TONE: Record<FlowHealthState, "ok" | "warn" | "danger" | "neutral"> = { ok: "ok", attenzione: "warn", errore: "danger", sconosciuto: "neutral" };

/** Sestante (admin): its state as the Fiume reads it, and what the lab's nightly snapshot got from it. */
function Sestante() {
  const ng = useFlowHealth().data?.nodes.ng;
  const snap = useLabIstantanea().data;
  return (
    <div className="space-y-1 rounded-md bg-bg p-3 text-sm">
      <p className="flex items-center gap-2 text-xs text-muted">
        <Dot tone={ng ? NG_TONE[ng.state] : "neutral"} />
        Sestante
      </p>
      <p>{ng ? ng.reason : "stato non ancora letto"}</p>
      {snap && (
        <p className="text-xs text-muted">
          {snap.sestante_on && snap.sestante.giorno
            ? `Istantanea del Laboratorio (${formatDay(snap.sestante.giorno).slice(0, 5)}): ${snap.sestante.ok} risposte, ${snap.sestante.errori} errori`
            : "Istantanea notturna del Laboratorio: passo Sestante spento"}
        </p>
      )}
      <Link to="/sestante" className="text-xs text-accent hover:underline">
        Apri Sestante
      </Link>
    </div>
  );
}

/** «Agenti e Sestante». Sestante and Paperclip's view are admin only, as their pages. */
export function AgentiTile() {
  const admin = useIsAdmin();
  return (
    <Tile
      title={admin ? "Agenti e Sestante" : "Agenti"}
      icon={Users}
      badge={admin ? <TileBadge>Paperclip</TileBadge> : undefined}
      to="/agenti"
      linkText="Apri Agenti"
    >
      {admin ? <PaperclipAgents /> : <PortalAgents />}
      {admin && <Sestante />}
    </Tile>
  );
}
