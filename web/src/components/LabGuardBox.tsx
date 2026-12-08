/**
 * «Consumo dell'abbonamento» on /sperimentatore: the subscription's weekly usage, the threshold over which the guard
 * stops the Sperimentatore's nightly research (editable by an admin, 30–100; read only for a viewer) and the guard's
 * state. The guard runs on the host every 20 minutes (`lab.guard` on the server); the daytime runs and the trading
 * agents are never stopped by it.
 */
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { useIsAdmin } from "@/api/hooks/auth";
import { useSaveLabGuardThreshold } from "@/api/hooks/lab";
import { ApiError } from "@/api/client";
import type { LabGuard } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { formatClock } from "@/lib/format";
import { cn } from "@/lib/utils";

/** "dd/MM HH:mm" (Europe/Rome), the day always shown. */
const when = (iso: string) => formatClock(iso, new Date(0));
const pct = (n: number | null) => (n == null ? "—" : `${Math.round(n)}%`);

function ageText(min: number): string {
  if (min < 60) return `${Math.max(0, min)} min`;
  const h = Math.floor(min / 60);
  const m = min % 60;
  return m ? `${h} h ${m} min` : `${h} h`;
}

function stateText(g: LabGuard): { text: string; tone?: string } {
  switch (g.state) {
    case "attiva":
      return { text: "ricerca attiva" };
    case "pausa":
      return {
        text:
          `in pausa per consumo${g.since ? ` dal ${when(g.since)}` : ""}; riprende da sola` +
          `${g.week_resets_at ? ` dopo l'azzeramento della settimana (${when(g.week_resets_at)})` : ""} o sotto la soglia`,
        tone: "text-warn",
      };
    case "spenta":
      return { text: "ricerca spenta a mano (non dalla guardia)", tone: "text-warn" };
    default:
      return { text: "la guardia non ha ancora riferito", tone: "text-muted" };
  }
}

function ThresholdEditor({ g }: { g: LabGuard }) {
  const save = useSaveLabGuardThreshold();
  const [value, setValue] = useState(String(g.threshold));
  useEffect(() => setValue(String(g.threshold)), [g.threshold]);
  const n = Number(value);
  const valid = /^\d+$/.test(value.trim()) && n >= g.threshold_min && n <= g.threshold_max;
  const submit = () =>
    save.mutate(n, {
      onSuccess: () => toast.success(`Soglia salvata: si ferma oltre il ${n}%`),
      onError: (e) => toast.error(e instanceof ApiError ? e.message : "Salvataggio non riuscito"),
    });
  return (
    <form
      className="flex flex-wrap items-center gap-2"
      onSubmit={(e) => {
        e.preventDefault();
        if (valid && n !== g.threshold) submit();
      }}
    >
      <label className="flex items-center gap-2">
        <span>Si ferma oltre il</span>
        <Input
          type="number"
          inputMode="numeric"
          min={g.threshold_min}
          max={g.threshold_max}
          step={1}
          value={value}
          onChange={(e) => setValue(e.target.value)}
          aria-label="Soglia di consumo settimanale (%)"
          aria-invalid={!valid}
          className="h-8 w-20 num"
        />
        <span>%</span>
      </label>
      <Button type="submit" size="sm" disabled={!valid || n === g.threshold || save.isPending}>
        Salva soglia
      </Button>
      {!valid && (
        <span role="alert" className="text-xs text-loss">
          {`un numero intero da ${g.threshold_min} a ${g.threshold_max}`}
        </span>
      )}
    </form>
  );
}

export function LabGuardBox({ guard: g }: { guard: LabGuard }) {
  const isAdmin = useIsAdmin();
  const st = stateText(g);
  return (
    <section role="group" aria-label="Consumo dell'abbonamento" className="space-y-2 rounded-md border border-border p-3 text-sm">
      <h3 className="font-semibold">Consumo dell'abbonamento</h3>
      <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
        <span>
          Settimana <span className="num font-semibold">{pct(g.week_pct)}</span>
          {g.five_hour_pct != null && <span className="text-muted">{` · 5 ore ${pct(g.five_hour_pct)}`}</span>}
        </span>
        {g.data_age_min != null ? (
          <span className={cn("text-xs", g.data_old ? "text-warn" : "text-muted")}>
            {`dato di ${ageText(g.data_age_min)} fa${g.data_old ? " (vecchio: più di 30 min)" : ""}`}
          </span>
        ) : (
          g.week_pct != null && <span className="text-xs text-warn">età del dato sconosciuta</span>
        )}
      </div>
      {isAdmin ? <ThresholdEditor g={g} /> : <p>{`Si ferma oltre il ${g.threshold}%`}</p>}
      <p className={st.tone}>{st.text}</p>
      {g.stale && g.checked_at && <p className="text-xs text-warn">{`la guardia non controlla dal ${when(g.checked_at)}`}</p>}
      <p className="text-xs text-muted">
        Oltre la soglia del consumo settimanale si ferma solo la ricerca notturna dello Sperimentatore; i giri di giornata e gli
        agenti di trading continuano. Controllo ogni 20 minuti.
      </p>
    </section>
  );
}
