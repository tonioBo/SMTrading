/**
 * «Consumo dell'abbonamento» on /sperimentatore: the subscription's weekly and 5-hour usage, the two thresholds over
 * which the guard stops the Sperimentatore's nightly research (editable by an admin, 30–100 weekly, 50–100 for the 5
 * hours; read only for a viewer) and the guard's state. The guard runs on the host every 20 minutes (`lab.guard` on the server); the daytime runs and the trading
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
      if (g.paused_for === "five_hour")
        return {
          text:
            `in pausa per le 5 ore${g.five_hour_resets_at ? ` fino alle ${formatClock(g.five_hour_resets_at)}` : ""}` +
            `${g.since ? ` (dal ${when(g.since)})` : ""}; riprende da sola dopo l'azzeramento delle 5 ore se sotto la soglia`,
          tone: "text-warn",
        };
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

interface EditorProps {
  field: "threshold" | "five_hour_threshold";
  /** «Settimana» | «5 ore» */
  label: string;
  current: number;
  min: number;
  max: number;
  ariaLabel: string;
  button: string;
}

function ThresholdEditor({ field, label, current, min, max, ariaLabel, button }: EditorProps) {
  const save = useSaveLabGuardThreshold();
  const [value, setValue] = useState(String(current));
  useEffect(() => setValue(String(current)), [current]);
  const n = Number(value);
  const valid = /^\d+$/.test(value.trim()) && n >= min && n <= max;
  const submit = () =>
    save.mutate({ [field]: n }, {
      onSuccess: () => toast.success(`Soglia salvata (${label.toLowerCase()}): si ferma oltre il ${n}%`),
      onError: (e) => toast.error(e instanceof ApiError ? e.message : "Salvataggio non riuscito"),
    });
  return (
    <form
      className="flex flex-wrap items-center gap-2"
      onSubmit={(e) => {
        e.preventDefault();
        if (valid && n !== current) submit();
      }}
    >
      <label className="flex items-center gap-2">
        <span>{`${label}: si ferma oltre il`}</span>
        <Input
          type="number"
          inputMode="numeric"
          min={min}
          max={max}
          step={1}
          value={value}
          onChange={(e) => setValue(e.target.value)}
          aria-label={ariaLabel}
          aria-invalid={!valid}
          className="h-8 w-20 num"
        />
        <span>%</span>
      </label>
      <Button type="submit" size="sm" disabled={!valid || n === current || save.isPending}>
        {button}
      </Button>
      {!valid && (
        <span role="alert" className="text-xs text-loss">
          {`un numero intero da ${min} a ${max}`}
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
          {g.five_hour_pct != null && (
            <span className="text-muted">
              {` · 5 ore ${pct(g.five_hour_pct)}${g.five_hour_resets_at ? ` (si azzera alle ${formatClock(g.five_hour_resets_at)})` : ""}`}
            </span>
          )}
        </span>
        {g.data_age_min != null ? (
          <span className={cn("text-xs", g.data_old ? "text-warn" : "text-muted")}>
            {`dato di ${ageText(g.data_age_min)} fa${g.data_old ? " (vecchio: più di 30 min)" : ""}`}
          </span>
        ) : (
          g.week_pct != null && <span className="text-xs text-warn">età del dato sconosciuta</span>
        )}
      </div>
      {isAdmin ? (
        <>
          <ThresholdEditor
            field="threshold"
            label="Settimana"
            current={g.threshold}
            min={g.threshold_min}
            max={g.threshold_max}
            ariaLabel="Soglia di consumo settimanale (%)"
            button="Salva soglia"
          />
          <ThresholdEditor
            field="five_hour_threshold"
            label="5 ore"
            current={g.five_hour_threshold}
            min={g.five_hour_threshold_min}
            max={g.five_hour_threshold_max}
            ariaLabel="Soglia di consumo delle 5 ore (%)"
            button="Salva soglia delle 5 ore"
          />
        </>
      ) : (
        <>
          <p>{`Settimana: si ferma oltre il ${g.threshold}%`}</p>
          <p>{`5 ore: si ferma oltre il ${g.five_hour_threshold}%`}</p>
        </>
      )}
      <p className={st.tone}>{st.text}</p>
      {g.stale && g.checked_at && <p className="text-xs text-warn">{`la guardia non controlla dal ${when(g.checked_at)}`}</p>}
      <p className="text-xs text-muted">
        Oltre la soglia del consumo settimanale o di quella delle 5 ore si ferma solo la ricerca notturna dello Sperimentatore; i giri di giornata e gli
        agenti di trading continuano. Controllo ogni 20 minuti.
      </p>
    </section>
  );
}
