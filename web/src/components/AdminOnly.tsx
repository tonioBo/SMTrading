import type { ReactNode } from "react";
import { useIsAdmin } from "@/api/hooks/auth";
import { cn } from "@/lib/utils";

/** Renders its children for admins only: a «Sola lettura» user sees the same pages without
 * the edit, create and delete controls. */
export function AdminOnly({ children }: { children: ReactNode }) {
  return useIsAdmin() ? <>{children}</> : null;
}

/** Its form controls are disabled for a «Sola lettura» user (an editor stays readable). */
export function AdminFieldset({ children, label, className }: { children: ReactNode; label?: string; className?: string }) {
  const admin = useIsAdmin();
  return (
    <fieldset disabled={!admin} aria-label={label} className={cn("m-0 min-w-0 border-0 p-0", className)}>
      {children}
    </fieldset>
  );
}
