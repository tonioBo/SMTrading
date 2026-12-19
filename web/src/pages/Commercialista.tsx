/**
 * «Commercialista» (admins only, each sees every dossier: Matteo 19/12/2026): per real account and year the numbers for
 * the Italian tax return, what is missing, the boxes to copy for both forms, PDF and Excel. A reminder, never advice: the
 * open points stay questions, each with the rule used meanwhile.
 */
import { Copy, FileDown } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { useIsAdmin } from "@/api/hooks/auth";
import { type Fascicolo, type Riquadro, type Voce, useContiFiscali, useFascicolo, useScaricaFascicolo } from "@/api/hooks/commercialista";
import { ErrorText } from "@/components/ErrorText";
import { selectClass } from "@/components/FormField";
import { PageHeader } from "@/components/PageHeader";
import { StatusBadge } from "@/components/StatusBadge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { errorMessage } from "@/lib/errors";

const giorno = (iso: string) => iso.split("-").reverse().join("/");
const ESITI = { ok: ["ok", "Torna"], avviso: ["warn", "Da guardare"], no: ["danger", "Non torna"] } as const;

async function copia(r: Riquadro) {
  try {
    await navigator.clipboard.writeText(r.valore);
    toast.success(`${r.rigo} colonna ${r.colonna}: copiato`);
  } catch {
    toast.error("Copia non riuscita: seleziona il valore e copialo a mano");
  }
}

function Voci({ voci }: { voci: Voce[] }) {
  return (
    <dl className="divide-y divide-border text-sm">
      {voci.map((v) => (
        <div key={v.voce} className="grid grid-cols-2 gap-x-4 py-2 sm:grid-cols-[12rem_9rem_1fr]">
          <dt>{v.voce}</dt>
          <dd className="num text-right font-semibold">{v.importo}</dd>
          <dd className="col-span-2 text-muted sm:col-span-1">{v.nota}</dd>
        </div>
      ))}
    </dl>
  );
}

function Riquadri({ righe }: { righe: Riquadro[] }) {
  return (
    <ul className="divide-y divide-border text-sm">
      {righe.map((r) => (
        <li key={`${r.rigo}-${r.colonna}`} className="flex flex-wrap items-center gap-x-4 gap-y-1 py-2">
          <span className="w-44 shrink-0 font-medium">{r.rigo} · col. {r.colonna}</span>
          <span className="min-w-48 flex-1">
            {r.cosa}
            {r.nota && <span className="block text-muted">{r.nota}</span>}
          </span>
          <span className="num font-semibold">{r.valore}</span>
          <span className="w-9 shrink-0">
            {r.valore !== "vuoto" && r.valore !== "manca" && (
              <Button size="icon" variant="ghost" aria-label={`Copia ${r.rigo} colonna ${r.colonna}`} onClick={() => void copia(r)}>
                <Copy />
              </Button>
            )}
          </span>
        </li>
      ))}
    </ul>
  );
}

function Sezione({ titolo, children }: { titolo: string; children: React.ReactNode }) {
  return (
    <Card>
      <CardHeader><CardTitle>{titolo}</CardTitle></CardHeader>
      <CardContent>{children}</CardContent>
    </Card>
  );
}

function Contenuto({ f }: { f: Fascicolo }) {
  const modelli = [...new Set(f.riquadri.map((r) => r.modello))];
  const mancano = <ul className="list-disc space-y-1 pl-5 text-sm">{f.mancano.map((x) => <li key={x}>{x}</li>)}</ul>;
  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center gap-3 text-sm">
        <StatusBadge tone={f.parziale ? "warn" : "ok"}>
          {f.parziale ? "Dati parziali" : "Dati completi"} al {giorno(f.fine)}
        </StatusBadge>
        <span className="text-muted">{f.modelli.testo}</span>
      </div>
      {f.quadra && !f.bloccato ? (
        f.mancano.length > 0 && <Sezione titolo="Che cosa manca">{mancano}</Sezione>
      ) : (
        <div role="alert" className="space-y-2 rounded-lg border border-loss p-4">
          <p className="font-semibold text-loss">{f.quadra ? "Parziale: le vendite non si possono calcolare" : "Parziale, non quadra"}</p>
          <p className="text-sm">I numeri qui sotto non bastano per la dichiarazione. Manca:</p>
          {mancano}
        </div>
      )}
      {f.avvisi.length > 0 && (
        <Sezione titolo="Da sapere">
          <ul className="list-disc space-y-1 pl-5 text-sm">{f.avvisi.map((x) => <li key={x}>{x}</li>)}</ul>
        </Sezione>
      )}
      <Sezione titolo="In breve"><Voci voci={f.in_breve} /></Sezione>
      <Sezione titolo="Riquadri da copiare">
        <Tabs defaultValue={modelli[0]}>
          <TabsList>{modelli.map((m) => <TabsTrigger key={m} value={m}>{m}</TabsTrigger>)}</TabsList>
          {modelli.map((m) => (
            <TabsContent key={m} value={m}><Riquadri righe={f.riquadri.filter((r) => r.modello === m)} /></TabsContent>
          ))}
        </Tabs>
      </Sezione>
      <Sezione titolo="Controlli">
        <ul className="space-y-2 text-sm">
          {f.controlli.map((c) => (
            <li key={c.nome} className="flex flex-wrap items-center gap-x-3 gap-y-1">
              <StatusBadge tone={ESITI[c.esito][0]}>{ESITI[c.esito][1]}</StatusBadge>
              <span className="font-medium">{c.nome}</span>
              <span className="text-muted">{c.testo}</span>
            </li>
          ))}
        </ul>
        <div className="mt-4"><Voci voci={f.quadratura} /></div>
      </Sezione>
      <Sezione titolo="Da chiedere al commercialista">
        <ol className="list-decimal space-y-2 pl-5 text-sm">
          {f.domande.map((d) => (
            <li key={d.testo}>
              <span>{d.testo}</span>
              <span className="block text-muted">Usato qui: {d.regola}</span>
            </li>
          ))}
        </ol>
      </Sezione>
      <Sezione titolo="Regole usate e dove sono scritte">
        <ul className="space-y-1 text-sm">
          {f.regole.map((r) => <li key={r.regola}>{r.regola} <span className="text-muted">({r.fonte})</span></li>)}
        </ul>
      </Sezione>
    </div>
  );
}

export default function Commercialista() {
  const admin = useIsAdmin();
  const conti = useContiFiscali(admin);
  const [scelto, setScelto] = useState<string>();
  const [annoScelto, setAnno] = useState<number>();
  const conto = conti.data?.conti.find((c) => c.id === scelto) ?? conti.data?.conti[0];
  const anno = annoScelto !== undefined && conto?.anni.includes(annoScelto) ? annoScelto : conto?.anni[0];
  const fascicolo = useFascicolo(admin ? conto?.id : undefined, anno);
  const scarica = useScaricaFascicolo();

  if (!admin) {
    return (
      <div>
        <PageHeader title="Commercialista" />
        <p className="text-sm text-muted">Solo gli amministratori possono vedere i fascicoli per il commercialista.</p>
      </div>
    );
  }
  const avvia = (tipo: "pdf" | "xlsx") =>
    conto && anno !== undefined &&
    scarica.mutate({ id: conto.id, anno, tipo }, { onError: (e) => toast.error(errorMessage(e)) });

  return (
    <div>
      <PageHeader title="Commercialista" />
      {conti.data && <p className="mb-4 max-w-3xl text-sm font-medium">{conti.data.promemoria}</p>}
      {conti.isError && <p role="alert" className="text-sm text-loss"><ErrorText error={conti.error} /></p>}
      {conti.data && !conto && <p className="text-sm text-muted">Nessun conto con denaro reale.</p>}
      {conto && (
        <div className="mb-6 flex flex-wrap items-end gap-4">
          <div>
            <Label htmlFor="fiscale-conto">Conto</Label>
            <select id="fiscale-conto" className={selectClass} value={conto.id} onChange={(e) => setScelto(e.target.value)}>
              {conti.data?.conti.map((c) => <option key={c.id} value={c.id}>{c.broker} · {c.intestatario}</option>)}
            </select>
          </div>
          <div>
            <Label htmlFor="fiscale-anno">Anno</Label>
            <select id="fiscale-anno" className={selectClass} value={anno} onChange={(e) => setAnno(Number(e.target.value))}>
              {conto.anni.map((a) => <option key={a} value={a}>{a}</option>)}
            </select>
          </div>
          <Button variant="outline" disabled={!fascicolo.data || scarica.isPending} onClick={() => avvia("pdf")}>
            <FileDown />Scarica PDF
          </Button>
          <Button variant="outline" disabled={!fascicolo.data || scarica.isPending} onClick={() => avvia("xlsx")}>
            <FileDown />Scarica Excel
          </Button>
        </div>
      )}
      {fascicolo.isLoading && <p role="status" className="text-sm text-muted">Calcolo del fascicolo…</p>}
      {fascicolo.isError && <p role="alert" className="text-sm text-loss"><ErrorText error={fascicolo.error} /></p>}
      {fascicolo.data && <Contenuto key={`${conto?.id}-${anno}`} f={fascicolo.data} />}
    </div>
  );
}
