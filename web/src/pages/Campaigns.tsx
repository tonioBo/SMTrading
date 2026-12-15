import { isLiveKind } from "@/lib/live";
import { FileDown, Play, Plus, Square } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { useCampaigns, useCampaignTwins, usePatchCampaign } from "@/api/hooks/campaigns";
import type { Campaign, CampaignTwinRow } from "@/api/types";
import { AdminOnly } from "@/components/AdminOnly";
import { CampaignCloseDialog } from "@/components/CampaignCloseDialog";
import { CampaignWizard } from "@/components/CampaignWizard";
import { PageHeader } from "@/components/PageHeader";
import { ReportButton } from "@/components/ReportDialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { CAMPAIGN_STATUS_LABELS, campaignReportUrl, formatDay } from "@/lib/campaigns";
import { errorMessage } from "@/lib/errors";
import { formatDecimal, formatMoney, formatPct, signTone } from "@/lib/format";

const STATUS_VARIANT = { attiva: "default", bozza: "warning", conclusa: "secondary" } as const;

function goalText(g: Campaign["goals"][number]): string {
  const pct = formatDecimal(g.target_pct, 2);
  const target = g.kind === "max_loss" ? `−${pct}%` : g.kind === "beat_index" ? `+${pct} pp su ${g.benchmark ?? ""}` : `${pct}%`;
  return `${g.name} · ${g.portfolio_name ?? "totale"} · ${target}${g.closes_positions ? " · piano" : ""}${g.active ? "" : " · disattivato"}`;
}

const pctText = (v: string | null) => (v == null ? "—" : formatPct(v));
const moneyText = (v: string | null) => (v == null ? "—" : formatMoney(v, "EUR"));
const toneClass = (v: string | null) => {
  const tone = signTone(v);
  return tone === "gain" ? "text-gain" : tone === "loss" ? "text-loss" : "";
};

function TwinRow({ row }: { row: CampaignTwinRow }) {
  const t = row.twin;
  return (
    <li className="space-y-0.5">
      <div className="font-medium">
        {row.name}
        {row.since && <span className="text-xs font-normal text-muted"> · dal {formatDay(row.since.slice(0, 10))}</span>}
      </div>
      <div className="flex flex-wrap gap-x-3 gap-y-0.5">
        <span>
          agenti {moneyText(row.value_eur)} <span className={toneClass(row.change_pct)}>({pctText(row.change_pct)})</span>
        </span>
        {t ? (
          <span>
            regole {moneyText(t.value_eur)} <span className={toneClass(t.change_pct)}>({pctText(t.change_pct)})</span>
          </span>
        ) : (
          <span className="text-muted">gemello non ancora creato</span>
        )}
        {row.gap_pp != null && (
          <span className={toneClass(row.gap_pp)}>regole rispetto agli agenti {formatPct(row.gap_pp).replace("%", " punti")}</span>
        )}
      </div>
      {t && t.strategies.length > 0 && (
        <div className="text-xs text-muted">
          Strategie seguite: {t.strategies.map((s) => s.ref).join(", ")} · posizioni aperte {t.positions}
        </div>
      )}
      {row.since_campaign_pct != null && row.since && (
        <div className="text-xs text-muted">Originale dall&apos;inizio della campagna: {pctText(row.since_campaign_pct)}</div>
      )}
      {row.note && t && <div className="text-xs text-muted">{row.note}</div>}
    </li>
  );
}

/** «Agenti contro regole»: each portfolio against its twin without agents (hidden, outside the totals). */
function AgentsVsRules({ campaignId }: { campaignId: string }) {
  const { data, isError } = useCampaignTwins(campaignId);
  if (isError) return <p className="text-loss">Confronto con i gemelli non disponibile</p>;
  if (!data || data.rows.length === 0 || data.rows.every((r) => r.twin == null)) return null;
  return (
    <section aria-label="Agenti contro regole">
      <h3 className="font-medium">Agenti contro regole</h3>
      <p className="text-xs text-muted">
        Ogni portafoglio accanto al suo gemello senza agenti, che applica da solo le strategie approvate dal CEO con le regole delle
        prove sullo storico. Il gemello parte con il valore che l&apos;originale aveva in quel momento: le variazioni di entrambi sono
        da quella partenza. I gemelli non entrano nei totali né negli obiettivi.
      </p>
      <ul className="mt-1 space-y-2">
        {data.rows.map((r) => (
          <TwinRow key={r.id} row={r} />
        ))}
      </ul>
    </section>
  );
}

function CampaignCard({ campaign, onClose }: { campaign: Campaign; onClose: () => void }) {
  const patch = usePatchCampaign();
  return (
    <Card>
      <CardHeader className="flex flex-row flex-wrap items-start justify-between gap-2 space-y-0">
        <div className="space-y-1">
          <CardTitle className="text-lg">{campaign.name}</CardTitle>
          <p className="text-sm text-muted">
            {formatDay(campaign.start_date)} – {formatDay(campaign.end_date)}
            {campaign.closed_at && ` · conclusa da ${campaign.closed_by ?? "—"}`}
          </p>
        </div>
        <Badge variant={STATUS_VARIANT[campaign.status]}>{CAMPAIGN_STATUS_LABELS[campaign.status]}</Badge>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        {campaign.notes && <p className="whitespace-pre-wrap text-muted">{campaign.notes}</p>}
        <div>
          <h3 className="font-medium">Portafogli</h3>
          <ul className="list-disc pl-5">
            {campaign.portfolios.map((p) => (
              <li key={p.id}>
                <Link to={`/portafogli/${p.id}`} className="text-accent hover:underline">
                  {p.name}
                </Link>
                {p.created && <span className="text-muted"> · creato dalla campagna</span>}
                {p.broker_link_name &&
                  (p.broker_kind && isLiveKind(p.broker_kind) ? (
                    <span className="font-medium text-loss"> · 🔴 conto reale {p.broker_link_name}</span>
                  ) : (
                    <span className="text-muted"> · conto di prova {p.broker_link_name}</span>
                  ))}
                {p.status === "archived" && <span className="text-muted"> · archiviato</span>}
              </li>
            ))}
          </ul>
        </div>
        {campaign.status !== "bozza" && <AgentsVsRules campaignId={campaign.id} />}
        {campaign.goals.length > 0 && (
          <div>
            <h3 className="font-medium">Obiettivi</h3>
            <ul className="list-disc pl-5">
              {campaign.goals.map((g) => (
                <li key={g.id}>{goalText(g)}</li>
              ))}
            </ul>
          </div>
        )}
        <div className="flex flex-wrap gap-2">
          <Button asChild variant="outline" size="sm">
            <a href={campaignReportUrl(campaign.id)} download>
              <FileDown />
              Scarica resoconto
            </a>
          </Button>
          <AdminOnly>
            {campaign.status === "bozza" && (
              <Button
                size="sm"
                variant="outline"
                disabled={patch.isPending}
                onClick={() =>
                  patch.mutate(
                    { id: campaign.id, body: { status: "attiva" } },
                    {
                      onSuccess: () => toast.success("Campagna avviata"),
                      onError: (e) => toast.error(errorMessage(e)),
                    },
                  )
                }
              >
                <Play />
                Avvia
              </Button>
            )}
            {campaign.status !== "conclusa" && (
              <Button size="sm" variant="outline" onClick={onClose}>
                <Square />
                Chiudi campagna
              </Button>
            )}
          </AdminOnly>
        </div>
      </CardContent>
    </Card>
  );
}

export default function Campaigns() {
  const { data, isLoading, isError } = useCampaigns();
  const [creating, setCreating] = useState(false);
  const [closing, setClosing] = useState<Campaign | null>(null);
  return (
    <div>
      <PageHeader title="Campagne">
        <div className="flex flex-wrap justify-end gap-2">
          <ReportButton />
          <AdminOnly>
            <Button onClick={() => setCreating(true)}>
              <Plus />
              Nuova campagna
            </Button>
          </AdminOnly>
        </div>
      </PageHeader>
      <p className="mb-4 text-sm text-muted">
        Una campagna è una prova con un nome e un periodo: raggruppa i portafogli, i loro obiettivi e, a fine prova, il
        resoconto PDF.
      </p>
      {isError && <p className="mb-4 text-loss">Impossibile caricare le campagne</p>}
      {isLoading && <p className="text-muted">Caricamento…</p>}
      {data && data.length === 0 && <p className="text-muted">Nessuna campagna</p>}
      <div className="grid gap-4 lg:grid-cols-2">
        {data?.map((c) => (
          <CampaignCard key={c.id} campaign={c} onClose={() => setClosing(c)} />
        ))}
      </div>
      {creating && <CampaignWizard onClose={() => setCreating(false)} />}
      {closing && <CampaignCloseDialog campaign={closing} onClose={() => setClosing(null)} />}
    </div>
  );
}
