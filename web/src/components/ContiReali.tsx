import { useState } from "react";
import { useContiReali } from "@/api/hooks/contiReali";
import type { ConsensoReale } from "@/api/types";
import { AdminOnly } from "@/components/AdminOnly";
import { AmountPreview } from "@/components/AmountPreview";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { FormField } from "@/components/FormField";
import { LiveTotpDialog } from "@/components/LiveTotpDialog";
import { StatusBadge } from "@/components/StatusBadge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { normalizeAmount } from "@/lib/decimal";
import { errorField, errorMessage } from "@/lib/errors";
import { formatDateTime, formatMoney } from "@/lib/format";

interface Props {
  refName: string;
  nome: string;
  consenso: ConsensoReale | null | undefined;
  /** Something to know before the yes, also shown in its dialog. */
  note?: string;
}

/** The yes, or a new amount: always the amount, written each time, and the TOTP. */
function SiDialog({ refName, nome, cambia, note, si, onClose }: Omit<Props, "consenso"> & { cambia: boolean; si: ReturnType<typeof useContiReali>["si"]; onClose: () => void }) {
  const [importo, setImporto] = useState("");
  const value = normalizeAmount(importo);
  const valid = value != null && Number(value) > 0;
  const onAmount = errorField(si.error) === "importo_eur";
  return (
    <LiveTotpDialog
      title={cambia ? `Cambia l'importo massimo di ${refName}` : `Ammetti ${refName} sui conti reali`}
      description={
        cambia
          ? `${nome}. Il nuovo importo vale dal prossimo ordine; le posizioni già aperte restano.`
          : `${nome}. Da adesso gli agenti possono comprare con soldi veri seguendo questa strategia, fino all'importo che scrivi e dentro tutti gli altri limiti. Puoi revocare quando vuoi.`
      }
      confirmLabel={cambia ? "Cambia importo" : "Ammetti sui conti reali"}
      pending={si.isPending}
      confirmDisabled={!valid}
      error={onAmount ? null : si.error}
      onClose={onClose}
      onConfirm={(totp) => value != null && si.mutate({ totp, importo_eur: value }, { onSuccess: onClose })}
    >
      {note && <p className="text-sm text-warn">{note}</p>}
      <FormField
        label="Importo massimo per questa strategia sui conti reali (€)"
        error={onAmount ? errorMessage(si.error) : null}
        hint={<AmountPreview input={importo} currency="EUR" />}
      >
        <Input inputMode="decimal" autoComplete="off" value={importo} onChange={(e) => setImporto(e.target.value)} />
      </FormField>
      <p className="text-xs text-muted">Conta tutto insieme, su tutti i conti reali: posizioni aperte, acquisti in attesa e il nuovo ordine.</p>
    </LiveTotpDialog>
  );
}

/** A RIC-n or LAB-n strategy and the real accounts: the owner's answer as a badge and, for an admin, his yes (amount
 * and TOTP), his no and the revoke. Nothing when the strategy did not ask. */
export function ContiReali({ refName, nome, consenso, note }: Props) {
  const { si, no } = useContiReali(refName);
  const [open, setOpen] = useState<"si" | "no" | null>(null);
  if (!consenso) return null;
  const { stato, si_possibile } = consenso;
  const importo = consenso.importo_eur ? ` fino a ${formatMoney(consenso.importo_eur, "EUR")}` : "";
  const quando = consenso.deciso_at ? ` (${formatDateTime(consenso.deciso_at)})` : "";
  const start = (what: "si" | "no") => {
    si.reset();
    no.reset();
    setOpen(what);
  };
  const ammessa = stato === "si";
  return (
    <div role="group" aria-label={`Conti reali ${refName}`} className="flex flex-wrap items-center gap-2 py-1">
      {ammessa ? (
        <StatusBadge tone="ok">{`sui conti reali${importo}${quando}`}</StatusBadge>
      ) : stato === "no" ? (
        <StatusBadge tone="neutral">{`niente conti reali: hai detto no${quando}`}</StatusBadge>
      ) : si_possibile ? (
        <StatusBadge tone="warn">pronta · aspetta il tuo sì</StatusBadge>
      ) : (
        <StatusBadge tone="neutral">conti reali: non più pronta</StatusBadge>
      )}
      {!ammessa && consenso.motivo && <span className="text-xs text-muted">{consenso.motivo}</span>}
      <AdminOnly>
        {(si_possibile || ammessa) && (
          <Button type="button" size="sm" variant="outline" onClick={() => start("si")}>
            {ammessa ? "Cambia importo" : "Ammetti sui conti reali"}
          </Button>
        )}
        {stato !== "no" && (
          <Button type="button" size="sm" variant="outline" onClick={() => start("no")}>
            {ammessa ? "Revoca" : "No, non ammetterla"}
          </Button>
        )}
      </AdminOnly>
      {open === "si" && <SiDialog refName={refName} nome={nome} cambia={ammessa} note={note} si={si} onClose={() => setOpen(null)} />}
      {open === "no" && (
        <ConfirmDialog
          open
          onOpenChange={(o) => !o && setOpen(null)}
          title={ammessa ? `Togli ${refName} dai conti reali` : `Non ammettere ${refName} sui conti reali`}
          description={
            ammessa
              ? "Da subito niente nuovi acquisti con questa strategia sui conti reali. Le posizioni aperte e gli ordini già inviati restano: le vendite funzionano sempre. Sui portafogli di prova non cambia nulla."
              : "Continua solo sui portafogli di prova. Potrai cambiare idea più avanti."
          }
          confirmLabel={ammessa ? "Revoca" : "No, non ammetterla"}
          destructive={ammessa}
          pending={no.isPending}
          error={no.error ? errorMessage(no.error) : null}
          onConfirm={() => no.mutate(undefined, { onSuccess: () => setOpen(null) })}
        />
      )}
    </div>
  );
}
