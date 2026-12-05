import { StatusBadge } from "@/components/StatusBadge";
import { strategyStatus } from "@/lib/strategyStatus";

/** The status of a strategy (approvata, sospesa...) as a badge, from the single map in
 * `lib/strategyStatus`. */
export function StrategyStatusBadge({ status }: { status: string }) {
  const { label, tone } = strategyStatus(status);
  return <StatusBadge tone={tone}>{label}</StatusBadge>;
}
