/**
 * «Raccolta per il Sestante» (the «Sestante» page, admin only): the switch, the kinds of data forwarded, the excluded
 * providers and the status of the sending (continuous, in parts). Only data SMTrading already fetches is forwarded: nothing is fetched
 * for Sestante and agents and orders do not change.
 */
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { ApiError } from "@/api/client";
import { useRaccolta, useRaccoltaStatus, useSaveRaccolta } from "@/api/hooks/neurographRaccolta";
import { TagInput } from "@/components/TagInput";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Switch } from "@/components/ui/switch";
import { formatBytes, formatDateTime } from "@/lib/format";

const CAPACITA_LABEL: Record<string, string> = {
  bars: "barre (orarie, giornaliere…)",
  bars1m: "barre al minuto (le manda già barre1m)",
  news: "notizie",
  fundamentals: "fondamentali",
  calendar: "calendario (utili, dividendi)",
  fx: "cambi",
  quote: "quote estese (pre e post mercato)",
  search: "ricerche di strumenti",
  screener: "screener",
  fonti: "fonti macro (BCE, FRED, ForexFactory, SEC)",
};

const SCARTO_LABEL: Record<string, string> = {
  coda_piena: "coda piena (troppe copie in attesa)",
  stream_pieno: "arretrato pieno (il Sestante non riceve da ore)",
  errori: "errori di Redis",
};

export function NeurographRaccolta() {
  const setting = useRaccolta();
  const status = useRaccoltaStatus();
  const save = useSaveRaccolta();
  const [caps, setCaps] = useState<string[]>([]);
  const [excluded, setExcluded] = useState<string[]>([]);

  useEffect(() => {
    if (setting.data) {
      setCaps(setting.data.capacita);
      setExcluded(setting.data.fornitori_esclusi);
    }
  }, [setting.data]);

  const s = setting.data;
  if (!s) return null;
  const dirty = caps.join() !== s.capacita.join() || excluded.join() !== s.fornitori_esclusi.join();
  const put = (body: Parameters<typeof save.mutate>[0], ok: string) =>
    save.mutate(body, {
      onSuccess: () => toast.success(ok),
      onError: (e) => toast.error(e instanceof ApiError ? e.message : "Salvataggio non riuscito"),
    });
  const st = status.data;
  const last = st?.ultimo_invio;
  const scarti = Object.entries(st?.scartati ?? {}).filter(([, n]) => n > 0);

  return (
    <Card data-testid="raccolta">
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center justify-between gap-2">
          Raccolta per il Sestante
          <label className="flex items-center gap-2 text-sm font-normal">
            <Switch
              checked={s.on}
              disabled={save.isPending}
              onCheckedChange={(on) => put({ on }, on ? "Raccolta accesa" : "Raccolta spenta")}
              aria-label="Raccolta per il Sestante"
            />
            {s.on ? "accesa" : "spenta"}
          </label>
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-4 text-sm">
        <p className="max-w-3xl text-muted">
          Una copia dei dati di mercato che SMTrading scarica già dai suoi connettori (solo le risposte nuove, non quelle
          dalla cache) va al Sestante ogni cinque minuti, a pezzi, per le sue ricerche. Si manda tutto, senza limiti di quantità. Non si scarica niente in più e
          agenti e ordini non cambiano. Restano fuori le quote in tempo reale, i flussi in streaming e le chiamate della
          pagina Mercati.
        </p>
        {!s.chiave && (
          <p className="text-warn" role="status">Manca la chiave di invio al Sestante: la raccolta resta ferma anche se accesa.</p>
        )}
        <fieldset className="space-y-2">
          <legend className="text-xs font-medium uppercase tracking-wide text-muted">Dati da mandare</legend>
          <div className="grid grid-cols-1 gap-1 sm:grid-cols-2 lg:grid-cols-3">
            {s.capacita_ammesse.map((c) => (
              <label key={c} className="flex items-center gap-2">
                <input
                  type="checkbox"
                  className="h-4 w-4 accent-[rgb(var(--accent))]"
                  checked={caps.includes(c)}
                  onChange={(e) => setCaps(e.target.checked ? s.capacita_ammesse.filter((x) => x === c || caps.includes(x)) : caps.filter((x) => x !== c))}
                />
                {CAPACITA_LABEL[c] ?? c}
              </label>
            ))}
          </div>
        </fieldset>
        <div className="max-w-xl space-y-1">
          <label htmlFor="raccolta-esclusi" className="text-xs font-medium uppercase tracking-wide text-muted">Fornitori esclusi</label>
          <TagInput id="raccolta-esclusi" value={excluded} onChange={(v) => setExcluded(v.map((x) => x.trim().toLowerCase()).filter(Boolean))} placeholder="es. yahoo" aria-label="Fornitori esclusi" />
        </div>
        <Button type="button" size="sm" disabled={!dirty || save.isPending} onClick={() => put({ capacita: caps, fornitori_esclusi: excluded }, "Raccolta salvata")}>
          Salva
        </Button>
        {st && (
          <div className="space-y-1 border-t border-border pt-3 text-xs text-muted" data-testid="raccolta-stato">
            <p>
              In attesa di invio: <span className="num text-fg">{st.righe_in_attesa.toLocaleString("it-IT")}</span> righe
              {st.byte_max != null && (
                <>
                  , <span className="num text-fg">{formatBytes(st.byte_in_attesa ?? 0)}</span> su {formatBytes(st.byte_max)} al massimo
                </>
              )}
              {st.piu_vecchia && <> (la più vecchia del {formatDateTime(st.piu_vecchia)})</>}
            </p>
            <p>
              Inviati oggi: <span className="num text-fg">{formatBytes(st.byte_inviati_oggi)}</span> in {st.parti_oggi.toLocaleString("it-IT")}{" "}
              {st.parti_oggi === 1 ? "pezzo" : "pezzi"}
            </p>
            {scarti.length > 0 && <p>Non tenute: {scarti.map(([k, n]) => `${SCARTO_LABEL[k] ?? k} ${n.toLocaleString("it-IT")}`).join(" · ")}</p>}
            <p>
              Ultimo invio:{" "}
              {last
                ? `${last.giorno.split("-").reverse().join("/")} pezzo ${last.parte} · ${last.esito === "confirmed" ? "confermato" : `non riuscito (${last.http ?? "nessuna risposta"}: ${last.messaggio})`} · ${last.righe.toLocaleString("it-IT")} righe, ${formatBytes(last.byte)} · ${formatDateTime(last.at)}`
                : "nessuno"}
            </p>
          </div>
        )}
      </CardContent>
    </Card>
  );
}
