import type { StatusTone } from "@/components/StatusBadge";

/** The badge of each strategy status, for every table of «Strategie»: a new status is one
 * line here. An unknown status shows as a neutral badge with its own name. */
const STRATEGY_STATUS: Record<string, { label: string; tone: StatusTone }> = {
  approvata: { label: "approvata", tone: "ok" },
  modificata: { label: "modificata", tone: "ok" },
  sospesa: { label: "sospesa", tone: "warn" },
  revocata: { label: "revocata", tone: "neutral" },
  respinta: { label: "respinta", tone: "neutral" },
};

export function strategyStatus(status: string): { label: string; tone: StatusTone } {
  return STRATEGY_STATUS[status] ?? { label: status, tone: "neutral" };
}
