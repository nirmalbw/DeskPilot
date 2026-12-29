import { useMemo, useState } from "react";
import {
  CartesianGrid,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type {
  BacktestSummary,
  DisagreementCase,
  ExperimentResponse,
  SeriesKey,
  Variant,
} from "../api/generated";
import { formatINR } from "../api/client";

interface ExperimentComparisonProps {
  experiment: ExperimentResponse | null;
  error?: string | null;
}

const SERIES_META: { key: SeriesKey; label: string; color: string; dash?: string }[] = [
  { key: "A", label: "A · Quant + Risk", color: "#9aa6b2" },
  { key: "B", label: "B · Single AI", color: "#7aa2c4" },
  { key: "C", label: "C · Debate (no reb.)", color: "#e0a458" },
  { key: "D", label: "D · Debate + Rebuttal", color: "#2ea87f" },
  { key: "BNH", label: "Equal-Weight B&H", color: "#d95d4b", dash: "4 3" },
  { key: "RANDOM", label: "Random Filter", color: "#6f7c8a", dash: "2 3" },
];

function summaryForKey(exp: ExperimentResponse, key: SeriesKey): BacktestSummary {
  if (key === "BNH") return exp.equal_weight_buy_and_hold;
  if (key === "RANDOM") return exp.random_filter_baseline;
  return exp.variants[key];
}

function impactBadge(impact: DisagreementCase["impact"]) {
  if (impact === "helped_avoid_loss" || impact === "helped_took_winner") {
    return "badge badge-emerald";
  }
  if (impact === "hurt_missed_winner" || impact === "hurt_took_loss") {
    return "badge badge-terracotta";
  }
  return "badge badge-amber";
}

export default function ExperimentComparison({ experiment, error }: ExperimentComparisonProps) {
  const [active, setActive] = useState<Record<SeriesKey, boolean>>({
    A: true,
    B: true,
    C: true,
    D: true,
    BNH: true,
    RANDOM: false,
  });
  const [selectedCase, setSelectedCase] = useState<DisagreementCase | null>(null);

  const merged = useMemo(() => {
    if (!experiment) return { equity: [], drawdown: [] };
    const dateSet = new Set<string>();
    for (const s of SERIES_META) {
      for (const pt of summaryForKey(experiment, s.key).equity_curve) {
        dateSet.add(pt.session_date);
      }
    }
    const dates = [...dateSet].sort();
    const eqMaps = Object.fromEntries(
      SERIES_META.map((s) => [
        s.key,
        new Map(summaryForKey(experiment, s.key).equity_curve.map((p) => [p.session_date, p.equity])),
      ]),
    ) as Record<SeriesKey, Map<string, number>>;
    const ddMaps = Object.fromEntries(
      SERIES_META.map((s) => [
        s.key,
        new Map(
          summaryForKey(experiment, s.key).equity_curve.map((p) => [
            p.session_date,
            // Positive drawdown magnitude (%) matching backtest.py & metrics.py: (peak - equity) / peak
            Number((p.drawdown * 100).toFixed(2)),
          ]),
        ),
      ]),
    ) as Record<SeriesKey, Map<string, number>>;

    return {
      equity: dates.map((session_date) => ({
        session_date,
        A: eqMaps.A.get(session_date),
        B: eqMaps.B.get(session_date),
        C: eqMaps.C.get(session_date),
        D: eqMaps.D.get(session_date),
        BNH: eqMaps.BNH.get(session_date),
        RANDOM: eqMaps.RANDOM.get(session_date),
      })),
      drawdown: dates.map((session_date) => ({
        session_date,
        A: ddMaps.A.get(session_date),
        B: ddMaps.B.get(session_date),
        C: ddMaps.C.get(session_date),
        D: ddMaps.D.get(session_date),
        BNH: ddMaps.BNH.get(session_date),
        RANDOM: ddMaps.RANDOM.get(session_date),
      })),
    };
  }, [experiment]);

  if (error) {
    return (
      <div className="callout callout-terracotta">
        <strong>Experiment artifact unavailable:</strong> {error}
      </div>
    );
  }

  if (!experiment) {
    return <div className="card text-muted mono">Loading experiment comparison artifact…</div>;
  }

  function toggleSeries(key: SeriesKey) {
    setActive((prev) => ({ ...prev, [key]: !prev[key] }));
  }

  const comparisons = [
    { key: "D - B", data: experiment.primary_comparison },
    { key: "D - C", data: experiment.rebuttal_comparison },
  ];
  const anySpansZero = comparisons.some((c) => c.data.spans_zero);

  return (
    <div className="stack">
      <div className="view-header">
        <div>
          <h2 className="view-title">Experiment Comparison</h2>
          <p className="view-lead">
            Provider <span className="mono">{experiment.provider_name}</span> · Risk-free rate{" "}
            <span className="mono">{(experiment.manifest.risk_free_annual * 100).toFixed(2)}%</span> p.a. ·{" "}
            <span className="mono">{experiment.manifest.candidate_count}</span> candidates · peak RAM{" "}
            <span className="mono">{experiment.manifest.peak_ram_mb.toFixed(1)} MB</span>
          </p>
        </div>
        {experiment.is_synthetic && <span className="badge badge-amber">SYNTHETIC FIXTURE</span>}
      </div>

      {/* Honest Uncertainty Banner */}
      <div className="callout callout-amber" role="note">
        <strong>Statistical Honesty Notice:</strong> {experiment.disclaimer}
        {experiment.is_simulated && (
          <div style={{ marginTop: 4 }}>
            The agents in this run follow a script, so it checks the machinery. It cannot show whether debate helps.
          </div>
        )}
        {anySpansZero && (
          <div style={{ marginTop: 4 }}>
            Paired moving-block bootstrap CI spans zero — insufficient statistical evidence to claim Debate (D) outperforms B or C.
          </div>
        )}
      </div>

      {/* Variant Toggles */}
      <section className="card" aria-label="Series toggles">
        <div className="row">
          <span className="micro" style={{ marginRight: 6 }}>
            Toggle series:
          </span>
          {SERIES_META.map((s) => (
            <button
              key={s.key}
              type="button"
              className="toggle-pill"
              aria-pressed={active[s.key]}
              onClick={() => toggleSeries(s.key)}
            >
              <span
                className="swatch"
                style={{ background: s.color, opacity: active[s.key] ? 1 : 0.3 }}
              />
              {s.label}
            </button>
          ))}
        </div>
      </section>

      {/* Synchronized Equity & Drawdown Curves */}
      <div className="grid-2">
        <section className="card">
          <div className="card-title-row">
            <h3 className="card-title">Equity Curve (INR)</h3>
            <span className="micro">
              {experiment.manifest.bt_start} → {experiment.manifest.bt_end}
            </span>
          </div>
          <figure style={{ margin: 0 }} aria-label="Synchronized equity curves">
            <div style={{ width: "100%", height: 250 }}>
              <ResponsiveContainer width="100%" height="100%">
                <LineChart
                  data={merged.equity}
                  syncId="experiment-curves"
                  margin={{ top: 8, right: 12, left: 4, bottom: 0 }}
                >
                  <CartesianGrid stroke="#26323e" strokeDasharray="3 3" vertical={false} />
                  <XAxis dataKey="session_date" stroke="#6f7c8a" fontSize={10.5} fontFamily="IBM Plex Mono" />
                  <YAxis
                    stroke="#6f7c8a"
                    fontSize={10.5}
                    fontFamily="IBM Plex Mono"
                    domain={["auto", "auto"]}
                    tickFormatter={(v) => `₹${(v / 1000).toFixed(0)}k`}
                  />
                  <Tooltip
                    contentStyle={{
                      background: "#0b0f14",
                      border: "1px solid #374757",
                      fontFamily: "IBM Plex Mono",
                      fontSize: 11,
                    }}
                    formatter={(val: number, name: string) => [formatINR(val), name]}
                  />
                  {SERIES_META.filter((s) => active[s.key]).map((s) => (
                    <Line
                      key={s.key}
                      type="monotone"
                      dataKey={s.key}
                      name={s.label}
                      stroke={s.color}
                      strokeWidth={s.key === "D" ? 2.4 : 1.7}
                      strokeDasharray={s.dash}
                      dot={false}
                      isAnimationActive={false}
                    />
                  ))}
                </LineChart>
              </ResponsiveContainer>
            </div>
            <figcaption className="micro" style={{ marginTop: 6 }}>
              Synchronized hover crosshair with drawdown chart
            </figcaption>
          </figure>
        </section>

        <section className="card">
          <div className="card-title-row">
            <h3 className="card-title">Drawdown Magnitude (%)</h3>
            <span className="micro">(peak − equity) / peak</span>
          </div>
          <figure style={{ margin: 0 }} aria-label="Synchronized drawdown curves">
            <div style={{ width: "100%", height: 250 }}>
              <ResponsiveContainer width="100%" height="100%">
                <LineChart
                  data={merged.drawdown}
                  syncId="experiment-curves"
                  margin={{ top: 8, right: 12, left: 4, bottom: 0 }}
                >
                  <CartesianGrid stroke="#26323e" strokeDasharray="3 3" vertical={false} />
                  <XAxis dataKey="session_date" stroke="#6f7c8a" fontSize={10.5} fontFamily="IBM Plex Mono" />
                  <YAxis
                    stroke="#6f7c8a"
                    fontSize={10.5}
                    fontFamily="IBM Plex Mono"
                    tickFormatter={(v) => `${v}%`}
                  />
                  <ReferenceLine y={0} stroke="#374757" />
                  <Tooltip
                    contentStyle={{
                      background: "#0b0f14",
                      border: "1px solid #374757",
                      fontFamily: "IBM Plex Mono",
                      fontSize: 11,
                    }}
                    formatter={(val: number, name: string) => [`${val.toFixed(2)}%`, name]}
                  />
                  {SERIES_META.filter((s) => active[s.key]).map((s) => (
                    <Line
                      key={s.key}
                      type="monotone"
                      dataKey={s.key}
                      name={s.label}
                      stroke={s.color}
                      strokeWidth={s.key === "D" ? 2.4 : 1.7}
                      strokeDasharray={s.dash}
                      dot={false}
                      isAnimationActive={false}
                    />
                  ))}
                </LineChart>
              </ResponsiveContainer>
            </div>
            <figcaption className="micro" style={{ marginTop: 6 }}>
              Positive drawdown magnitude matching backend backtest.py
            </figcaption>
          </figure>
        </section>
      </div>

      {/* Paired Moving-Block Bootstrap CIs */}
      <section className="card" aria-label="Paired moving-block bootstrap confidence intervals">
        <div className="card-title-row">
          <h3 className="card-title">Paired Moving-Block Bootstrap CIs (95%)</h3>
          <span className="micro">{experiment.manifest.block_length_rationale}</span>
        </div>
        <div className="grid-2">
          {comparisons.map(({ key, data }) => (
            <div className="card-sunken" key={key}>
              <div className="row" style={{ justifyContent: "space-between", marginBottom: 6 }}>
                <span className="mono" style={{ fontSize: 14, fontWeight: 600 }}>
                  {key} {data.predeclared ? "(Primary)" : "(Exploratory)"}
                </span>
                <span className={`badge ${data.spans_zero ? "badge-amber" : "badge-emerald"}`}>
                  {data.spans_zero ? "Spans zero — inconclusive" : "Excludes zero"}
                </span>
              </div>
              <div className="text-muted" style={{ fontSize: 12, marginBottom: 8 }}>
                {data.label}
              </div>
              <div className="grid-3" style={{ gap: 8, marginBottom: 8 }}>
                <div>
                  <div className="micro">Mean Diff</div>
                  <div className="mono" style={{ fontWeight: 600 }}>
                    {data.mean_diff >= 0 ? "+" : ""}
                    {(data.mean_diff * 10000).toFixed(2)} bps/d
                  </div>
                </div>
                <div>
                  <div className="micro">95% CI</div>
                  <div className="mono" style={{ fontWeight: 600 }}>
                    [{(data.ci_low * 10000).toFixed(2)}, {(data.ci_high * 10000).toFixed(2)}] bps
                  </div>
                </div>
                <div>
                  <div className="micro">Config</div>
                  <div className="mono" style={{ fontSize: 11.5 }}>
                    b={data.block_length} · n={data.n_obs} · {data.n_boot} boot
                  </div>
                </div>
              </div>
              <p style={{ margin: 0, fontSize: 12, color: "var(--amber)" }}>
                {data.spans_zero
                  ? "CI spans zero — do NOT claim superiority."
                  : "CI excludes zero on this sample; still verify on uncontaminated out-of-sample holdout."}
              </p>
            </div>
          ))}
        </div>
      </section>

      {/* Metrics Comparison Table */}
      <section className="card">
        <div className="card-title-row">
          <h3 className="card-title">Performance, Grounding &amp; Systems Telemetry</h3>
          <span className="micro">
            Sharpe rf={(experiment.manifest.risk_free_annual * 100).toFixed(2)}% ·{" "}
            {experiment.manifest.sessions_per_year} sessions/yr
          </span>
        </div>
        <div className="table-wrap">
          <table className="ledger-table">
            <thead>
              <tr>
                <th>Variant</th>
                <th className="num">Mean bps/d</th>
                <th className="num">Ann. Vol</th>
                <th className="num">Sharpe</th>
                <th className="num">Max DD</th>
                <th className="num">Turnover</th>
                <th className="num">Exposure</th>
                <th className="num">Fill %</th>
                <th className="num">Trades</th>
                <th className="num">Cite Acc</th>
                <th className="num">Schema Fail</th>
                <th className="num">Unsup.</th>
                <th className="num">Veto #</th>
                <th className="num">p50/p95 ms</th>
                <th className="num">Tokens in/out</th>
                <th className="num">Fresh/Cache</th>
              </tr>
            </thead>
            <tbody>
              {SERIES_META.filter((s) => active[s.key]).map((s) => {
                const m = summaryForKey(experiment, s.key).metrics;
                const tel =
                  s.key === "BNH" || s.key === "RANDOM"
                    ? null
                    : experiment.telemetry[s.key as Variant];
                return (
                  <tr key={s.key}>
                    <td className="mono" style={{ whiteSpace: "nowrap" }}>
                      <strong>{s.label}</strong>
                    </td>
                    <td className="num">{(m.mean_daily_return * 10000).toFixed(2)}</td>
                    <td className="num">{(m.annualized_vol * 100).toFixed(2)}%</td>
                    <td className="num">{m.sharpe.toFixed(2)}</td>
                    <td className="num text-terracotta">{(m.max_drawdown * 100).toFixed(2)}%</td>
                    <td className="num">
                      {m.turnover !== undefined ? `${m.turnover.toFixed(2)}×` : "—"}
                    </td>
                    <td className="num">
                      {m.avg_exposure_fraction !== undefined
                        ? `${(m.avg_exposure_fraction * 100).toFixed(1)}%`
                        : "—"}
                    </td>
                    <td className="num">
                      {m.fill_rate !== undefined ? `${(m.fill_rate * 100).toFixed(1)}%` : "—"}
                    </td>
                    <td className="num">{m.trade_count ?? "—"}</td>
                    <td className="num">
                      {tel && tel.citation_accuracy !== null
                        ? `${(tel.citation_accuracy * 100).toFixed(1)}%`
                        : "—"}
                    </td>
                    <td className="num">{tel ? tel.schema_failures : "—"}</td>
                    <td className="num">{tel ? tel.unsupported_claims : "—"}</td>
                    <td className="num">{tel ? tel.veto_count : "—"}</td>
                    <td className="num">
                      {tel ? `${tel.p50_latency_ms.toFixed(1)}/${tel.p95_latency_ms.toFixed(1)}` : "—"}
                    </td>
                    <td className="num">
                      {tel ? `${tel.tokens_in}/${tel.tokens_out}` : "—"}
                    </td>
                    <td className="num">
                      {tel ? `${tel.fresh_calls}/${tel.cache_hits}` : "—"}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>

      {/* Disagreement Ledger */}
      <section className="card">
        <div className="card-title-row">
          <div>
            <h3 className="card-title">Debate Disagreements (D vs B)</h3>
            <div className="micro" style={{ marginTop: 2 }}>
              Avoided: {experiment.candidate_outcomes.avoided_losses_d} · Missed:{" "}
              {experiment.candidate_outcomes.missed_winners_d} · Hurt count:{" "}
              {experiment.candidate_outcomes.debate_hurt_count} · Net:{" "}
              {experiment.candidate_outcomes.net_avoided_minus_missed}
            </div>
          </div>
          <span className="badge badge-amber">Synthetic Fixture</span>
        </div>
        <div className="table-wrap">
          <table className="ledger-table">
            <thead>
              <tr>
                <th>Date</th>
                <th>Symbol</th>
                <th>Snapshot</th>
                <th>B Verdict</th>
                <th>D Verdict</th>
                <th>Impact</th>
                <th className="num">Ref 5d Net Ret</th>
              </tr>
            </thead>
            <tbody>
              {experiment.disagreements.length === 0 && (
                <tr>
                  <td colSpan={7} className="text-muted">
                    None. B and D gave the same verdict on every trade, so their lines overlap in the charts above.
                  </td>
                </tr>
              )}
              {experiment.disagreements.map((d) => {
                const isSel = selectedCase?.snapshot_id === d.snapshot_id;
                return (
                  <tr
                    key={d.snapshot_id}
                    className={`clickable ${isSel ? "is-selected" : ""}`}
                    onClick={() => setSelectedCase(d)}
                  >
                    <td className="mono">{d.session_date}</td>
                    <td className="mono">
                      <strong>{d.masked_symbol}</strong>
                    </td>
                    <td className="mono text-muted" style={{ fontSize: 11 }}>
                      {d.snapshot_id}
                    </td>
                    <td className="mono">{d.b_verdict}</td>
                    <td className="mono">
                      <strong>{d.d_verdict}</strong>
                    </td>
                    <td>
                      <span className={impactBadge(d.impact)}>{d.impact.replace(/_/g, " ")}</span>
                    </td>
                    <td
                      className={`num ${d.ref_trade_net_ret_5d >= 0 ? "text-emerald" : "text-terracotta"}`}
                    >
                      {d.ref_trade_net_ret_5d >= 0 ? "+" : ""}
                      {(d.ref_trade_net_ret_5d * 100).toFixed(2)}%
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        {selectedCase && (
          <div className="callout callout-amber" style={{ marginTop: 12 }}>
            <strong className="mono">
              {selectedCase.snapshot_id} · {selectedCase.masked_symbol} ({selectedCase.session_date}) —{" "}
              {selectedCase.is_synthetic ? "SYNTHETIC" : "LIVE"}
            </strong>
            <div style={{ marginTop: 4 }}>
              B={selectedCase.b_verdict} vs D={selectedCase.d_verdict} ({selectedCase.impact.replace(/_/g, " ")}). Reference 5-day net return:{" "}
              {(selectedCase.ref_trade_net_ret_5d * 100).toFixed(2)}%.{" "}
              {experiment.candidate_outcomes.cost_per_improvement_note}
            </div>
          </div>
        )}
      </section>
    </div>
  );
}
