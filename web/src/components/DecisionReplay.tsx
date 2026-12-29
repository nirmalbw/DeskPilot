import { useEffect, useState } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type {
  ApproveResponse,
  Citation,
  OrderIntentItem,
  ProposalDetail,
  ProposalSummary,
  RevealOutcomeResponse,
  RoleReport,
} from "../api/generated";
import {
  type DataSource,
  approveProposal,
  formatINR,
  formatIST,
  loadProposalDetail,
  rejectProposal,
  revealOutcome,
} from "../api/client";
import { DEMO_APPROVAL_TOKENS } from "../api/fixtures";

interface DecisionReplayProps {
  source: DataSource;
  halted: boolean;
  proposals: ProposalSummary[];
  existingOrders: OrderIntentItem[];
  onProposalMutated: () => Promise<void>;
}

function checkOperator(
  claimed: number | string,
  op: Citation["operator"],
  threshold: number | string | null,
  actual: number | string,
): boolean {
  if (threshold === null) return String(claimed) === String(actual);
  const a = Number(actual);
  const t = Number(threshold);
  if (!Number.isFinite(a) || !Number.isFinite(t)) return String(claimed) === String(actual);
  if (op === "<") return a < t;
  if (op === "<=") return a <= t;
  if (op === ">") return a > t;
  if (op === ">=") return a >= t;
  if (op === "==") return a === t;
  return a !== t;
}

function verdictBadgeClass(verdict: string) {
  if (verdict === "PASS") return "badge badge-emerald";
  if (verdict === "VETO") return "badge badge-terracotta";
  return "badge badge-amber";
}

export default function DecisionReplay({
  source,
  halted,
  proposals,
  existingOrders,
  onProposalMutated,
}: DecisionReplayProps) {
  const [selectedId, setSelectedId] = useState<string>(proposals[0]?.proposal_id ?? "");
  const [detail, setDetail] = useState<ProposalDetail | null>(null);
  const [approvalToken, setApprovalToken] = useState<string>("");
  const [selectedEvidenceId, setSelectedEvidenceId] = useState<string | null>(null);
  const [revealed, setRevealed] = useState<Record<string, RevealOutcomeResponse>>({});
  const [approvalFeedback, setApprovalFeedback] = useState<ApproveResponse | null>(null);
  const [statusMessage, setStatusMessage] = useState<{
    tone: "emerald" | "amber" | "terracotta";
    text: string;
  } | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!selectedId && proposals[0]) {
      setSelectedId(proposals[0].proposal_id);
    }
  }, [proposals, selectedId]);

  useEffect(() => {
    let active = true;
    if (!selectedId) return;
    setSelectedEvidenceId(null);
    setApprovalFeedback(null);
    setStatusMessage(null);
    // Token is never returned by GET /api/proposals/{id}; prefill demo token for local testing only.
    setApprovalToken(DEMO_APPROVAL_TOKENS[selectedId] ?? "");
    loadProposalDetail(source, selectedId)
      .then((d) => {
        if (active) setDetail(d);
      })
      .catch((err) => {
        if (active) {
          setStatusMessage({
            tone: "terracotta",
            text: err instanceof Error ? err.message : String(err),
          });
        }
      });
    return () => {
      active = false;
    };
  }, [source, selectedId]);

  const activeReveal = detail ? revealed[detail.proposal_id] ?? null : null;
  const linkedOrder = detail
    ? existingOrders.find((o) => o.proposal_id === detail.proposal_id) ?? null
    : null;
  const knownIntentId = approvalFeedback?.order_intent_id ?? linkedOrder?.order_intent_id ?? null;

  async function handleReveal() {
    if (!detail) return;
    setBusy(true);
    try {
      const outcome = await revealOutcome(source, detail.proposal_id);
      setRevealed((prev) => ({ ...prev, [detail.proposal_id]: outcome }));
    } catch (err) {
      setStatusMessage({
        tone: "terracotta",
        text: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setBusy(false);
    }
  }

  async function handleApprove() {
    if (!detail) return;
    setBusy(true);
    try {
      const res = await approveProposal(source, detail.proposal_id, {
        approval_token: approvalToken.trim(),
        actor_id: "student",
        chat_id: "local_sim",
      });
      setApprovalFeedback(res);
      setStatusMessage({
        tone: res.duplicate ? "amber" : "emerald",
        text: res.duplicate
          ? `DUPLICATE APPROVAL IGNORED — points to original order_intent_id: ${res.order_intent_id}`
          : res.message,
      });
      const updated = await loadProposalDetail(source, detail.proposal_id);
      setDetail(updated);
      await onProposalMutated();
    } catch (err) {
      setStatusMessage({
        tone: "terracotta",
        text: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setBusy(false);
    }
  }

  async function handleReject() {
    if (!detail) return;
    setBusy(true);
    try {
      const res = await rejectProposal(source, detail.proposal_id, {
        actor_id: "student",
        chat_id: "local_sim",
        reason: "Rejected in Research Terminal",
      });
      setStatusMessage({
        tone: "amber",
        text: `Proposal ${res.proposal_id} updated to ${res.state}.`,
      });
      const updated = await loadProposalDetail(source, detail.proposal_id);
      setDetail(updated);
      await onProposalMutated();
    } catch (err) {
      setStatusMessage({
        tone: "terracotta",
        text: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setBusy(false);
    }
  }

  function renderRoleCard(title: string, report: RoleReport, tone: "bull" | "bear") {
    return (
      <article className={`role-card ${tone}`} key={report.role}>
        <div className="row" style={{ justifyContent: "space-between" }}>
          <span
            className="micro"
            style={{ color: tone === "bull" ? "var(--emerald)" : "var(--terracotta)" }}
          >
            {title}
          </span>
          <span
            className={`badge ${
              report.stance === "SUPPORT"
                ? "badge-emerald"
                : report.stance === "OPPOSE"
                  ? "badge-terracotta"
                  : "badge-amber"
            }`}
          >
            {report.stance}
          </span>
        </div>
        <p style={{ margin: 0, fontSize: 13 }}>{report.summary}</p>
        <p style={{ margin: 0, fontSize: 11.5, color: "var(--text-muted)" }}>
          <strong>Invalidation:</strong> {report.invalidation_condition}
        </p>
        <div className="stack" style={{ gap: 6 }}>
          {report.citations.map((c, idx) => {
            const ev = detail?.evidence.find((item) => item.evidence_id === c.evidence_id);
            const verified = ev
              ? checkOperator(c.claimed_value, c.operator, c.threshold, ev.value)
              : false;
            const isActive = selectedEvidenceId === c.evidence_id;
            return (
              <button
                key={`${report.role}-${c.evidence_id}-${idx}`}
                type="button"
                className={`citation-chip ${isActive ? "is-active" : ""}`}
                onClick={() => setSelectedEvidenceId(c.evidence_id)}
                aria-pressed={isActive}
              >
                <span className="row" style={{ justifyContent: "space-between", width: "100%" }}>
                  <span className="mono" style={{ fontSize: 11, color: "var(--amber)" }}>
                    {c.evidence_id}
                  </span>
                  <span
                    className="mono"
                    style={{
                      fontSize: 10.5,
                      color: verified ? "var(--emerald)" : "var(--terracotta)",
                    }}
                  >
                    {c.claimed_value} {c.operator} {c.threshold ?? ev?.value ?? "—"} {c.unit}{" "}
                    {verified ? "✓" : "✕"}
                  </span>
                </span>
                <span style={{ fontSize: 12, color: "var(--text-bone)" }}>{c.claim}</span>
              </button>
            );
          })}
        </div>
      </article>
    );
  }

  const sb = detail?.sizing_breakdown;
  const advEv = detail?.evidence.find((e) => e.metric === "adv_20d_shares");
  const constraints = sb
    ? [
        {
          key: "risk",
          label: "q_risk",
          qty: sb.q_risk,
          desc: `Budget ${formatINR(sb.risk_budget)}`,
        },
        {
          key: "exposure",
          label: "q_exposure",
          qty: sb.q_exposure,
          desc: "10% equity cap",
        },
        {
          key: "cash",
          label: "q_cash",
          qty: sb.q_cash,
          desc: "Available cash",
        },
        {
          key: "liquidity",
          label: "q_liquidity",
          qty: sb.q_liquidity,
          desc: advEv ? `ADV ${Number(advEv.value).toLocaleString("en-IN")}` : "ADV limit",
        },
        {
          key: "portfolio",
          label: "q_portfolio",
          qty: sb.q_portfolio,
          desc: "Portfolio heat cap",
        },
      ]
    : [];
  const maxConstraintQty = Math.max(1, ...constraints.map((c) => c.qty));
  const selectedEvidence =
    detail?.evidence.find((e) => e.evidence_id === selectedEvidenceId) ?? null;
  const maxBuy = detail ? detail.quantity * Number(detail.price_cap) : 0;

  return (
    <div className="stack">
      <div className="view-header">
        <div>
          <h2 className="view-title">Decision Replay</h2>
          <p className="view-lead">
            Time-stamped snapshot up to cutoff only. Future bars remain strictly hidden behind an isolated endpoint until you click Reveal Outcome.
          </p>
        </div>
        <span className="badge badge-amber">Point-in-time locked</span>
      </div>

      {/* Proposal Selector Table */}
      <section className="card" aria-label="Proposal selector">
        <div className="card-title-row">
          <h3 className="card-title">Candidate Proposals</h3>
          <span className="micro">{proposals.length} {proposals.some((p) => !p.is_simulated) ? "AI decision(s) on real prices" : "synthetic snapshot(s)"}</span>
        </div>
        <div className="table-wrap">
          <table className="ledger-table">
            <thead>
              <tr>
                <th>IST Timestamp</th>
                <th>Symbol (Masked)</th>
                <th>Verdict</th>
                <th>Binding</th>
                <th className="num">Qty</th>
                <th className="num">Planned Loss</th>
                <th className="num">Gap Loss</th>
                <th>State</th>
              </tr>
            </thead>
            <tbody>
              {proposals.map((p) => {
                const isSelected = p.proposal_id === selectedId;
                return (
                  <tr
                    key={p.proposal_id}
                    className={`clickable ${isSelected ? "is-selected" : ""}`}
                    onClick={() => setSelectedId(p.proposal_id)}
                    aria-selected={isSelected}
                  >
                    <td className="mono" style={{ whiteSpace: "nowrap" }}>
                      {p.as_of_ist || formatIST(p.as_of_utc)}
                    </td>
                    <td className="mono">
                      <strong>{p.masked_symbol}</strong>{" "}
                      <span className="text-muted">({p.symbol})</span>
                    </td>
                    <td>
                      <span className={verdictBadgeClass(p.ai_verdict)}>{p.ai_verdict}</span>
                    </td>
                    <td>
                      <span className="badge badge-amber">{p.binding_constraint}</span>
                    </td>
                    <td className="num">{p.quantity}</td>
                    <td className="num">{formatINR(p.planned_loss)}</td>
                    <td className="num text-terracotta">{formatINR(p.gap_loss)}</td>
                    <td className="mono" style={{ fontSize: 11 }}>
                      {p.state}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>

      {detail && sb && (
        <>
          {/* Approval & Future Lock Bar */}
          <section className="card">
            <div className="card-title-row">
              <div>
                <div className="row">
                  <h3 className="card-title">
                    {detail.masked_symbol} · {detail.symbol} ({detail.side})
                  </h3>
                  <span className={verdictBadgeClass(detail.ai_verdict)}>{detail.ai_verdict}</span>
                  <span className="badge badge-slate">Variant {detail.variant}</span>
                  <span className="badge">{detail.state}</span>
                </div>
                <div className="micro" style={{ marginTop: 4 }}>
                  Cutoff: {detail.as_of_ist || formatIST(detail.as_of_utc)} · Expires:{" "}
                  {detail.expires_at_ist || formatIST(detail.expires_at_utc)} · p(pos 5d):{" "}
                  {detail.model_probability !== null
                    ? `${(detail.model_probability * 100).toFixed(1)}%`
                    : "N/A"}
                </div>
              </div>
              {detail.is_simulated && <div className="row">
                <label className="micro" htmlFor="approval-token-input" style={{ marginRight: 2 }}>
                  Token:
                </label>
                <input
                  id="approval-token-input"
                  aria-label="Approval token"
                  type="text"
                  className="mono"
                  value={approvalToken}
                  onChange={(e) => setApprovalToken(e.target.value)}
                  placeholder="tok_..."
                  style={{
                    width: 148,
                    padding: "6px 8px",
                    background: "var(--bg-sunken)",
                    border: "1px solid var(--border-strong)",
                    borderRadius: 2,
                    fontSize: 11.5,
                  }}
                />
                <button
                  type="button"
                  className="btn btn-emerald"
                  onClick={handleApprove}
                  disabled={
                    busy ||
                    halted ||
                    !detail.risk_passed ||
                    detail.ai_verdict === "VETO" ||
                    !approvalToken.trim()
                  }
                >
                  {knownIntentId ? "Approve (Test Duplicate)" : "Approve"}
                </button>
                <button
                  type="button"
                  className="btn btn-terracotta"
                  onClick={handleReject}
                  disabled={busy || halted || Boolean(knownIntentId) || detail.state === "REJECTED"}
                >
                  Reject
                </button>
              </div>}
            </div>

            {halted && (
              <div className="callout callout-terracotta" style={{ marginBottom: 12 }}>
                Kill switch is active — approvals are blocked until halted state is cleared.
              </div>
            )}

            {!detail.risk_passed && (
              <div className="callout callout-terracotta" style={{ marginBottom: 12 }}>
                Hard Risk Veto ({detail.reports.risk_manager.reason_codes.join(", ")}) — cannot be overridden by operator or LLM.
              </div>
            )}

            {statusMessage && (
              <div
                role="status"
                className={`callout callout-${statusMessage.tone}`}
                style={{ marginBottom: 12 }}
              >
                {statusMessage.text}
                {approvalFeedback?.duplicate && (
                  <span className="mono" style={{ display: "block", marginTop: 4, fontSize: 12 }}>
                    original order_intent_id: <strong>{approvalFeedback.order_intent_id}</strong> · duplicate=true
                  </span>
                )}
              </div>
            )}

            {/* Future Hidden Block */}
            {!detail.is_simulated ? null : !activeReveal ? (
              <div className="future-lock">
                <div>
                  <div className="mono" style={{ fontWeight: 600, color: "var(--amber)", fontSize: 12.5 }}>
                    FUTURE BAR OUTCOME HIDDEN — click Reveal Outcome to inspect
                  </div>
                  <div className="text-muted" style={{ fontSize: 12, marginTop: 3 }}>
                    Agent roles only received bars through {detail.as_of_ist || formatIST(detail.as_of_utc)}. Subsequent outcome resides behind isolated POST /api/proposals/{detail.proposal_id}/reveal.
                  </div>
                </div>
                <button type="button" className="btn btn-amber" onClick={handleReveal} disabled={busy}>
                  Reveal Outcome
                </button>
              </div>
            ) : (
              <div className="callout callout-emerald">
                <div className="row" style={{ justifyContent: "space-between", marginBottom: 8 }}>
                  <strong className="mono">Realized Outcome (Isolated Endpoint)</strong>
                  <span className="badge badge-slate">
                    POST /api/proposals/{detail.proposal_id}/reveal
                  </span>
                </div>
                <div className="grid-4">
                  <div>
                    <div className="micro">Entry Open</div>
                    <div className="mono" style={{ fontSize: 16, fontWeight: 600 }}>
                      {formatINR(activeReveal.entry_open)}
                    </div>
                  </div>
                  <div>
                    <div className="micro">Exit Open</div>
                    <div className="mono" style={{ fontSize: 16, fontWeight: 600 }}>
                      {formatINR(activeReveal.exit_open)}
                    </div>
                  </div>
                  <div>
                    <div className="micro">Realized Net P&amp;L</div>
                    <div
                      className={`mono ${Number(activeReveal.realized_net_pnl) >= 0 ? "text-emerald" : "text-terracotta"}`}
                      style={{ fontSize: 16, fontWeight: 600 }}
                    >
                      {formatINR(activeReveal.realized_net_pnl)} (
                      {activeReveal.ref_trade_net_ret_5d >= 0 ? "+" : ""}
                      {(activeReveal.ref_trade_net_ret_5d * 100).toFixed(2)}%)
                    </div>
                  </div>
                  <div>
                    <div className="micro">Exit Reason</div>
                    <div className="mono" style={{ fontSize: 12 }}>
                      {activeReveal.exit_reason}
                    </div>
                    <div className="text-muted" style={{ fontSize: 10.5 }}>
                      Revealed {formatIST(activeReveal.revealed_at_utc)}
                    </div>
                  </div>
                </div>
                <p className="text-muted" style={{ margin: "8px 0 0", fontSize: 12 }}>
                  {activeReveal.note}
                </p>
              </div>
            )}
          </section>

          {/* 5-Constraint Sizing Breakdown + Pre-Cutoff Bars */}
          <div className="grid-2">
            <section className="card">
              <div className="card-title-row">
                <h3 className="card-title">Deterministic Sizing (5 Constraints)</h3>
                <span className="badge badge-amber">Binding: {sb.binding_constraint}</span>
              </div>

              <div className="grid-5" style={{ marginBottom: 14 }}>
                {constraints.map((c) => {
                  const isBinding = c.key === sb.binding_constraint;
                  const pct = Math.min(100, Math.round((c.qty / maxConstraintQty) * 100));
                  return (
                    <div key={c.key} className={`constraint-card ${isBinding ? "is-binding" : ""}`}>
                      <div className="micro" style={{ fontSize: 10 }}>
                        {c.label}
                      </div>
                      <div className="mono" style={{ fontSize: 20, fontWeight: 600, marginTop: 2 }}>
                        {c.qty}
                      </div>
                      <div className="bar-track" aria-hidden="true">
                        <div
                          className="bar-fill"
                          style={{ width: `${Math.max(pct, c.qty > 0 ? 4 : 0)}%` }}
                        />
                      </div>
                      <div className="text-muted" style={{ fontSize: 10.5, marginTop: 4 }}>
                        {isBinding ? "BINDING" : c.desc}
                      </div>
                    </div>
                  );
                })}
              </div>

              <div className="grid-4">
                <div className="kpi">
                  <div className="micro">Final Qty</div>
                  <div className="kpi-value text-amber">{sb.q_final}</div>
                  <div className="kpi-sub">Cap {formatINR(detail.price_cap)}</div>
                </div>
                <div className="kpi">
                  <div className="micro">Max Buy</div>
                  <div className="kpi-value">{formatINR(maxBuy)}</div>
                  <div className="kpi-sub">Fees {formatINR(detail.estimated_fees)}</div>
                </div>
                <div className="kpi">
                  <div className="micro">Planned Loss</div>
                  <div className="kpi-value">{formatINR(detail.planned_loss)}</div>
                  <div className="kpi-sub">Stop {formatINR(detail.stop_price)}</div>
                </div>
                <div className="kpi">
                  <div className="micro">Gap Loss</div>
                  <div className="kpi-value text-terracotta">{formatINR(detail.gap_loss)}</div>
                  <div className="kpi-sub">Shock {formatINR(detail.gap_price)}</div>
                </div>
              </div>
              <p className="text-muted" style={{ fontSize: 11.5, margin: "10px 0 0" }}>
                Total cash required: <span className="mono">{formatINR(detail.cash_required)}</span> · Exit policy: {detail.exit_policy}
              </p>
            </section>

            <section className="card">
              <div className="card-title-row">
                <h3 className="card-title">Snapshot Bars Up to Cutoff</h3>
                <span className="micro">{detail.is_simulated ? "t-5 → t0 (no future leakage)" : "Last 30 NSE sessions"}</span>
              </div>
              <figure style={{ margin: 0 }} aria-label="Daily closing prices up to cutoff">
                <div style={{ width: "100%", height: 220 }}>
                  <ResponsiveContainer width="100%" height="100%">
                    <BarChart
                      data={detail.bars_until_cutoff}
                      margin={{ top: 8, right: 8, left: 0, bottom: 0 }}
                    >
                      <CartesianGrid stroke="#26323e" strokeDasharray="3 3" vertical={false} />
                      <XAxis dataKey="date" stroke="#6f7c8a" fontSize={11} fontFamily="IBM Plex Mono" />
                      <YAxis
                        stroke="#6f7c8a"
                        fontSize={11}
                        fontFamily="IBM Plex Mono"
                        domain={["dataMin - 4", "dataMax + 4"]}
                        tickFormatter={(v) => `₹${v}`}
                      />
                      <Tooltip
                        contentStyle={{
                          background: "#0b0f14",
                          border: "1px solid #374757",
                          fontFamily: "IBM Plex Mono",
                          fontSize: 11,
                        }}
                        formatter={(value: number) => [`₹${value.toFixed(2)}`, "Close"]}
                      />
                      <Bar dataKey="close" fill="#e0a458" radius={[2, 2, 0, 0]} isAnimationActive={false} />
                    </BarChart>
                  </ResponsiveContainer>
                </div>
                <figcaption className="micro" style={{ marginTop: 6 }}>
                  Cutoff close bars only · Masked symbol {detail.masked_symbol}
                </figcaption>
              </figure>
            </section>
          </div>

          {/* Clickable Debate Cards */}
          <section className="card">
            <div className="card-title-row">
              <h3 className="card-title">Debate Ledger &amp; Risk Manager</h3>
              <span className="micro">Click any citation to highlight its verified evidence row</span>
            </div>
            <div className="grid-2" style={{ marginBottom: 14 }}>
              {renderRoleCard("Bull Case", detail.reports.bull, "bull")}
              {renderRoleCard("Bear Case", detail.reports.bear, "bear")}
              {detail.reports.bull_rebuttal &&
                renderRoleCard("Bull Rebuttal", detail.reports.bull_rebuttal, "bull")}
              {detail.reports.bear_rebuttal &&
                renderRoleCard("Bear Rebuttal", detail.reports.bear_rebuttal, "bear")}
            </div>

            <article className="role-card risk">
              <div className="row" style={{ justifyContent: "space-between" }}>
                <span className="micro" style={{ color: "var(--amber)" }}>
                  Risk Manager Synthesis
                </span>
                <div className="row">
                  {detail.reports.risk_manager.reason_codes.map((code) => (
                    <span key={code} className="badge">
                      {code}
                    </span>
                  ))}
                  <span className={verdictBadgeClass(detail.reports.risk_manager.verdict)}>
                    {detail.reports.risk_manager.verdict}
                  </span>
                </div>
              </div>
              <p style={{ margin: 0, fontSize: 13 }}>{detail.reports.risk_manager.summary}</p>
              <p style={{ margin: 0, fontSize: 12, color: "var(--text-muted)" }}>
                <strong>Counterargument:</strong> {detail.reports.risk_manager.counterargument}
              </p>
              <div className="grid-2" style={{ gap: 8 }}>
                {detail.reports.risk_manager.citations.map((c, idx) => {
                  const ev = detail.evidence.find((item) => item.evidence_id === c.evidence_id);
                  const verified = ev
                    ? checkOperator(c.claimed_value, c.operator, c.threshold, ev.value)
                    : false;
                  const isActive = selectedEvidenceId === c.evidence_id;
                  return (
                    <button
                      key={`rm-${c.evidence_id}-${idx}`}
                      type="button"
                      className={`citation-chip ${isActive ? "is-active" : ""}`}
                      onClick={() => setSelectedEvidenceId(c.evidence_id)}
                      aria-pressed={isActive}
                    >
                      <span className="row" style={{ justifyContent: "space-between", width: "100%" }}>
                        <span className="mono" style={{ fontSize: 11, color: "var(--amber)" }}>
                          {c.evidence_id}
                        </span>
                        <span
                          className="mono"
                          style={{
                            fontSize: 10.5,
                            color: verified ? "var(--emerald)" : "var(--terracotta)",
                          }}
                        >
                          {c.claimed_value} {c.operator} {c.threshold ?? ev?.value ?? "—"} {c.unit}{" "}
                          {verified ? "✓" : "✕"}
                        </span>
                      </span>
                      <span style={{ fontSize: 12 }}>{c.claim}</span>
                    </button>
                  );
                })}
              </div>
            </article>
          </section>

          {/* Verified Evidence Pack Table */}
          <section className="card" aria-label="Verified evidence pack">
            <div className="card-title-row">
              <h3 className="card-title">Verified Evidence Pack</h3>
              {selectedEvidence ? (
                <span className="badge badge-emerald">
                  Inspecting: {selectedEvidence.evidence_id} ({selectedEvidence.metric})
                </span>
              ) : (
                <span className="micro">Select a citation above to inspect</span>
              )}
            </div>
            <div className="table-wrap">
              <table className="ledger-table">
                <thead>
                  <tr>
                    <th>evidence_id</th>
                    <th>Metric</th>
                    <th className="num">Value</th>
                    <th>Unit</th>
                    <th>Source</th>
                    <th>Cutoff (IST / UTC)</th>
                    <th>Session</th>
                  </tr>
                </thead>
                <tbody>
                  {detail.evidence.map((ev) => {
                    const highlighted = ev.evidence_id === selectedEvidenceId;
                    return (
                      <tr
                        key={ev.evidence_id}
                        className={highlighted ? "is-highlighted" : ""}
                        data-highlighted={highlighted ? "true" : "false"}
                      >
                        <td className="mono">
                          <strong>{ev.evidence_id}</strong>
                        </td>
                        <td className="mono">{ev.metric}</td>
                        <td className="num">{String(ev.value)}</td>
                        <td className="mono text-muted">{ev.unit}</td>
                        <td className="mono text-muted">{ev.source}</td>
                        <td className="mono" style={{ fontSize: 11.5 }}>
                          {formatIST(ev.cutoff_utc)}
                          <div className="text-muted" style={{ fontSize: 10.5 }}>
                            {ev.cutoff_utc}
                          </div>
                        </td>
                        <td className="mono">t{ev.relative_session === 0 ? "0" : ev.relative_session}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}
    </div>
  );
}
