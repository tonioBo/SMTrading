import { Navigate, type RouteObject } from "react-router-dom";
import { Layout } from "@/components/Layout";
import { OldNeurographLink } from "@/components/OldNeurographLink";
import { RouteError } from "@/components/RouteError";
import ActivityLog from "@/pages/ActivityLog";
import AgentDetail from "@/pages/AgentDetail";
import AgentCosts from "@/pages/AgentCosts";
import AgentResults from "@/pages/AgentResults";
import AgentDocs from "@/pages/AgentDocs";
import Agents from "@/pages/Agents";
import AutoRules from "@/pages/AutoRules";
import Brokers from "@/pages/Brokers";
import Campaigns from "@/pages/Campaigns";
import Connectors from "@/pages/Connectors";
import Dashboard from "@/pages/Dashboard";
import Fees from "@/pages/Fees";
import Goals from "@/pages/Goals";
import LiveAudit from "@/pages/LiveAudit";
import Login from "@/pages/Login";
import CashMovements from "@/pages/CashMovements";
import Markets from "@/pages/Markets";
import McpLog from "@/pages/McpLog";
import NeurographLab from "@/pages/NeurographLab";
import FlowRiver from "@/pages/FlowRiver";
import ElaborazioniGpu from "@/pages/ElaborazioniGpu";
import Decisions from "@/pages/Decisions";
import Notifications from "@/pages/Notifications";
import PortfolioDetail from "@/pages/PortfolioDetail";
import Portfolios from "@/pages/Portfolios";
import Reconciliation from "@/pages/Reconciliation";
import Positions from "@/pages/Positions";
import Risk from "@/pages/Risk";
import Roadmap from "@/pages/Roadmap";
import Sperimentatore from "@/pages/Sperimentatore";
import RicercaNotturna from "@/pages/RicercaNotturna";
import LavoriNotturni from "@/pages/LavoriNotturni";
import SensoriPc from "@/pages/SensoriPc";
import Settings from "@/pages/Settings";
import Signals from "@/pages/Signals";
import Strategies from "@/pages/Strategies";
import SystemHealth from "@/pages/SystemHealth";
import TradeDetail from "@/pages/TradeDetail";
import TradeJournal from "@/pages/TradeJournal";
import TvDisplay from "@/pages/TvDisplay";
import TvScreens from "@/pages/TvScreens";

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
