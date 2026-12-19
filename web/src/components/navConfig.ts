/**
 * The portal menu: groups by what one does, the daily ones first (Matteo 09/12, docs/superpowers/specs/2026-12-09-menu-design.md).
 * Every page of the route table is either here or in LINK_ONLY_PATHS (checked by navConfig.test.ts).
 */
import {
  Banknote,
  Bell,
  BookOpen,
  Bot,
  Cable,
  CircleDollarSign,
  Compass,
  Cpu,
  FileSpreadsheet,
  FileText,
  Flag,
  FlaskConical,
  Gauge,
  Globe,
  HeartPulse,
  Landmark,
  Layers,
  LayoutDashboard,
  Lightbulb,
  Microscope,
  MoonStar,
  Milestone,
  Moon,
  NotebookPen,
  Percent,
  Radar,
  Scale,
  ScrollText,
  Settings,
  ShieldAlert,
  Target,
  Thermometer,
  Trophy,
  Tv,
  Wallet,
  Waves,
  Zap,
  type LucideIcon,
} from "lucide-react";

export interface NavItem {
  to: string;
  label: string;
  icon: LucideIcon;
  /** hidden from a «Sola lettura» user */
  adminOnly?: boolean;
}

export interface NavGroup {
  label: string;
  items: NavItem[];
  /** closed until opened from its heading (the choice is remembered); opens by itself on one of its pages */
  startClosed?: boolean;
}

export const NAV_GROUPS: NavGroup[] = [
  {
    label: "Oggi",
    items: [
      { to: "/", label: "Dashboard", icon: LayoutDashboard },
      { to: "/portafogli", label: "Portafogli", icon: Wallet },
      { to: "/segnali", label: "Segnali", icon: Radar },
      { to: "/posizioni", label: "Posizioni", icon: Layers },
      { to: "/diario-operazioni", label: "Diario operazioni", icon: NotebookPen },
    ],
  },
  {
    label: "Conti e rischio",
    items: [
      { to: "/broker", label: "Broker", icon: Landmark },
      { to: "/riconciliazione", label: "Riconciliazione", icon: Scale },
      { to: "/movimenti-conti-reali", label: "Movimenti dei conti reali", icon: Banknote },
      { to: "/rischio", label: "Rischio e margine", icon: Gauge },
      { to: "/commissioni", label: "Commissioni", icon: Percent },
      { to: "/commercialista", label: "Commercialista", icon: FileSpreadsheet, adminOnly: true },
    ],
  },
  {
    label: "Strategie e ricerca",
    startClosed: true,
    items: [
      { to: "/strategie", label: "Strategie", icon: Target },
      { to: "/obiettivi", label: "Obiettivi", icon: Flag },
      { to: "/campagne", label: "Campagne", icon: FlaskConical },
      { to: "/sperimentatore", label: "Sperimentatore", icon: Microscope },
      { to: "/ricerca-notturna", label: "Ricerca notturna", icon: MoonStar },
      { to: "/regole-automatiche", label: "Regole automatiche", icon: Zap, adminOnly: true },
    ],
  },
  {
    label: "Agenti",
    startClosed: true,
    items: [
      { to: "/agenti", label: "Agenti", icon: Bot },
      { to: "/istruzioni-agenti", label: "Istruzioni agenti", icon: BookOpen },
      { to: "/costi-agenti", label: "Costi agenti", icon: CircleDollarSign },
      { to: "/risultati-agenti", label: "Risultati agenti", icon: Trophy },
      { to: "/decisioni", label: "Decisioni e lezioni", icon: Lightbulb },
      { to: "/lavori-notturni", label: "Lavori notturni", icon: Moon },
      { to: "/log-mcp", label: "Log MCP", icon: FileText },
      { to: "/fiume-flussi", label: "Fiume dei flussi", icon: Waves, adminOnly: true },
    ],
  },
  {
    label: "Dati e modelli",
    startClosed: true,
    items: [
      { to: "/mercati", label: "Mercati", icon: Globe },
      { to: "/sestante", label: "Sestante", icon: Compass, adminOnly: true },
      { to: "/elaborazioni-gpu", label: "Elaborazioni GPU", icon: Cpu, adminOnly: true },
    ],
  },
  {
    label: "Sistema",
    startClosed: true,
    items: [
      { to: "/salute-sistema", label: "Salute del sistema", icon: HeartPulse },
      { to: "/sensori-pc", label: "Sensori del PC", icon: Thermometer },
      { to: "/roadmap", label: "Roadmap", icon: Milestone },
      { to: "/notifiche", label: "Notifiche", icon: Bell },
      { to: "/connettori", label: "Connettori", icon: Cable },
      { to: "/schermo-tv", label: "Schermo TV", icon: Tv },
      { to: "/registro-attivita", label: "Registro attività", icon: ScrollText, adminOnly: true },
      { to: "/registro-denaro-reale", label: "Registro denaro reale", icon: ShieldAlert },
      { to: "/impostazioni", label: "Impostazioni", icon: Settings },
    ],
  },
];

/** Pages on purpose not in the menu: details opened from their lists, old addresses, the TV itself, login. */
export const LINK_ONLY_PATHS: string[] = [
  "/login",
  "/tv", // the TV screen itself: no portal chrome, opened with the display link
  "/portafogli/:id",
  "/diario-operazioni/:key",
  "/agenti/:id",
  "/neurograph", // old address of «Sestante»
  "/*", // unknown page → Dashboard
];

/** The groups as a user sees them: admin entries only for admins, no empty group. */
export function visibleGroups(admin: boolean, groups: NavGroup[] = NAV_GROUPS): NavGroup[] {
  if (admin) return groups;
  return groups
    .map((g) => ({ ...g, items: g.items.filter((item) => !item.adminOnly) }))
    .filter((g) => g.items.length > 0);
}
