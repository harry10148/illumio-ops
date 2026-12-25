import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { App } from "./App";
import "./pages/alerts/AlertsHome";
import "./pages/quarantine/Quarantine";
import "./pages/alerts/AlertDetail";
import "./pages/alerts/rules/RulesPage";
import "./pages/alerts/RuleEditor";
import "./pages/alerts/RulesAndChannels";
import "./pages/reports/Reports";
import "./pages/workbench/Workbench";
import "./pages/hosts/HostProfile";
import "./pages/fleet/Fleet";
import "./pages/lateral/LateralMovement";
import "./pages/system/PceConnection";
import "./pages/system/Channels";
import "./pages/system/Collection";
import "./pages/system/Lateral";
import "./pages/system/Jobs";
import "./pages/system/Diagnostics";
import "./pages/system/Logs";
import "./pages/system/Operations";
import "./pages/system/Tls";
import "./pages/system/Security";
import "./pages/system/Display";
import "./pages/system/ReportSettings";
import "./pages/schedules/RuleSchedules";
import "./pages/schedules/Rulesets";
import "./pages/siem/Siem";
import "./pages/siem/Dlq";
import "@fontsource-variable/jetbrains-mono";
import "./styles/tokens.css";
import "./styles/base.css";
import "./styles/access.css";

const root = document.getElementById("root");
if (root) {
  createRoot(root).render(
    <StrictMode>
      <App />
    </StrictMode>,
  );
}
