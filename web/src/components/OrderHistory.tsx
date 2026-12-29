import { useState } from "react";
import type { OrdersResponse, WorkerRunResponse } from "../api/generated";
import { type DataSource, formatINR, formatIST, triggerWorker } from "../api/client";

interface OrderHistoryProps {
  source: DataSource;
  orders: OrdersResponse | null;
  live?: boolean;
  onRefreshOrders: () => Promise<void>;
}

function stateBadge(state: string) {
  if (state === "FILLED") return "badge badge-emerald";
  if (state === "UNKNOWN_OUTCOME" || state === "FROZEN_MANUAL_REVIEW" || state === "REJECTED") {
    return "badge badge-terracotta";
  }
  return "badge badge-amber";
}

export default function OrderHistory({ source, orders, live = false, onRefreshOrders }: OrderHistoryProps) {
  const [workerResult, setWorkerResult] = useState<WorkerRunResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  if (!orders) {
    return <div className="card text-muted mono">Loading order ledger &amp; reconciliation state…</div>;
  }

  async function runCycle(simulateCrash: boolean) {
    setBusy(true);
    setError(null);
    try {
      const res = await triggerWorker(source, { simulate_crash_after_broker_accept: simulateCrash });
      setWorkerResult(res);
      await onRefreshOrders();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  const reservedCash = orders.reservations
    .filter((r) => r.status === "ACTIVE")
    .reduce((sum, r) => sum + Number(r.amount), 0);

  return (
    <div className="stack">
      <div className="view-header">
        <div>
          <h2 className="view-title">Order History &amp; Recovery</h2>
          <p className="view-lead">
            End-to-end audit trace from proposal through cash reservation, order intent, paper broker execution, fills, and ledger entries.
          </p>
        </div>
        {!live && (
          <div className="row">
            <button type="button" className="btn btn-emerald" disabled={busy} onClick={() => runCycle(false)}>
              Run Worker
            </button>
            <button type="button" className="btn btn-terracotta" disabled={busy} onClick={() => runCycle(true)}>
              Simulate Crash After Broker Accept
            </button>
          </div>
        )}
      </div>

      {error && <div className="callout callout-terracotta">{error}</div>}
      {workerResult && (
        <div
          role="status"
          className={`callout ${workerResult.crash_simulated ? "callout-terracotta" : "callout-emerald"}`}
        >
          <strong className="mono">
            Worker Cycle — {workerResult.crash_simulated ? "CRASH SIMULATED" : "RECONCILED"}
          </strong>
          {workerResult.detail && <div style={{ marginTop: 4 }}>{workerResult.detail}</div>}
          <div className="mono" style={{ fontSize: 11.5, marginTop: 4 }}>
            processed_intents=[{workerResult.processed_intents.join(", ") || "none"}] ·
            broker_order_count={workerResult.broker_order_count}
          </div>
        </div>
      )}

      {/* Account Cash Summary */}
      <section className="grid-4" aria-label="Account cash summary">
        <div className="kpi">
          <div className="micro">Ledger Cash</div>
          <div className="kpi-value">{formatINR(orders.account.cash)}</div>
          <div className="kpi-sub">Account {orders.account.account_id}</div>
        </div>
        <div className="kpi">
          <div className="micro">Reserved Cash</div>
          <div className="kpi-value text-amber">{formatINR(reservedCash)}</div>
          <div className="kpi-sub">{orders.reservations.length} reservation(s)</div>
        </div>
        <div className="kpi">
          <div className="micro">Available Cash</div>
          <div className="kpi-value">{formatINR(orders.account.available_cash)}</div>
          <div className="kpi-sub">After active holds</div>
        </div>
        <div className="kpi">
          <div className="micro">Paper Equity</div>
          <div className="kpi-value text-emerald">{formatINR(orders.account.equity)}</div>
          <div className="kpi-sub">Mode {orders.account.mode}</div>
        </div>
      </section>

      {/* Order Traces */}
      <section className="stack">
        {orders.orders.length === 0 ? (
          <div className="card text-muted mono">
            {live
              ? "No orders yet. Orders appear here when the AI agents approve a trade."
              : "No order intents yet. Approve a proposal in Decision Replay, or click Simulate Crash After Broker Accept to run a recovery cycle."}
          </div>
        ) : (
          orders.orders.map((ord) => {
            const ordEvents = orders.events.filter((e) => e.order_intent_id === ord.order_intent_id);
            const ordFills = orders.fills.filter((f) => f.order_intent_id === ord.order_intent_id);
            const ordResv = orders.reservations.filter((r) => r.proposal_id === ord.proposal_id);
            const dupCount = ordEvents.filter((e) => /duplicate/i.test(e.detail)).length;

            return (
              <article className="card" key={ord.order_intent_id}>
                <div className="card-title-row">
                  <div>
                    <div className="row">
                      <h3 className="card-title">
                        {ord.symbol} · {ord.side} {ord.quantity} @ {formatINR(ord.price_cap)}
                      </h3>
                      <span className={stateBadge(ord.state)}>{ord.state}</span>
                      {dupCount > 0 && (
                        <span className="badge badge-amber">
                          {dupCount} Duplicate Callback{dupCount > 1 ? "s" : ""} → {ord.order_intent_id}
                        </span>
                      )}
                    </div>
                    <div className="micro" style={{ marginTop: 4 }}>
                      intent: {ord.order_intent_id} · client_order_id: {ord.client_order_id} · broker:{" "}
                      {ord.broker_order_id ?? "none"} · filled: {ord.filled_qty}/{ord.quantity}
                      {ord.avg_fill_price ? ` @ ${formatINR(ord.avg_fill_price)}` : ""}
                    </div>
                  </div>
                  <div className="num">
                    <div className="micro">Reservation</div>
                    <div className="mono">
                      {ordResv[0] ? `${formatINR(ordResv[0].amount)} (${ordResv[0].status})` : "—"}
                    </div>
                  </div>
                </div>

                {ord.error_message && (
                  <div className="callout callout-terracotta" style={{ marginBottom: 12 }}>
                    {ord.error_message}
                  </div>
                )}

                <ol className="timeline">
                  {ordEvents.map((ev) => {
                    const tone =
                      ev.to_state === "FILLED"
                        ? "status-ok"
                        : ev.to_state === "UNKNOWN_OUTCOME" || ev.to_state === "REJECTED"
                          ? "status-error"
                          : "status-warn";
                    return (
                      <li key={String(ev.event_id)} className={`timeline-item ${tone}`}>
                        <span className="mono" style={{ fontWeight: 600 }}>
                          {ev.from_state ? `${ev.from_state} → ${ev.to_state}` : ev.to_state}
                        </span>
                        <div>
                          <span>{ev.detail}</span>{" "}
                          <span className="mono text-muted" style={{ fontSize: 11 }}>
                            ({formatIST(ev.created_at_utc)})
                          </span>
                        </div>
                      </li>
                    );
                  })}
                  {ordFills.map((f) => (
                    <li key={f.fill_id} className="timeline-item status-ok">
                      <span className="mono" style={{ fontWeight: 600 }}>
                        Fill {f.broker_fill_id}
                      </span>
                      <div className="mono">
                        {f.quantity} @ {formatINR(f.fill_price)} · fees {formatINR(f.fees)}
                      </div>
                    </li>
                  ))}
                </ol>
              </article>
            );
          })
        )}
      </section>

      {/* Order Events & Ledger Entries */}
      <div className="grid-2">
        <section className="card">
          <div className="card-title-row">
            <h3 className="card-title">Order &amp; Reconciliation Events</h3>
            <span className="micro">{orders.events.length} logged</span>
          </div>
          <div className="table-wrap">
            <table className="ledger-table">
              <thead>
                <tr>
                  <th>Time (IST)</th>
                  <th>Transition</th>
                  <th>Intent</th>
                  <th>Detail</th>
                </tr>
              </thead>
              <tbody>
                {orders.events.length === 0 ? (
                  <tr>
                    <td colSpan={4} className="text-muted mono">
                      No events recorded yet.
                    </td>
                  </tr>
                ) : (
                  orders.events.map((ev) => (
                    <tr key={String(ev.event_id)}>
                      <td className="mono" style={{ whiteSpace: "nowrap", fontSize: 11 }}>
                        {formatIST(ev.created_at_utc)}
                      </td>
                      <td>
                        <span className={stateBadge(ev.to_state)}>{ev.to_state}</span>
                      </td>
                      <td className="mono" style={{ fontSize: 11 }}>
                        {ev.order_intent_id}
                      </td>
                      <td style={{ fontSize: 12 }}>{ev.detail}</td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </section>

        <section className="card">
          <div className="card-title-row">
            <h3 className="card-title">Cash Ledger Entries</h3>
            <span className="micro">{orders.ledger.length} entries</span>
          </div>
          <div className="table-wrap">
            <table className="ledger-table">
              <thead>
                <tr>
                  <th>ID</th>
                  <th>Type</th>
                  <th className="num">Cash Δ</th>
                  <th className="num">Reserved Δ</th>
                  <th className="num">Shares Δ</th>
                  <th>Note</th>
                </tr>
              </thead>
              <tbody>
                {orders.ledger.map((entry) => (
                  <tr key={String(entry.entry_id)}>
                    <td className="mono text-muted">{entry.entry_id}</td>
                    <td className="mono" style={{ fontSize: 11 }}>
                      {entry.entry_type}
                    </td>
                    <td
                      className={`num ${Number(entry.cash_delta) < 0 ? "text-terracotta" : Number(entry.cash_delta) > 0 ? "text-emerald" : "text-muted"}`}
                    >
                      {formatINR(entry.cash_delta)}
                    </td>
                    <td className="num text-amber">{formatINR(entry.reserved_delta)}</td>
                    <td className="num">{entry.shares_delta}</td>
                    <td style={{ fontSize: 12 }}>{entry.note}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      </div>
    </div>
  );
}
