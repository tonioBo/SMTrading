/* eslint-disable react-refresh/only-export-components -- the lazy pages are route elements, not exports */
import { Navigate, type RouteObject } from "react-router-dom";
import { Layout } from "@/components/Layout";
import { OldNeurographLink } from "@/components/OldNeurographLink";
import { RouteError } from "@/components/RouteError";
import Dashboard from "@/pages/Dashboard";
import Login from "@/pages/Login";
import { lazyPage } from "@/lib/lazyPage";

/** every page but the Plancia and the login in its own chunk (revisione 15/12, 1·I7) */
const ActivityLog = lazyPage(() => import("@/pages/ActivityLog"));
const AgentDetail = lazyPage(() => import("@/pages/AgentDetail"));
const AgentCosts = lazyPage(() => import("@/pages/AgentCosts"));
const AgentResults = lazyPage(() => import("@/pages/AgentResults"));
const AgentDocs = lazyPage(() => import("@/pages/AgentDocs"));
const Agents = lazyPage(() => import("@/pages/Agents"));
const AutoRules = lazyPage(() => import("@/pages/AutoRules"));
const Brokers = lazyPage(() => import("@/pages/Brokers"));
const Campaigns = lazyPage(() => import("@/pages/Campaigns"));
const Commercialista = lazyPage(() => import("@/pages/Commercialista"));
const Connectors = lazyPage(() => import("@/pages/Connectors"));
const Fees = lazyPage(() => import("@/pages/Fees"));
const Goals = lazyPage(() => import("@/pages/Goals"));
const LiveAudit = lazyPage(() => import("@/pages/LiveAudit"));
const CashMovements = lazyPage(() => import("@/pages/CashMovements"));
const Markets = lazyPage(() => import("@/pages/Markets"));
const McpLog = lazyPage(() => import("@/pages/McpLog"));
const NeurographLab = lazyPage(() => import("@/pages/NeurographLab"));
const FlowRiver = lazyPage(() => import("@/pages/FlowRiver"));
const ElaborazioniGpu = lazyPage(() => import("@/pages/ElaborazioniGpu"));
const Decisions = lazyPage(() => import("@/pages/Decisions"));
const Notifications = lazyPage(() => import("@/pages/Notifications"));
const PortfolioDetail = lazyPage(() => import("@/pages/PortfolioDetail"));
const Portfolios = lazyPage(() => import("@/pages/Portfolios"));
const Reconciliation = lazyPage(() => import("@/pages/Reconciliation"));
const Positions = lazyPage(() => import("@/pages/Positions"));
const Risk = lazyPage(() => import("@/pages/Risk"));
const Roadmap = lazyPage(() => import("@/pages/Roadmap"));
const Sperimentatore = lazyPage(() => import("@/pages/Sperimentatore"));
const RicercaNotturna = lazyPage(() => import("@/pages/RicercaNotturna"));
const LavoriNotturni = lazyPage(() => import("@/pages/LavoriNotturni"));
const SensoriPc = lazyPage(() => import("@/pages/SensoriPc"));
const Settings = lazyPage(() => import("@/pages/Settings"));
const Signals = lazyPage(() => import("@/pages/Signals"));
const Strategies = lazyPage(() => import("@/pages/Strategies"));
const SystemHealth = lazyPage(() => import("@/pages/SystemHealth"));
const TradeDetail = lazyPage(() => import("@/pages/TradeDetail"));
const TradeJournal = lazyPage(() => import("@/pages/TradeJournal"));
const TvDisplay = lazyPage(() => import("@/pages/TvDisplay"));
const TvScreens = lazyPage(() => import("@/pages/TvScreens"));

const LAZY_PAGES = [ActivityLog, AgentDetail, AgentCosts, AgentResults, AgentDocs, Agents, AutoRules, Brokers, Campaigns, Commercialista, Connectors, Fees, Goals, LiveAudit, CashMovements, Markets, McpLog, NeurographLab, FlowRiver, ElaborazioniGpu, Decisions, Notifications, PortfolioDetail, Portfolios, Reconciliation, Positions, Risk, Roadmap, Sperimentatore, RicercaNotturna, LavoriNotturni, SensoriPc, Settings, Signals, Strategies, SystemHealth, TradeDetail, TradeJournal, TvDisplay, TvScreens];

export const routes: RouteObject[] = [
  { path: "/login", element: <Login />, errorElement: <RouteError /> },
  // the TV pages: no portal chrome and no login (the display link only)
  { path: "/tv", element: <TvDisplay /> },
  {
    path: "/",
    element: <Layout />,
    errorElement: <RouteError />,
    children: [
      {
        // errors of a page render inside the layout (sidebar and header stay usable)
        errorElement: <RouteError />,
        children: [
          { index: true, element: <Dashboard /> },
          { path: "portafogli", element: <Portfolios /> },
          { path: "portafogli/:id", element: <PortfolioDetail /> },
          { path: "segnali", element: <Signals /> },
          { path: "posizioni", element: <Positions /> },
          { path: "diario-operazioni", element: <TradeJournal /> },
          { path: "diario-operazioni/:key", element: <TradeDetail /> },
          { path: "strategie", element: <Strategies /> },
          { path: "obiettivi", element: <Goals /> },
          { path: "campagne", element: <Campaigns /> },
          { path: "agenti", element: <Agents /> },
          { path: "agenti/:id", element: <AgentDetail /> },
          { path: "costi-agenti", element: <AgentCosts /> },
          { path: "risultati-agenti", element: <AgentResults /> },
          { path: "sperimentatore", element: <Sperimentatore /> },
          { path: "ricerca-notturna", element: <RicercaNotturna /> },
          { path: "lavori-notturni", element: <LavoriNotturni /> },
          { path: "istruzioni-agenti", element: <AgentDocs /> },
          { path: "commissioni", element: <Fees /> },
          { path: "commercialista", element: <Commercialista /> },
          { path: "rischio", element: <Risk /> },
          { path: "connettori", element: <Connectors /> },
          { path: "broker", element: <Brokers /> },
          { path: "riconciliazione", element: <Reconciliation /> },
          { path: "movimenti-conti-reali", element: <CashMovements /> },
          { path: "registro-denaro-reale", element: <LiveAudit /> },
          { path: "notifiche", element: <Notifications /> },
          { path: "decisioni", element: <Decisions /> },
          { path: "mercati", element: <Markets /> },
          { path: "regole-automatiche", element: <AutoRules /> },
          { path: "log-mcp", element: <McpLog /> },
          { path: "fiume-flussi", element: <FlowRiver /> },
          { path: "elaborazioni-gpu", element: <ElaborazioniGpu /> },
          { path: "sestante", element: <NeurographLab /> },
          { path: "neurograph", element: <OldNeurographLink /> },
          { path: "roadmap", element: <Roadmap /> },
          { path: "registro-attivita", element: <ActivityLog /> },
          { path: "impostazioni", element: <Settings /> },
          { path: "salute-sistema", element: <SystemHealth /> },
          { path: "sensori-pc", element: <SensoriPc /> },
          { path: "schermo-tv", element: <TvScreens /> },
          { path: "*", element: <Navigate to="/" replace /> },
        ],
      },
    ],
  },
];

/** Opt in to the React Router v7 behaviours (silences the v6 future-flag warnings). */
export const routerFuture = {
  v7_relativeSplatPath: true,
  v7_fetcherPersist: true,
  v7_normalizeFormMethod: true,
  v7_partialHydration: true,
  v7_skipActionErrorRevalidation: true,
} as const;
export const providerFuture = { v7_startTransition: true } as const;

/** Loads every lazy page (the tests: a page then renders at once, as before). */
export function preloadPages(): Promise<void[]> {
  return Promise.all(LAZY_PAGES.map((p) => p.preload()));
}
