import { useState } from "react";
import { useIsAdmin } from "@/api/hooks/auth";
import { useLiberaTesto, useTestiTrattenuti } from "@/api/hooks/marketsV2";
import type { TestoTrattenuto } from "@/api/marketsV2Types";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { Button } from "@/components/ui/button";
import { errorMessage } from "@/lib/errors";
import { formatDateTime } from "@/lib/format";

const quando = (ts: string) => formatDateTime(ts).slice(0, 16);

function stato(t: TestoTrattenuto): string | null {
  if (t.liberato_at) return `Liberato il ${quando(t.liberato_at)} da ${t.liberato_da ?? "?"}: gli agenti lo leggono`;
  if (t.trattenuto === false) return "Solo segnalato dal modello locale: gli agenti lo leggono";
  return null;
}

/** «Non è un inganno», for an admin: that text, as shown here, goes back to the agents. */
function Libera({ t }: { t: TestoTrattenuto }) {
  const [open, setOpen] = useState(false);
  const isAdmin = useIsAdmin();
  const libera = useLiberaTesto();
  if (!isAdmin || t.liberato_at || !t.versione) return null;
  const nome = t.titolo ?? t.estratto ?? "testo";
  return (
    <>
      <Button size="sm" variant="outline" className="mt-1" aria-label={`Non è un inganno: ${nome}`} onClick={() => setOpen(true)}>
        Non è un inganno
      </Button>
      <ConfirmDialog
        open={open}
        onOpenChange={(v) => {
          setOpen(v);
          if (!v) libera.reset();
        }}
        title="Liberare questo testo?"
        description="Gli agenti leggeranno il testo qui sotto, così com'è. Un testo diverso con lo stesso titolo resta controllato."
        confirmLabel="Fai leggere agli agenti"
        pending={libera.isPending}
        error={libera.error ? errorMessage(libera.error) : null}
        onConfirm={() => libera.mutate({ id: t.id, versione: t.versione }, { onSuccess: () => setOpen(false) })}
      >
        <p className="max-h-60 overflow-y-auto whitespace-pre-wrap break-words text-sm">{[t.titolo, t.estratto !== t.titolo && t.estratto].filter(Boolean).join("\n")}</p>
      </ConfirmDialog>
    </>
  );
}

/** The texts withheld from the agents in the last days: closed, absent when there is none. */
export function TestiTrattenuti() {
  const d = useTestiTrattenuti().data;
  if (!d || d.items.length === 0) return null;
  return (
    <details className="rounded-lg border border-border px-3 py-2 text-sm">
      <summary className="cursor-pointer text-muted">Testi trattenuti agli agenti ({d.items.length})</summary>
      <p className="mt-2 text-xs text-muted">
        Ultimi {d.giorni} giorni: testi che sembrano dare ordini a un'intelligenza artificiale. Gli agenti sanno che esistono ma non li leggono.
        {!d.attiva && " La protezione ora è spenta."}
      </p>
      <ul className="mt-2 space-y-2" aria-label="Testi trattenuti agli agenti">
        {d.items.map((t) => (
          <li key={t.id}>
            <span className="block break-words font-medium">{t.titolo ?? t.estratto}</span>
            {t.titolo && t.estratto && t.estratto !== t.titolo && (
              <span className="block max-h-40 overflow-y-auto whitespace-pre-wrap break-words text-muted">{t.estratto}</span>
            )}
            <span className="block text-xs text-muted">
              {[quando(t.trovato_at), t.fonte, t.simboli.join(", "), t.motivi.join(", "),
                t.volte > 0 ? `trattenuto ${t.volte} ${t.volte === 1 ? "volta" : "volte"}` : null].filter(Boolean).join(" · ")}
            </span>
            {stato(t) && <span className="block text-xs">{stato(t)}</span>}
            <Libera t={t} />
          </li>
        ))}
      </ul>
    </details>
  );
}
