import { useEffect, useState } from "react";
import type { StressRequest, StressResponse } from "../api/generated";
import { type DataSource, formatINR, runStress } from "../api/client";
import { computeLocalStress } from "../api/fixtures";

interface StressTestProps {
  source: DataSource;
}

const BASE_EQUITY = "100000.00";
const BASE_CASH = "100000.00";
const BASE_PRICE_CAP = 250;
const BASE_STOP_PRICE = 240;
const BASE_FRICTION = 1;
const BASE_APPROVED_QTY = 40;

export default function StressTest({ source }: StressTestProps) {
  const [gapPrice, setGapPrice] = useState(230);
  const [volMult, setVolMult] = useState(1.0);
  const [riskPct, setRiskPct] = useState(0.5);
  const [expPct, setExpPct] = useState(10);

  const buildReq = (): StressRequest => ({
    equity: BASE_EQUITY,
    cash_available: BASE_CASH,
    risk_fraction: (riskPct / 100).toFixed(4),
    exposure_cap_fraction: (expPct / 100).toFixed(4),
    price_cap: BASE_PRICE_CAP.toFixed(2),
    stop_price: BASE_STOP_PRICE.toFixed(2),
    friction_per_share: BASE_FRICTION.toFixed(2),
    gap_price: gapPrice.toFixed(2),
    vol_shock_multiplier: volMult,
  });

  // Immediate deterministic local feedback so sliders feel crisp offline and online.
  const [result, setResult] = useState<StressResponse>(() => computeLocalStress(buildReq()));

  useEffect(() => {
    const req: StressRequest = {
      equity: BASE_EQUITY,
      cash_available: BASE_CASH,
      risk_fraction: (riskPct / 100).toFixed(4),
      exposure_cap_fraction: (expPct / 100).toFixed(4),
      price_cap: BASE_PRICE_CAP.toFixed(2),
      stop_price: BASE_STOP_PRICE.toFixed(2),
      friction_per_share: BASE_FRICTION.toFixed(2),
      gap_price: gapPrice.toFixed(2),
      vol_shock_multiplier: volMult,
    };
    setResult(computeLocalStress(req));

    if (source !== "api") return;
    let active = true;
    runStress(source, req)
      .then((res) => {
        if (active) setResult(res);
      })
      .catch(() => {
        // Retain local preview if /api/stress fails transiently.
      });
    return () => {
      active = false;
    };
  }, [source, gapPrice, volMult, riskPct, expPct]);

  const baselinePlannedLoss =
    BASE_APPROVED_QTY * (BASE_PRICE_CAP - BASE_STOP_PRICE + BASE_FRICTION);
  const baselineGapLoss =
    BASE_APPROVED_QTY * (Math.max(0, BASE_PRICE_CAP - gapPrice) + BASE_FRICTION);
  const excessVsPlanned = baselineGapLoss - baselinePlannedLoss;

  const constraints = [
    { key: "risk", label: "q_risk", qty: result.q_risk },
    { key: "exposure", label: "q_exposure", qty: result.q_exposure },
    { key: "cash", label: "q_cash", qty: result.q_cash },
    { key: "liquidity", label: "q_liquidity", qty: result.q_liquidity },
    { key: "portfolio", label: "q_portfolio", qty: result.q_portfolio },
  ];
  const maxQ = Math.max(1, ...constraints.map((c) => c.qty));

  return (
    <div className="stack">
      <div className="view-header">
        <div>
          <h2 className="view-title">Stress Test</h2>
          <p className="view-lead">
            Stateless what-if calculator anchored to the Section 3 ACME-SYN benchmark (₹1,00,000 equity, ₹250 cap, ₹240 stop, ₹1 round-trip friction).
          </p>
        </div>
        <button
          type="button"
          className="btn btn-sm"
          onClick={() => {
            setGapPrice(230);
            setVolMult(1.0);
            setRiskPct(0.5);
            setExpPct(10);
          }}
        >
          Reset Section 3 Defaults
        </button>
      </div>

      {/* Immutability Warning */}
      <div className="callout callout-amber" role="alert">
        <strong>Hypothetical only — never modifies an approved proposal.</strong>{" "}
        {result.note} Stop prices are NOT guaranteed ceilings during overnight gaps.
      </div>

      <div className="grid-2">
        {/* Controls */}
        <section className="card stack">
          <div className="card-title-row" style={{ marginBottom: 0 }}>
            <h3 className="card-title">Shock Parameters</h3>
            <span className="micro">POST /api/stress</span>
          </div>

          <div className="slider-group">
            <div className="slider-header">
              <label htmlFor="gap-price-range" className="mono" style={{ fontSize: 12 }}>
                Hypothetical Gap Shock Price (INR)
              </label>
              <input
                id="gap-price-input"
                aria-label="Gap shock price input"
                type="number"
                min={180}
                max={250}
                step={1}
                value={gapPrice}
                onChange={(e) =>
                  setGapPrice(Math.min(250, Math.max(100, Number(e.target.value) || 180)))
                }
              />
            </div>
            <input
              id="gap-price-range"
              aria-label="Gap shock price"
              type="range"
              min={180}
              max={250}
              step={1}
              value={gapPrice}
              onChange={(e) => setGapPrice(Number(e.target.value))}
            />
            <div className="row" style={{ justifyContent: "space-between" }}>
              <span className="micro">₹180 (-28%)</span>
              <span className="micro">₹230 (-8% Section 3)</span>
              <span className="micro">₹250 (0%)</span>
            </div>
          </div>

          <div className="slider-group">
            <div className="slider-header">
              <label htmlFor="vol-mult-range" className="mono" style={{ fontSize: 12 }}>
                Volatility Shock Multiplier
              </label>
              <span className="mono text-amber">
                {volMult.toFixed(1)}× (stop {formatINR(result.shocked_stop_price)})
              </span>
            </div>
            <input
              id="vol-mult-range"
              aria-label="Volatility shock multiplier"
              type="range"
              min={0.5}
              max={3.0}
              step={0.1}
              value={volMult}
              onChange={(e) => setVolMult(Number(e.target.value))}
            />
          </div>

          <div className="slider-group">
            <div className="slider-header">
              <label htmlFor="risk-pct-range" className="mono" style={{ fontSize: 12 }}>
                Risk Fraction (% equity)
              </label>
              <span className="mono">
                {riskPct.toFixed(1)}% ({formatINR(result.risk_budget)})
              </span>
            </div>
            <input
              id="risk-pct-range"
              aria-label="Risk fraction"
              type="range"
              min={0.1}
              max={2.0}
              step={0.1}
              value={riskPct}
              onChange={(e) => setRiskPct(Number(e.target.value))}
            />
          </div>

          <div className="slider-group">
            <div className="slider-header">
              <label htmlFor="exp-pct-range" className="mono" style={{ fontSize: 12 }}>
                Exposure Cap (% equity)
              </label>
              <span className="mono">
                {expPct.toFixed(0)}% ({formatINR(result.exposure_remaining)})
              </span>
            </div>
            <input
              id="exp-pct-range"
              aria-label="Exposure cap fraction"
              type="range"
              min={2}
              max={25}
              step={1}
              value={expPct}
              onChange={(e) => setExpPct(Number(e.target.value))}
            />
          </div>
        </section>

        {/* Impacts */}
        <section className="card stack">
          <div className="card-title-row" style={{ marginBottom: 0 }}>
            <h3 className="card-title">Impact &amp; Revised Sizing</h3>
            <span className="badge badge-amber">Binding: {result.binding_constraint}</span>
          </div>

          <div className="grid-2">
            <div className="kpi">
              <div className="micro">Approved Baseline Gap Loss (40 sh)</div>
              <div className="kpi-value text-terracotta" data-testid="baseline-gap-loss">
                {formatINR(baselineGapLoss)}
              </div>
              <div className="kpi-sub">
                vs planned stop loss {formatINR(baselinePlannedLoss)}
              </div>
            </div>
            <div className="kpi">
              <div className="micro">Excess Loss Over Planned Stop</div>
              <div className="kpi-value text-amber">{formatINR(excessVsPlanned)}</div>
              <div className="kpi-sub">at hypothetical gap exit {formatINR(gapPrice)}</div>
            </div>
            <div className="kpi">
              <div className="micro">Revised Share Size</div>
              <div className="kpi-value text-emerald" data-testid="revised-qty">
                {result.q_final} shares
              </div>
              <div className="kpi-sub">max buy {formatINR(result.max_purchase_value)}</div>
            </div>
            <div className="kpi">
              <div className="micro">Revised Gap Loss</div>
              <div className="kpi-value text-terracotta">
                {formatINR(result.gap_loss_at_shock)}
              </div>
              <div className="kpi-sub">planned {formatINR(result.planned_loss_at_stop)}</div>
            </div>
          </div>

          <div className="grid-5">
            {constraints.map((c) => {
              const isBinding = c.key === result.binding_constraint;
              const pct = Math.min(100, Math.round((c.qty / maxQ) * 100));
              return (
                <div key={c.key} className={`constraint-card ${isBinding ? "is-binding" : ""}`}>
                  <div className="micro" style={{ fontSize: 10 }}>
                    {c.label}
                  </div>
                  <div className="mono" style={{ fontSize: 17, fontWeight: 600 }}>
                    {c.qty}
                  </div>
                  <div className="bar-track" aria-hidden="true">
                    <div
                      className="bar-fill"
                      style={{ width: `${Math.max(pct, c.qty > 0 ? 4 : 0)}%` }}
                    />
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      </div>
    </div>
  );
}
