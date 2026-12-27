import { type KeyboardEvent, useCallback, useEffect, useState } from "react";
import type {
  ExperimentResponse,
  HealthResponse,
  OrdersResponse,
  ProposalSummary,
} from "./api/generated";
import { CONTRACT_VERSION } from "./api/generated";
import {
  type DataSource,
  loadExperiment,
  loadOrders,
  loadProposals,
  probeHealth,
  toggleHalt,
} from "./api/client";
import DecisionReplay from "./components/DecisionReplay";
import ExperimentComparison from "./components/ExperimentComparison";
import OrderHistory from "./components/OrderHistory";
import StressTest from "./components/StressTest";

type TabId = "replay" | "experiment" | "orders" | "stress";

const TABS: { id: TabId; label: string }[] = [
  { id: "replay", label: "Decision Replay" },
  { id: "experiment", label: "Experiment Comparison" },
  { id: "orders", label: "Order History & Recovery" },
  { id: "stress", label: "Stress Test" },
];

export default function App() {
  const [tab, setTab] = useState<TabId>("replay");
  const [source, setSource] = useState<DataSource>("offline_fixture");
  const [health, setHealth] = useState<HealthResponse>({
    status: "ok",
    contract_version: CONTRACT_VERSION,
    mode: "PAPER",
    live_enabled: false,
    halted: false,
    halt_reason: "",
    simulated: true,
  });
  const [proposals, setProposals] = useState<ProposalSummary[]>([]);
  const [orders, setOrders] = useState<OrdersResponse | null>(null);
  const [experiment, setExperiment] = useState<ExperimentResponse | null>(null);
  const [experimentError, setExperimentError] = useState<string | null>(null);
  const [haltBusy, setHaltBusy] = useState(false);

  const hydrate = useCallback(async () => {
    const probed = await probeHealth();
    setSource(probed.source);
    setHealth(probed.health);
    setExperimentError(null);

    const [propsRes, ordsRes, expRes] = await Promise.allSettled([
      loadProposals(probed.source),
      loadOrders(probed.source),
      loadExperiment(probed.source),
    ]);
    if (propsRes.status === "fulfilled") setProposals(propsRes.value);
    if (ordsRes.status === "fulfilled") setOrders(ordsRes.value);
    if (expRes.status === "fulfilled") {
      setExperiment(expRes.value);
    } else {
      setExperiment(null);
      setExperimentError(expRes.reason instanceof Error ? expRes.reason.message : String(expRes.reason));
    }
  }, []);

  useEffect(() => {
    void hydrate();
  }, [hydrate]);

  const refreshProposalsAndOrders = useCallback(async () => {
    const [props, ords] = await Promise.all([loadProposals(source), loadOrders(source)]);
    setProposals(props);
    setOrders(ords);
  }, [source]);

  async function handleToggleHalt() {
    setHaltBusy(true);
    try {
      const next = !health.halted;
      const res = await toggleHalt(source, {
        halted: next,
        reason: next ? "Manual operator kill switch engaged" : "",
      });
      setHealth((prev) => ({
        ...prev,
        halted: res.halted,
        halt_reason: res.halt_reason,
        live_enabled: res.live_enabled,
      }));
    } finally {
      setHaltBusy(false);
    }
  }

  function handleTabKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    const idx = TABS.findIndex((t) => t.id === tab);
    if (e.key === "ArrowRight") {
      setTab(TABS[(idx + 1) % TABS.length].id);
    } else if (e.key === "ArrowLeft") {
      setTab(TABS[(idx - 1 + TABS.length) % TABS.length].id);
    }
  }

  return (
    <div className="app-shell">
      {/* Persistent, impossible-to-miss Mode & Simulation Banner */}
      <div
        className={`mode-banner ${health.halted ? "is-halted" : ""}`}
        role="region"
        aria-label="Trading mode and safety banner"
      >
        <div className="mode-banner-title">
          <span className="pulse-dot" aria-hidden="true" />
          <span>
            {health.mode} MODE · {health.simulated ? "SIMULATED FIXTURES" : "LOCAL PAPER ENGINE"} · LIVE TRADING DISABLED
          </span>
        </div>
        <div className="banner-controls">
          <span className={`badge ${source === "api" ? "badge-emerald" : "badge-amber"}`}>
            {source === "api" ? "API CONNECTED" : "OFFLINE FIXTURE FALLBACK"}
          </span>
          <span className="badge badge-slate">v{health.contract_version}</span>
          <button
            type="button"
            className={`btn btn-sm ${health.halted ? "btn-terracotta" : "btn-amber"}`}
            onClick={handleToggleHalt}
            disabled={haltBusy}
            aria-pressed={health.halted}
          >
            {health.halted ? "HALTED · Resume" : "Halt Kill-Switch"}
          </button>
          {source === "offline_fixture" && (
            <button type="button" className="btn btn-sm" onClick={() => void hydrate()}>
              Retry API
            </button>
          )}
        </div>
      </div>

      {/* Editorial Desk Header + Tab Bar */}
      <header className="shell-header">
        <div className="brand-row">
          <div>
            <h1 className="brand-title">DeskPilot Research Terminal</h1>
            <p className="brand-subtitle">
              Deep Ink Ledger · Deterministic NSE sizing, auditable evidence citations, isolated outcome replay.
            </p>
          </div>
          <div className="row">
            <span className="micro">TZ: Asia/Kolkata (IST)</span>
            <span className="micro">·</span>
            <span className="micro">Currency: INR (₹)</span>
          </div>
        </div>

        <div
          className="tablist"
          role="tablist"
          aria-label="Terminal views"
          onKeyDown={handleTabKeyDown}
        >
          {TABS.map((t) => (
            <button
              key={t.id}
              id={`tab-${t.id}`}
              type="button"
              role="tab"
              aria-selected={tab === t.id}
              aria-controls={`panel-${t.id}`}
              className="tab-btn"
              onClick={() => setTab(t.id)}
            >
              {t.label}
            </button>
          ))}
        </div>
      </header>

      {/* Active View Panel */}
      <main
        id={`panel-${tab}`}
        role="tabpanel"
        aria-labelledby={`tab-${tab}`}
        className="main-content"
      >
        {tab === "replay" && (
          <DecisionReplay
            source={source}
            halted={health.halted}
            proposals={proposals}
            existingOrders={orders?.orders ?? []}
            onProposalMutated={refreshProposalsAndOrders}
          />
        )}
        {tab === "experiment" && (
          <ExperimentComparison experiment={experiment} error={experimentError} />
        )}
        {tab === "orders" && (
          <OrderHistory
            source={source}
            orders={orders}
            onRefreshOrders={refreshProposalsAndOrders}
          />
        )}
        {tab === "stress" && <StressTest source={source} />}
      </main>

      <footer className="footer-note">
        <span>DeskPilot Research Desk · Paper-only simulation · Real-money execution disabled</span>
        <span>All internal timestamps UTC · Displayed in IST · Decimal INR precision</span>
      </footer>
    </div>
  );
}
