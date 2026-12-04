/**
 * «Indirizzo di Sestante» (the «Sestante» page, admin only; nothing for a viewer): every connection detail of Sestante
 * (protocol, host, port, the four paths, the two timeouts, a switch per use) with the full URLs previewed, saved in the
 * portal so a change of address is made here. «Ripristina valori predefiniti» fills the form with today's values;
 * «Prova collegamento» tests the form's URLs (GET on mailbox and guide, HEAD on the others: nothing is sent). The
 * export key is never shown: it lives in the server configuration.
 */
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { ApiError } from "@/api/client";
import {
  previewUrls,
  useIndirizzoSestante,
  useProvaIndirizzoSestante,
  useSaveIndirizzoSestante,
  validaIndirizzo,
  type IndirizzoValori,
  type Uso,
} from "@/api/hooks/neurographIndirizzo";
import { FormField, selectClass } from "@/components/FormField";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";

const USI: { uso: Uso; nome: string; path: keyof IndirizzoValori; on: keyof IndirizzoValori | null }[] = [
  { uso: "serie", nome: "Strumenti degli agenti", path: "percorso_serie", on: "strumenti_on" },
  { uso: "dati", nome: "Invio notturno", path: "percorso_dati", on: "invio_on" },
  { uso: "posta", nome: "Posta", path: "percorso_posta", on: "posta_on" },
  { uso: "guida", nome: "Guida", path: "percorso_guida", on: null },
];

const SWITCHES: { key: "strumenti_on" | "invio_on" | "posta_on"; label: string }[] = [
  { key: "strumenti_on", label: "Strumenti degli agenti" },
  { key: "invio_on", label: "Invio notturno e raccolta" },
  { key: "posta_on", label: "Posta e guida" },
];

const same = (a: IndirizzoValori, b: IndirizzoValori) => JSON.stringify(a) === JSON.stringify(b);
const num = (s: string) => (s.trim() === "" ? Number.NaN : Number(s));

export function IndirizzoSestante() {
  const q = useIndirizzoSestante();
  const save = useSaveIndirizzoSestante();
  const prova = useProvaIndirizzoSestante();
  const [v, setV] = useState<IndirizzoValori | null>(null);

  useEffect(() => {
    if (q.data) setV(q.data.valori);
  }, [q.data]);

  const d = q.data;
  if (!d || !v) return null; // a viewer (403) sees nothing
  const err = validaIndirizzo(v);
  const valid = Object.keys(err).length === 0;
  const urls = previewUrls(v);
  const set = <K extends keyof IndirizzoValori>(k: K, x: IndirizzoValori[K]) => setV({ ...v, [k]: x });
  const text = (k: keyof IndirizzoValori) => ({
    value: String(v[k]),
    onChange: (e: React.ChangeEvent<HTMLInputElement>) => set(k, e.target.value as never),
  });
  const number = (k: "porta" | "timeout_strumenti_s" | "timeout_posta_s") => ({
    type: "number",
    value: Number.isNaN(v[k]) ? "" : String(v[k]),
    onChange: (e: React.ChangeEvent<HTMLInputElement>) => set(k, num(e.target.value)),
  });
  const onSave = () =>
    save.mutate(v, {
      onSuccess: () => toast.success("Indirizzo di Sestante salvato"),
      onError: (e) => toast.error(e instanceof ApiError ? e.message : "Salvataggio non riuscito"),
    });
  const onProva = () =>
    prova.mutate(v, { onError: (e) => toast.error(e instanceof ApiError ? e.message : "Prova non riuscita") });

  return (
    <Card data-testid="indirizzo-sestante">
      <CardHeader>
        <CardTitle>Indirizzo di Sestante</CardTitle>
      </CardHeader>
      <CardContent className="space-y-4 text-sm">
        <p className="max-w-3xl text-muted">
          Dove SMTrading trova il Sestante: se cambiano indirizzo, porta o percorsi si correggono qui, senza toccare la
          configurazione del server. Vale subito per il portale e entro un minuto per agenti e invii.{" "}
          {d.origine === "server"
            ? "Ora si usano i valori della configurazione del server: niente cambia finché non si salva."
            : "Ora si usano i valori salvati qui."}
        </p>
        <div className="grid gap-3 sm:grid-cols-[8rem_1fr_8rem]">
          <FormField label="Protocollo">
            <select className={selectClass} value={v.schema} onChange={(e) => set("schema", e.target.value as "http" | "https")}>
              <option value="http">http</option>
              <option value="https">https</option>
            </select>
          </FormField>
          <FormField label="Host" error={err.host}>
            <Input {...text("host")} placeholder="192.168.4.4" />
          </FormField>
          <FormField label="Porta" error={err.porta}>
            <Input {...number("porta")} min={1} max={65535} />
          </FormField>
        </div>
        <div className="grid gap-3 sm:grid-cols-2">
          {USI.map((u) => (
            <FormField key={u.uso} label={`Percorso: ${u.nome.toLowerCase()}`} error={err[u.path]}>
              <Input {...text(u.path)} />
            </FormField>
          ))}
          <FormField label="Attesa massima degli strumenti (secondi)" error={err.timeout_strumenti_s}>
            <Input {...number("timeout_strumenti_s")} min={1} max={120} />
          </FormField>
          <FormField label="Attesa massima di posta e guida (secondi)" error={err.timeout_posta_s}>
            <Input {...number("timeout_posta_s")} min={1} max={60} />
          </FormField>
        </div>
        <div className="flex flex-wrap gap-4">
          {SWITCHES.map((s) => (
            <label key={s.key} className="flex items-center gap-2">
              <Switch checked={v[s.key]} onCheckedChange={(on) => set(s.key, on)} aria-label={s.label} />
              {s.label}: {v[s.key] ? "acceso" : "spento"}
            </label>
          ))}
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs" data-testid="indirizzo-anteprima">
            <thead>
              <tr className="text-muted">
                <th className="px-2 py-1 font-medium">Uso</th>
                <th className="px-2 py-1 font-medium">Indirizzo completo</th>
                <th className="px-2 py-1 font-medium">Prova</th>
              </tr>
            </thead>
            <tbody>
              {USI.map((u) => {
                const r = prova.data?.risultati.find((x) => x.uso === u.uso);
                const off = u.on !== null && !v[u.on];
                return (
                  <tr key={u.uso} className="border-t border-border">
                    <td className="px-2 py-1.5">{u.nome}{off && <span className="text-muted"> (spento)</span>}</td>
                    <td className="break-all px-2 py-1.5 font-mono">{urls[u.uso]}</td>
                    <td className={r ? (r.ok ? "px-2 py-1.5 text-gain" : "px-2 py-1.5 text-loss") : "px-2 py-1.5 text-muted"}>
                      {r && r.url === urls[u.uso] ? r.esito : "—"}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button onClick={onSave} disabled={!valid || save.isPending || (d.origine === "portale" && same(v, d.valori))}>
            {save.isPending ? "Salvataggio…" : "Salva"}
          </Button>
          <Button variant="outline" onClick={onProva} disabled={!valid || prova.isPending}>
            {prova.isPending ? "Prova in corso…" : "Prova collegamento"}
          </Button>
          <Button variant="outline" onClick={() => setV(d.predefiniti)} disabled={same(v, d.predefiniti)}>
            Ripristina valori predefiniti
          </Button>
        </div>
        <p className="max-w-3xl text-xs text-muted">
          La prova legge posta e guida e bussa agli altri due indirizzi senza mandare niente. {d.nota_chiave}{" "}
          {d.chiave_impostata ? "La chiave è impostata." : "La chiave non è impostata: l'invio notturno è spento."}
        </p>
      </CardContent>
    </Card>
  );
}
