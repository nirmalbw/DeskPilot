import type {
  ApproveRequest,
  ApproveResponse,
  AutopilotStatus,
  ExperimentResponse,
  HaltRequest,
  HaltResponse,
  HealthResponse,
  MarketStudy,
  OrdersResponse,
  ProposalDetail,
  ProposalSummary,
  RejectRequest,
  RejectResponse,
  RevealOutcomeResponse,
  StressRequest,
  StressResponse,
  WorkerRunRequest,
  WorkerRunResponse,
} from "./generated";
import recordedExperiment from "../../../artifacts/experiment_latest.json";
import publishedStudy from "../../../artifacts/market_study.json";
import {
  DEMO_APPROVAL_TOKENS,
  FIXTURE_HEALTH,
  FIXTURE_REVEALS,
  computeLocalStress,
  createFixtureOrders,
  createFixtureProposals,
} from "./fixtures";

export type DataSource = "api" | "offline_fixture";

// ponytail: in-memory offline store mirroring FastAPI app.py semantics when backend isn't running.
export class OfflineStore {
  health: HealthResponse = { ...FIXTURE_HEALTH };
  proposals: ProposalDetail[] = createFixtureProposals();
  orders: OrdersResponse = createFixtureOrders();
  private approvedIntentByProposal: Record<string, { order_intent_id: string; client_order_id: string }> = {};
  private brokerOrders: Set<string> = new Set();
  private nextEventId = 1;
  private nextLedgerId = 2;

  reset() {
    this.health = { ...FIXTURE_HEALTH };
    this.proposals = createFixtureProposals();
    this.orders = createFixtureOrders();
    this.approvedIntentByProposal = {};
    this.brokerOrders = new Set();
    this.nextEventId = 1;
    this.nextLedgerId = 2;
  }

  approve(proposalId: string, body: ApproveRequest): ApproveResponse {
    const p = this.proposals.find((x) => x.proposal_id === proposalId);
    if (!p) throw new Error("Proposal not found.");
    if (this.health.halted) throw new Error("System halted — new exposure is blocked.");
    const expected = DEMO_APPROVAL_TOKENS[proposalId];
    if (expected && body.approval_token !== expected) {
      throw new Error("Invalid approval token.");
    }
    if (!p.risk_passed || p.ai_verdict === "VETO") {
      throw new Error("Hard risk veto cannot be overridden.");
    }

    const existing = this.approvedIntentByProposal[proposalId];
    if (existing) {
      this.orders.events.push({
        event_id: this.nextEventId++,
        order_intent_id: existing.order_intent_id,
        from_state: p.state,
        to_state: p.state,
        detail: `Duplicate approval callback ignored — original order_intent_id: ${existing.order_intent_id}`,
        created_at_utc: new Date().toISOString(),
      });
      return {
        order_intent_id: existing.order_intent_id,
        client_order_id: existing.client_order_id,
        state: p.state,
        duplicate: true,
        message: `Duplicate approval ignored — original order_intent_id: ${existing.order_intent_id}.`,
      };
    }

    const oi = `oi_${proposalId}`;
    const cid = `dp-${proposalId}`;
    const now = new Date().toISOString();
    const reserve = Number(p.cash_required);
    const nextAvail = Number(this.orders.account.available_cash) - reserve;

    p.state = "PENDING_SUBMISSION";
    this.approvedIntentByProposal[proposalId] = { order_intent_id: oi, client_order_id: cid };
    this.orders.account.available_cash = nextAvail.toFixed(2);

    this.orders.reservations.push({
      reservation_id: `res_${proposalId}`,
      proposal_id: proposalId,
      amount: p.cash_required,
      status: "ACTIVE",
    });
    this.orders.orders.push({
      order_intent_id: oi,
      proposal_id: proposalId,
      client_order_id: cid,
      broker_order_id: null,
      symbol: p.symbol,
      side: p.side,
      quantity: p.quantity,
      filled_qty: 0,
      price_cap: p.price_cap,
      avg_fill_price: null,
      state: "PENDING_SUBMISSION",
      error_message: null,
    });
    this.orders.events.push({
      event_id: this.nextEventId++,
      order_intent_id: oi,
      from_state: "AWAITING_APPROVAL",
      to_state: "PENDING_SUBMISSION",
      detail: `Approved by ${body.actor_id ?? "student"}; reserved ₹${p.cash_required}`,
      created_at_utc: now,
    });
    this.orders.ledger.push({
      entry_id: this.nextLedgerId++,
      entry_type: "RESERVATION",
      cash_delta: "0.00",
      reserved_delta: p.cash_required,
      shares_delta: 0,
      symbol: p.symbol,
      ref_id: oi,
      note: `Atomic cash reservation for ${p.masked_symbol}`,
    });

    return {
      order_intent_id: oi,
      client_order_id: cid,
      state: "PENDING_SUBMISSION",
      duplicate: false,
      message: `Approved — reserved ₹${p.cash_required} under ${oi}.`,
    };
  }

  reject(proposalId: string): RejectResponse {
    const p = this.proposals.find((x) => x.proposal_id === proposalId);
    if (!p) throw new Error("Proposal not found.");
    p.state = "REJECTED";
    return { proposal_id: p.proposal_id, state: p.state };
  }

  runWorker(body: WorkerRunRequest): WorkerRunResponse {
    const crash = Boolean(body.simulate_crash_after_broker_accept);
    const now = new Date().toISOString();

    if (crash) {
      let target = this.orders.orders.find((o) => o.state === "PENDING_SUBMISSION");
      if (!target) {
        // Seed a demo order if none queued so the crash-recovery button works in one click.
        const oi = "oi_prop_slice1_001";
        const cid = "dp-prop_slice1_001";
        target = {
          order_intent_id: oi,
          proposal_id: "prop_slice1_001",
          client_order_id: cid,
          broker_order_id: null,
          symbol: "ACME-SYN",
          side: "BUY",
          quantity: 40,
          filled_qty: 0,
          price_cap: "250.00",
          avg_fill_price: null,
          state: "PENDING_SUBMISSION",
          error_message: null,
        };
        this.orders.orders.push(target);
        this.approvedIntentByProposal["prop_slice1_001"] = {
          order_intent_id: oi,
          client_order_id: cid,
        };
      }
      const brkId = `brk_paper_${target.client_order_id}`;
      this.brokerOrders.add(brkId);
      target.broker_order_id = brkId;
      target.state = "UNKNOWN_OUTCOME";
      target.error_message = "Simulated crash after broker acceptance";
      this.orders.events.push({
        event_id: this.nextEventId++,
        order_intent_id: target.order_intent_id,
        from_state: "PENDING_SUBMISSION",
        to_state: "UNKNOWN_OUTCOME",
        detail: `Broker accepted ${brkId}, then process crashed before commit`,
        created_at_utc: now,
      });
      return {
        processed_intents: [],
        crash_simulated: true,
        detail: `Simulated crash after broker acceptance for ${target.order_intent_id} (${brkId}).`,
        broker_order_count: this.brokerOrders.size,
      };
    }

    const processed: string[] = [];
    for (const o of this.orders.orders) {
      if (o.state === "UNKNOWN_OUTCOME" || o.state === "PENDING_SUBMISSION") {
        const prevState = o.state;
        const brkId = o.broker_order_id ?? `brk_paper_${o.client_order_id}`;
        this.brokerOrders.add(brkId);
        o.broker_order_id = brkId;
        o.state = "FILLED";
        o.filled_qty = o.quantity;
        o.avg_fill_price = "249.50";
        o.error_message = null;
        this.orders.events.push({
          event_id: this.nextEventId++,
          order_intent_id: o.order_intent_id,
          from_state: prevState,
          to_state: "FILLED",
          detail:
            prevState === "UNKNOWN_OUTCOME"
              ? `Reconciled existing ${brkId} via client_order_id=${o.client_order_id} (0 duplicates)`
              : `Submitted & paper-filled ${brkId} @ ₹249.50`,
          created_at_utc: now,
        });
        const fillCost = o.quantity * 249.5;
        const fees = 20.0;
        this.orders.fills.push({
          fill_id: `fill_${o.order_intent_id}`,
          broker_fill_id: `bfill_${o.order_intent_id}`,
          order_intent_id: o.order_intent_id,
          quantity: o.quantity,
          fill_price: "249.50",
          fees: fees.toFixed(2),
        });
        const resv = this.orders.reservations.find((r) => r.proposal_id === o.proposal_id);
        if (resv) resv.status = "CONSUMED";
        const newCash = Number(this.orders.account.cash) - fillCost - fees;
        this.orders.account.cash = newCash.toFixed(2);
        this.orders.account.available_cash = newCash.toFixed(2);
        this.orders.ledger.push({
          entry_id: this.nextLedgerId++,
          entry_type: "FILL_DEBIT",
          cash_delta: (-(fillCost + fees)).toFixed(2),
          reserved_delta: resv ? (-Number(resv.amount)).toFixed(2) : "0.00",
          shares_delta: o.quantity,
          symbol: o.symbol,
          ref_id: o.order_intent_id,
          note: `Filled ${o.quantity} @ ₹249.50 incl. ₹20.00 fees`,
        });
        const prop = this.proposals.find((p) => p.proposal_id === o.proposal_id);
        if (prop) prop.state = "FILLED";
        processed.push(o.order_intent_id);
      }
    }

    return {
      processed_intents: processed,
      crash_simulated: false,
      broker_order_count: this.brokerOrders.size,
    };
  }

  setHalt(req: HaltRequest): HaltResponse {
    this.health.halted = req.halted;
    this.health.halt_reason = req.halted ? req.reason ?? "Manual kill switch toggle" : "";
    return {
      halted: this.health.halted,
      halt_reason: this.health.halt_reason,
      live_enabled: false,
    };
  }
}

export const offlineStore = new OfflineStore();

const API_BASE = (import.meta.env.VITE_API_BASE as string | undefined) ?? "";

async function fetchJson<T>(path: string, init?: RequestInit, timeoutMs = 2200): Promise<T> {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const res = await fetch(`${API_BASE}${path}`, {
      ...init,
      headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
      signal: ctrl.signal,
    });
    if (!res.ok) {
      let msg = `HTTP ${res.status}`;
      try {
        const parsed = (await res.json()) as { detail?: string };
        if (parsed.detail) msg = parsed.detail;
      } catch {
        const text = await res.text();
        if (text) msg = text;
      }
      const err = new Error(msg);
      (err as Error & { status?: number }).status = res.status;
      throw err;
    }
    return (await res.json()) as T;
  } finally {
    clearTimeout(timer);
  }
}

function isNetworkError(err: unknown): boolean {
  return !(err instanceof Error && "status" in err);
}

export async function probeHealth(): Promise<{ health: HealthResponse; source: DataSource }> {
  try {
    const health = await fetchJson<HealthResponse>("/api/health");
    return { health, source: "api" };
  } catch {
    return { health: { ...offlineStore.health }, source: "offline_fixture" };
  }
}

export function loadAutopilot(): Promise<AutopilotStatus> {
  return fetchJson<AutopilotStatus>("/api/autopilot", undefined, 8000);
}

export function controlAutopilot(body: {
  enabled?: boolean;
  scan_now?: boolean;
}): Promise<AutopilotStatus> {
  return fetchJson<AutopilotStatus>(
    "/api/autopilot",
    { method: "POST", body: JSON.stringify(body) },
    8000,
  );
}

export async function loadProposals(source: DataSource): Promise<ProposalSummary[]> {
  if (source === "api") {
    try {
      return await fetchJson<ProposalSummary[]>("/api/proposals");
    } catch (err) {
      if (!isNetworkError(err)) throw err;
    }
  }
  return offlineStore.proposals.map(({
    bars_until_cutoff: _b,
    evidence: _e,
    reports: _r,
    future_hidden: _f,
    sizing_breakdown: _s,
    ...summary
  }) => summary);
}

export async function loadProposalDetail(source: DataSource, id: string): Promise<ProposalDetail> {
  if (source === "api") {
    try {
      return await fetchJson<ProposalDetail>(`/api/proposals/${encodeURIComponent(id)}`);
    } catch (err) {
      if (!isNetworkError(err)) throw err;
    }
  }
  const found = offlineStore.proposals.find((p) => p.proposal_id === id);
  if (!found) throw new Error("Proposal not found.");
  return { ...found };
}

export async function revealOutcome(source: DataSource, id: string): Promise<RevealOutcomeResponse> {
  if (source === "api") {
    try {
      return await fetchJson<RevealOutcomeResponse>(`/api/proposals/${encodeURIComponent(id)}/reveal`, {
        method: "POST",
      });
    } catch (err) {
      if (!isNetworkError(err)) throw err;
    }
  }
  const reveal = FIXTURE_REVEALS[id];
  if (!reveal) throw new Error("No synthetic outcome stored for proposal.");
  return reveal;
}

export async function approveProposal(
  source: DataSource,
  id: string,
  body: ApproveRequest,
): Promise<ApproveResponse> {
  if (source === "api") {
    try {
      return await fetchJson<ApproveResponse>(`/api/proposals/${encodeURIComponent(id)}/approve`, {
        method: "POST",
        body: JSON.stringify(body),
      });
    } catch (err) {
      if (!isNetworkError(err)) throw err;
    }
  }
  return offlineStore.approve(id, body);
}

export async function rejectProposal(
  source: DataSource,
  id: string,
  body: RejectRequest = {},
): Promise<RejectResponse> {
  if (source === "api") {
    try {
      return await fetchJson<RejectResponse>(`/api/proposals/${encodeURIComponent(id)}/reject`, {
        method: "POST",
        body: JSON.stringify({
          actor_id: body.actor_id ?? "student",
          chat_id: body.chat_id ?? "local_sim",
          reason: body.reason ?? "User rejected in terminal",
        }),
      });
    } catch (err) {
      if (!isNetworkError(err)) throw err;
    }
  }
  return offlineStore.reject(id);
}

export async function loadOrders(source: DataSource): Promise<OrdersResponse> {
  if (source === "api") {
    try {
      return await fetchJson<OrdersResponse>("/api/orders");
    } catch (err) {
      if (!isNetworkError(err)) throw err;
    }
  }
  return {
    account: { ...offlineStore.orders.account },
    reservations: [...offlineStore.orders.reservations],
    orders: offlineStore.orders.orders.map((o) => ({ ...o })),
    events: [...offlineStore.orders.events],
    fills: [...offlineStore.orders.fills],
    ledger: [...offlineStore.orders.ledger],
  };
}

export async function triggerWorker(
  source: DataSource,
  req: WorkerRunRequest,
): Promise<WorkerRunResponse> {
  if (source === "api") {
    try {
      return await fetchJson<WorkerRunResponse>("/api/worker/run", {
        method: "POST",
        body: JSON.stringify(req),
      });
    } catch (err) {
      if (!isNetworkError(err)) throw err;
    }
  }
  return offlineStore.runWorker(req);
}

export async function toggleHalt(source: DataSource, req: HaltRequest): Promise<HaltResponse> {
  if (source === "api") {
    try {
      return await fetchJson<HaltResponse>("/api/halt", {
        method: "POST",
        body: JSON.stringify(req),
      });
    } catch (err) {
      if (!isNetworkError(err)) throw err;
    }
  }
  return offlineStore.setHalt(req);
}

export async function runStress(source: DataSource, req: StressRequest): Promise<StressResponse> {
  if (source === "api") {
    try {
      return await fetchJson<StressResponse>("/api/stress", {
        method: "POST",
        body: JSON.stringify(req),
      });
    } catch (err) {
      if (!isNetworkError(err)) throw err;
    }
  }
  return computeLocalStress(req);
}

export async function loadExperiment(source: DataSource): Promise<ExperimentResponse> {
  if (source === "api") {
    try {
      return await fetchJson<ExperimentResponse>("/api/experiment");
    } catch (err) {
      if (!isNetworkError(err)) throw err;
    }
  }
  return recordedExperiment as unknown as ExperimentResponse;
}

export async function loadStudy(source: DataSource): Promise<MarketStudy> {
  if (source === "api") {
    try {
      return await fetchJson<MarketStudy>("/api/study");
    } catch (err) {
      if (!isNetworkError(err)) throw err;
    }
  }
  return publishedStudy as MarketStudy;
}

export function formatINR(value: string | number): string {
  const num = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(num)) return `₹${value}`;
  const sign = num < 0 ? "-" : "";
  const formatted = Math.abs(num).toLocaleString("en-IN", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  return `${sign}₹${formatted}`;
}

export function formatIST(isoUtc: string): string {
  const dt = new Date(isoUtc);
  if (Number.isNaN(dt.getTime())) return isoUtc;
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Kolkata",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).formatToParts(dt);
  const get = (t: string) => parts.find((p) => p.type === t)?.value ?? "";
  return `${get("year")}-${get("month")}-${get("day")} ${get("hour")}:${get("minute")}:${get("second")} IST`;
}
