import { ChevronDown } from "lucide-react";
import { useEffect, useId, useState } from "react";
import { matchPath, NavLink, useLocation } from "react-router-dom";
import { useIsAdmin } from "@/api/hooks/auth";
import { type NavGroup, type NavItem, visibleGroups } from "@/components/navConfig";
import { useGroupOpen } from "@/lib/menuGroups";
import { cn } from "@/lib/utils";

interface SidebarProps {
  /** icon-only rail: the label stays as the accessible name and the tooltip (title) */
  collapsed?: boolean;
  label?: string;
  /** each group opens and closes with its heading (always on; kept for callers) */
  collapsibleGroups?: boolean;
}

function NavItems({ items, collapsed }: { items: NavItem[]; collapsed: boolean }) {
  return (
    <>
      {items.map(({ to, label: text, icon: Icon }) => (
        <NavLink
          key={to}
          to={to}
          end={to === "/"}
          title={collapsed ? text : undefined}
          className={({ isActive }) =>
            cn(
              "flex items-center gap-3 rounded-md py-2 text-sm text-muted transition-colors hover:bg-card hover:text-fg",
              collapsed ? "justify-center px-2" : "px-3",
              isActive && "bg-card font-medium text-fg",
            )
          }
        >
          <Icon className="h-4 w-4 shrink-0" aria-hidden />
          <span className={cn(collapsed && "sr-only")}>{text}</span>
        </NavLink>
      ))}
    </>
  );
}

function Group({ group, collapsed, collapsible, first }: { group: NavGroup; collapsed: boolean; collapsible: boolean; first: boolean }) {
  const { pathname } = useLocation();
  const here = group.items.some((item) => matchPath({ path: item.to, end: item.to === "/" }, pathname));
  const [chosen, toggle] = useGroupOpen(group.label, !group.startClosed);
  // landing on one of the group's pages opens it (current page always visible), without changing the remembered choice
  const [forPage, setForPage] = useState(here);
  useEffect(() => {
    if (here) setForPage(true);
  }, [here]);
  const open = chosen || forPage;
  const onHeading = () => {
    if (open) {
      setForPage(false);
      if (chosen) toggle();
    } else toggle();
  };
  const id = useId();
  if (collapsed) {
    // icon rail: a thin separator instead of the heading
    return (
      <div role="group" aria-label={group.label} className={cn("flex flex-col gap-1", !first && "mt-2 border-t border-border pt-2")}>
        <NavItems items={group.items} collapsed />
      </div>
    );
  }
  const heading = "px-3 text-xs font-semibold uppercase tracking-wide text-muted";
  return (
    <div role="group" aria-label={group.label} className={cn("flex flex-col gap-1", !first && "mt-3")}>
      {collapsible ? (
        <button
          type="button"
          aria-expanded={open}
          aria-controls={id}
          onClick={onHeading}
          className={cn(heading, "flex items-center justify-between py-2 hover:text-fg md:py-1")}
        >
          {group.label}
          <ChevronDown className={cn("h-3.5 w-3.5 transition-transform", !open && "-rotate-90")} aria-hidden />
        </button>
      ) : (
        <div className={cn(heading, "py-1")} aria-hidden>
          {group.label}
        </div>
      )}
      {/* the «hidden» attribute alone loses to the «flex» class in a real browser */}
      <div id={id} hidden={!open} className={cn("flex flex-col gap-1", !open && "hidden")}>
        <NavItems items={group.items} collapsed={false} />
      </div>
    </div>
  );
}

export function Sidebar({ collapsed = false, label = "Navigazione principale", collapsibleGroups = false }: SidebarProps) {
  const groups = visibleGroups(useIsAdmin());
  return (
    <nav aria-label={label} className={cn("flex min-h-0 flex-1 flex-col overflow-y-auto", collapsed ? "p-2" : "p-3")}>
      {groups.map((g, i) => (
        <Group
          key={g.label}
          group={g}
          collapsed={collapsed}
          collapsible={collapsibleGroups || !collapsed}
          first={i === 0}
        />
      ))}
    </nav>
  );
}
