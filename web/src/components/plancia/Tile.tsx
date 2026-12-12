import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import type { LucideIcon } from "lucide-react";
import { Card } from "@/components/ui/card";
import { cn } from "@/lib/utils";

/** One tile of the Plancia's «Sistemi» grid: an icon and a title, a badge on the right, the body, and the link to its
 * page. Read only. */
export function Tile({ title, icon: Icon, badge, to, linkText, children }: {
  title: string;
  icon: LucideIcon;
  badge?: ReactNode;
  to: string;
  linkText: string;
  children: ReactNode;
}) {
  return (
    <Card role="region" aria-label={title} className="flex min-w-0 flex-col gap-3 p-4 sm:p-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="flex items-center gap-2 text-[15px] font-semibold">
          <Icon className="h-4 w-4 text-muted" aria-hidden />
          {title}
        </h3>
        {badge}
      </div>
      <div className="flex flex-1 flex-col gap-3">{children}</div>
      <Link to={to} className="self-start text-sm text-accent hover:underline">
        {linkText}
      </Link>
    </Card>
  );
}

/** A small outlined pill in a tile's header, with an optional coloured dot. */
export function TileBadge({ dot, children }: { dot?: "ok" | "warn" | "danger" | "neutral"; children: ReactNode }) {
  return (
    <span className="inline-flex items-center gap-1.5 rounded border border-border px-2 py-0.5 text-xs text-muted">
      {dot && (
        <span
          aria-hidden
          className={cn("h-2 w-2 rounded-full", dot === "ok" ? "bg-gain" : dot === "warn" ? "bg-warn" : dot === "danger" ? "bg-loss" : "bg-muted")}
        />
      )}
      {children}
    </span>
  );
}

/** A figure and its caption («807 / notizie lette»). */
export function Stat({ value, label, tone }: { value: ReactNode; label: string; tone?: "warn" | "loss" }) {
  return (
    <div className="flex min-w-0 flex-col">
      <span className={cn("num text-xl font-semibold", tone === "warn" && "text-warn", tone === "loss" && "text-loss")}>{value}</span>
      <span className="text-xs text-muted">{label}</span>
    </div>
  );
}

/** A «label … value» row under a thin line. */
export function Row({ label, children }: { label: ReactNode; children: ReactNode }) {
  return (
    <div className="flex flex-wrap justify-between gap-x-3 gap-y-0.5 border-t border-border py-1.5 text-sm">
      <span className="text-muted">{label}</span>
      <span className="text-right">{children}</span>
    </div>
  );
}

/** A tile's quiet message (loading, error, nothing yet). */
export function Quiet({ children, error }: { children: ReactNode; error?: boolean }) {
  return <p className={cn("text-sm", error ? "text-loss" : "text-muted")}>{children}</p>;
}
