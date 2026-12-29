import { useCallback, useEffect, useState } from "react";
import type { AutopilotStatus } from "../api/generated";
import { controlAutopilot, formatINR, loadAutopilot } from "../api/client";

const REFRESH_MS = 5000;

const TREND_LABEL = { BUY: "Up, can buy", HOLD: "Up, hold only", DOWN: "Down, avoid" };

function outcomeBadge(outcome: string) {
  if (outcome === "PASS") return "badge badge-emerald";
  if (outcome === "VETO" || outcome === "ERROR") return "badge badge-terracotta";
  return "badge badge-amber";
}

function pnlClass(value: string) {
  return Number(value) >= 0 ? "text-emerald" : "text-terracotta";
}

export default function AutopilotView({ onUpdate }: { onUpdate: () => Promise<void> }) {
  const [status, setStatus] = useState<AutopilotStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(async () => {
    try {
      setStatus(await loadAutopilot());
      setError(null);
      await onUpdate();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, [onUpdate]);

  useEffect(() => {
    void refresh();
    const timer = setInterval(() => void refresh(), REFRESH_MS);
    return () => clearInterval(timer);
  }, [refresh]);

  async function send(body: { enabled?: boolean; scan_now?: boolean }) {
    setBusy(true);
    try {
      setStatus(await controlAutopilot(body));
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  if (!status) {
    return <div className="card mono">{error ?? "Connecting to the autopilot…"}</div>;
  }
  const account = status.account;

  return (
    <div className="stack">
      <div className="view-header">
        <div>
          <h2 className="view-title">AI Autopilot</h2>
          <p className="view-lead">
            The agents choose trades on real NSE prices using MegaBull virtual money. Code sets
            position sizes, stops and loss limits.
          </p>
        </div>
        <div className="row">
          <button
            type="button"
            className="btn"
            disabled={busy || !status.enabled}
            onClick={() => void send({ scan_now: true })}
          >
            Scan now
          </button>
          <button
            type="button"
            className={`btn ${status.enabled ? "btn-amber" : "btn-emerald"}`}
            disabled={busy}
            onClick={() => void send({ enabled: !status.enabled })}
          >
            {status.enabled ? "Pause new trades" : "Resume new trades"}
          </button>
        </div>
      </div>

      {(error ?? status.last_error) && (
        <div role="alert" className="callout callout-terracotta">
          {error ?? status.last_error}
        </div>
      )}
      <div role="status" className="callout callout-emerald">
        <strong>{status.enabled ? status.activity : "New trades paused; exits still run"}</strong> ·
        Market {status.market_open ? "open" : "closed"} · {status.model} · Updated{" "}
        {status.last_update_ist ?? "never"}
      </div>

      {account && (
        <section className="grid-4" aria-label="Virtual account">
          <div className="kpi">
            <div className="micro">Virtual Equity</div>
            <div className="kpi-value">{formatINR(account.equity)}</div>
          </div>
          <div className="kpi">
            <div className="micro">Available</div>
            <div className="kpi-value">{formatINR(account.available)}</div>
          </div>
          <div className="kpi">
            <div className="micro">Open P&amp;L</div>
            <div className={`kpi-value ${pnlClass(account.unrealized_pnl)}`}>
              {formatINR(account.unrealized_pnl)}
            </div>
          </div>
          <div className="kpi">
            <div className="micro">Loss Today</div>
            <div className="kpi-value">{(account.daily_loss_pct * 100).toFixed(2)}%</div>
            <div className="kpi-sub">New trades stop at 2%</div>
          </div>
        </section>
      )}

      <div className="grid-2">
        <section className="card" aria-label="Live prices">
          <h3 className="card-title">Live Prices</h3>
          <div className="table-wrap">
            <table className="ledger-table">
              <thead>
                <tr>
                  <th>Stock</th>
                  <th className="num">Price</th>
                  <th className="num">Trend</th>
                </tr>
              </thead>
              <tbody>
                {status.prices.map((p) => (
                  <tr key={p.symbol}>
                    <td className="mono">{p.symbol}</td>
                    <td className="num">{formatINR(p.price)}</td>
                    <td className="num">
                      {p.symbol in status.signals ? TREND_LABEL[status.signals[p.symbol]] : "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
        <section className="card" aria-label="Open positions">
          <h3 className="card-title">Open Positions</h3>
          {status.positions.length === 0 ? (
            <p className="text-muted">No open positions.</p>
          ) : (
            <div className="table-wrap">
              <table className="ledger-table">
                <thead>
                  <tr>
                    <th>Stock</th>
                    <th className="num">Qty</th>
                    <th className="num">Average</th>
                    <th className="num">Last</th>
                    <th className="num">Stop</th>
                    <th className="num">P&amp;L</th>
                  </tr>
                </thead>
                <tbody>
                  {status.positions.map((p, index) => (
                    <tr key={`${p.symbol}-${index}`}>
                      <td className="mono">{p.symbol}</td>
                      <td className="num">{p.quantity}</td>
                      <td className="num">{formatINR(p.avg_price)}</td>
                      <td className="num">{formatINR(p.last_price)}</td>
                      <td className="num">{p.stop_price ? formatINR(p.stop_price) : "—"}</td>
                      <td className={`num ${pnlClass(p.unrealized_pnl)}`}>
                        {formatINR(p.unrealized_pnl)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      </div>

      <section className="card" aria-label="Agent decisions">
        <h3 className="card-title">Agent Decisions</h3>
        {status.decisions.length === 0 ? (
          <p className="text-muted">No decisions yet.</p>
        ) : (
          <div className="table-wrap">
            <table className="ledger-table">
              <thead>
                <tr>
                  <th>Time</th>
                  <th>Stock</th>
                  <th>Decision</th>
                  <th>Order</th>
                  <th>Reason</th>
                </tr>
              </thead>
              <tbody>
                {status.decisions.map((d, index) => (
                  <tr key={`${d.at_ist}-${d.symbol}-${index}`}>
                    <td className="mono">{d.at_ist}</td>
                    <td className="mono">{d.symbol}</td>
                    <td>
                      <span className={outcomeBadge(d.outcome)}>{d.outcome}</span>
                    </td>
                    <td className="mono">{d.outcome === "PASS" || d.outcome === "EXIT" ? d.order_state : "—"}</td>
                    <td>{d.reason}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="card" aria-label="Activity log">
        <h3 className="card-title">Activity</h3>
        {status.log.map((entry, index) => (
          <div key={`${entry.at_ist}-${index}`} className="mono" style={{ fontSize: 12 }}>
            {entry.at_ist} · {entry.message}
          </div>
        ))}
      </section>
    </div>
  );
}
