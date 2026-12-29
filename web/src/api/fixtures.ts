import type {
  BarPoint,
  HealthResponse,
  OrdersResponse,
  ProposalDetail,
  RevealOutcomeResponse,
  StressRequest,
  StressResponse,
} from "./generated";
import { CONTRACT_VERSION } from "./generated";

// Deterministic offline fixtures aligned verbatim to src/deskpilot/api/app.py & experiment/runner.py.
// Clearly labeled SIMULATED FIXTURES — never live market data or real LLM inference.

export const SLICE1_CUTOFF_UTC = "2026-03-02T10:00:00+00:00";
export const SLICE1_CUTOFF_IST = "2026-03-02 15:30:00 IST";
export const SLICE1_EXPIRY_UTC = "2026-03-03T10:00:00+00:00";
export const SLICE1_EXPIRY_IST = "2026-03-03 15:30:00 IST";

// Known demo tokens matching app.py _seed_demo_data() (never fetched from GET /api/proposals/{id}).
export const DEMO_APPROVAL_TOKENS: Record<string, string> = {
  prop_slice1_001: "tok_slice1_001",
  prop_slice1_veto: "tok_slice1_veto",
};

const SLICE1_BARS: BarPoint[] = [
  { date: "2026-02-23", open: 236.0, high: 240.0, low: 235.0, close: 239.0, volume: 120000 },
  { date: "2026-02-24", open: 239.5, high: 242.0, low: 238.0, close: 241.0, volume: 135000 },
  { date: "2026-02-25", open: 241.0, high: 244.0, low: 240.0, close: 243.5, volume: 148000 },
  { date: "2026-02-26", open: 243.5, high: 246.5, low: 242.0, close: 245.5, volume: 162000 },
  { date: "2026-02-27", open: 245.5, high: 248.0, low: 244.0, close: 247.5, volume: 175000 },
  { date: "2026-03-02", open: 247.5, high: 250.0, low: 246.5, close: 249.5, volume: 210000 },
];

export const FIXTURE_HEALTH: HealthResponse = {
  status: "ok",
  contract_version: CONTRACT_VERSION,
  mode: "PAPER",
  live_enabled: false,
  halted: false,
  halt_reason: "",
  simulated: true,
};

function baseEvidence(maskedSymbol: string) {
  return [
    {
      evidence_id: "ev_mom5_001",
      metric: "momentum_5d",
      value: 0.0439,
      unit: "ratio",
      source: "synthetic_daily_bars_v1",
      cutoff_utc: SLICE1_CUTOFF_UTC,
      masked_symbol: maskedSymbol,
      relative_session: 0,
    },
    {
      evidence_id: "ev_prob_001",
      metric: "model_p_pos_net_5d",
      value: 0.62,
      unit: "probability",
      source: "rule_baseline_v1",
      cutoff_utc: SLICE1_CUTOFF_UTC,
      masked_symbol: maskedSymbol,
      relative_session: 0,
    },
    {
      evidence_id: "ev_vol_001",
      metric: "rolling_vol_20d",
      value: 0.018,
      unit: "daily_std",
      source: "synthetic_daily_bars_v1",
      cutoff_utc: SLICE1_CUTOFF_UTC,
      masked_symbol: maskedSymbol,
      relative_session: 0,
    },
    {
      evidence_id: "ev_adv_001",
      metric: "adv_20d_shares",
      value: 158333,
      unit: "shares",
      source: "synthetic_daily_bars_v1",
      cutoff_utc: SLICE1_CUTOFF_UTC,
      masked_symbol: maskedSymbol,
      relative_session: 0,
    },
    {
      evidence_id: "ev_gap_001",
      metric: "gap_stress_8pct_loss",
      value: 840.0,
      unit: "INR",
      source: "python_stress_engine_v1",
      cutoff_utc: SLICE1_CUTOFF_UTC,
      masked_symbol: maskedSymbol,
      relative_session: 0,
    },
  ];
}

function baseReports(): ProposalDetail["reports"] {
  return {
    bull: {
      role: "bull" as const,
      stance: "SUPPORT" as const,
      summary: "[SIMULATED FIXTURE] Positive 5-session momentum and model forecast above 0.55 threshold.",
      invalidation_condition: "Close drops below ₹240 reference stop or 5-day momentum turns negative.",
      citations: [
        {
          evidence_id: "ev_mom5_001",
          operator: ">" as const,
          claimed_value: 0.0439,
          threshold: 0.0,
          unit: "ratio",
          claim: "5-session momentum is positive at 0.0439",
        },
        {
          evidence_id: "ev_prob_001",
          operator: ">=" as const,
          claimed_value: 0.62,
          threshold: 0.55,
          unit: "probability",
          claim: "Model forecast probability meets entry threshold",
        },
      ],
    },
    bear: {
      role: "bear" as const,
      stance: "OPPOSE" as const,
      summary: "[SIMULATED FIXTURE] Gap-down risk exceeds planned ₹440 stop loss and vol is non-trivial.",
      invalidation_condition: "Overnight gap risk falls below stop budget or volatility compresses.",
      citations: [
        {
          evidence_id: "ev_gap_001",
          operator: ">" as const,
          claimed_value: 840.0,
          threshold: 500.0,
          unit: "INR",
          claim: "Gap shock loss of ₹840 exceeds ₹500 risk budget",
        },
        {
          evidence_id: "ev_vol_001",
          operator: ">" as const,
          claimed_value: 0.018,
          threshold: 0.015,
          unit: "daily_std",
          claim: "Daily volatility is elevated above 1.5%",
        },
      ],
    },
    bull_rebuttal: {
      role: "bull_rebuttal" as const,
      stance: "SUPPORT" as const,
      summary: "[SIMULATED FIXTURE] Exposure cap already trims 45 risk-sized shares down to 40, with liquid ADV.",
      invalidation_condition: "Gap shock exceeds ₹1,000 or ADV drops below 20,000 shares.",
      citations: [
        {
          evidence_id: "ev_adv_001",
          operator: ">=" as const,
          claimed_value: 158333,
          threshold: 20000,
          unit: "shares",
          claim: "20-day ADV provides ample liquidity for 40-share position",
        },
      ],
    },
    bear_rebuttal: {
      role: "bear_rebuttal" as const,
      stance: "OPPOSE" as const,
      summary: "[SIMULATED FIXTURE] Liquidity does not prevent an overnight opening gap past ₹240 straight to ₹230.",
      invalidation_condition: "Gap-shock scenario fits inside ₹500 risk budget.",
      citations: [
        {
          evidence_id: "ev_gap_001",
          operator: "==" as const,
          claimed_value: 840.0,
          threshold: null,
          unit: "INR",
          claim: "Even at 40 shares, ₹230 open gap costs ₹840",
        },
      ],
    },
    risk_manager: {
      verdict: "PASS" as const,
      reason_codes: ["MOMENTUM_SUPPORTED", "GAP_RISK_DISCLOSED"],
      summary: "[SIMULATED FIXTURE] PASS subject to hard Python sizing cap (40 shares) and disclosed gap loss.",
      counterargument: "Gap exit at ₹230 loses ₹840, above ₹500 risk budget; stop is not a guaranteed ceiling.",
      citations: [
        {
          evidence_id: "ev_prob_001",
          operator: ">=" as const,
          claimed_value: 0.62,
          threshold: 0.55,
          unit: "probability",
          claim: "Model probability meets baseline threshold",
        },
        {
          evidence_id: "ev_gap_001",
          operator: "==" as const,
          claimed_value: 840.0,
          threshold: null,
          unit: "INR",
          claim: "Gap loss scenario explicitly recorded at ₹840",
        },
      ],
    },
  };
}

export function createFixtureProposals(): ProposalDetail[] {
  const vetoReports = baseReports();
  vetoReports.risk_manager = {
    ...vetoReports.risk_manager,
    verdict: "VETO",
    reason_codes: ["EXTREME_GAP_RISK", "ELEVATED_VOL"],
    summary:
      "[SIMULATED FIXTURE] VETO — gap-down loss exceeds risk budget and volatility breaches limit.",
  };

  return [
    {
      proposal_id: "prop_slice1_001",
      snapshot_id: "snap_slice1_001",
      account_id: "paper_acct_1",
      mode: "PAPER",
      variant: "D",
      symbol: "ACME-SYN",
      masked_symbol: "SYN_001",
      side: "BUY",
      as_of_utc: SLICE1_CUTOFF_UTC,
      as_of_ist: SLICE1_CUTOFF_IST,
      expires_at_utc: SLICE1_EXPIRY_UTC,
      expires_at_ist: SLICE1_EXPIRY_IST,
      holding_sessions: 5,
      exit_policy: "Exit at open t+6 or earlier if stop hit (conservative gap fill)",
      quantity: 40,
      price_cap: "250.00",
      stop_price: "240.00",
      cash_required: "10020.00",
      estimated_fees: "20.00",
      planned_loss: "440.00",
      gap_loss: "840.00",
      gap_price: "230.00",
      binding_constraint: "exposure",
      model_probability: 0.62,
      ai_verdict: "PASS",
      risk_passed: true,
      state: "AWAITING_APPROVAL",
      disagreement_note: "Bear flagged ₹840 gap shock vs ₹500 risk budget.",
      evidence_ids: ["ev_mom5_001", "ev_prob_001", "ev_vol_001", "ev_adv_001", "ev_gap_001"],
      is_simulated: true,
      bars_until_cutoff: SLICE1_BARS,
      evidence: baseEvidence("SYN_001"),
      reports: baseReports(),
      future_hidden: true,
      sizing_breakdown: {
        risk_budget: "500.00",
        q_risk: 45,
        q_exposure: 40,
        q_cash: 399,
        q_liquidity: 1583,
        q_portfolio: 181,
        q_final: 40,
        binding_constraint: "exposure",
      },
    },
    {
      proposal_id: "prop_slice1_veto",
      snapshot_id: "snap_slice1_002",
      account_id: "paper_acct_1",
      mode: "PAPER",
      variant: "D",
      symbol: "BETA-SYN",
      masked_symbol: "SYN_002",
      side: "BUY",
      as_of_utc: SLICE1_CUTOFF_UTC,
      as_of_ist: SLICE1_CUTOFF_IST,
      expires_at_utc: SLICE1_EXPIRY_UTC,
      expires_at_ist: SLICE1_EXPIRY_IST,
      holding_sessions: 5,
      exit_policy: "Exit at open t+6 or earlier if stop hit (conservative gap fill)",
      quantity: 40,
      price_cap: "250.00",
      stop_price: "240.00",
      cash_required: "10020.00",
      estimated_fees: "20.00",
      planned_loss: "440.00",
      gap_loss: "840.00",
      gap_price: "230.00",
      binding_constraint: "exposure",
      model_probability: 0.62,
      ai_verdict: "VETO",
      risk_passed: false,
      state: "REJECTED",
      disagreement_note: "Risk Manager vetoed due to gap-loss excess & high vol.",
      evidence_ids: ["ev_mom5_001", "ev_prob_001", "ev_vol_001", "ev_adv_001", "ev_gap_001"],
      is_simulated: true,
      bars_until_cutoff: SLICE1_BARS,
      evidence: baseEvidence("SYN_002"),
      reports: vetoReports,
      future_hidden: true,
      sizing_breakdown: {
        risk_budget: "500.00",
        q_risk: 45,
        q_exposure: 40,
        q_cash: 399,
        q_liquidity: 1583,
        q_portfolio: 181,
        q_final: 40,
        binding_constraint: "exposure",
      },
    },
  ];
}

export const FIXTURE_REVEALS: Record<string, RevealOutcomeResponse> = {
  prop_slice1_001: {
    proposal_id: "prop_slice1_001",
    revealed_at_utc: "2026-03-10T04:00:00+00:00",
    entry_open: "249.50",
    exit_open: "254.00",
    exit_reason: "time_exit_t+6",
    realized_net_pnl: "180.00",
    ref_trade_net_ret_5d: 0.0156,
    is_synthetic: true,
    note: "SYNTHETIC outcome revealed only on explicit human request.",
  },
  prop_slice1_veto: {
    proposal_id: "prop_slice1_veto",
    revealed_at_utc: "2026-03-10T04:00:00+00:00",
    entry_open: "248.00",
    exit_open: "230.00",
    exit_reason: "stop_gap",
    realized_net_pnl: "-760.00",
    ref_trade_net_ret_5d: -0.0725,
    is_synthetic: true,
    note: "SYNTHETIC counterexample where veto avoided a gap loss.",
  },
};

export function createFixtureOrders(): OrdersResponse {
  return {
    account: {
      account_id: "paper_acct_1",
      mode: "PAPER",
      cash: "100000.00",
      available_cash: "100000.00",
      equity: "100000.00",
    },
    reservations: [],
    orders: [],
    events: [],
    fills: [],
    ledger: [
      {
        entry_id: 1,
        entry_type: "CASH_DEPOSIT",
        cash_delta: "100000.00",
        reserved_delta: "0.00",
        shares_delta: 0,
        symbol: null,
        ref_id: "seed_paper_acct_1",
        note: "Initial simulated paper ledger deposit",
      },
    ],
  };
}

// Pure local stress math matching src/deskpilot/api/app.py /api/stress & Section 3 benchmark.
// ponytail: IEEE-754 Number preview in offline fallback; live FastAPI /api/stress uses exact Python Decimal.
export function computeLocalStress(req: StressRequest): StressResponse {
  const equity = Number(req.equity) || 100000;
  const cash = Number(req.cash_available) || 100000;
  const priceCap = Number(req.price_cap) || 250;
  const baseStop = Number(req.stop_price) || 240;
  const gapPrice = Number(req.gap_price);
  const friction = Number(req.friction_per_share) || 1;
  const riskFrac = Number(req.risk_fraction) || 0.005;
  const expFrac = Number(req.exposure_cap_fraction) || 0.1;
  const mult = Math.max(0.5, Math.min(5.0, Number(req.vol_shock_multiplier) || 1));

  const fmt = (val: number) => val.toFixed(2);
  const shockedStop = Math.max(0.05, priceCap - Math.max(0.05, priceCap - baseStop) * mult);
  const riskBudget = equity * riskFrac;
  const exposureRemaining = Math.max(0, equity * expFrac);
  const entryFeePerShare = friction / 2;
  const perShareRisk = Math.max(0.05, priceCap - shockedStop) + friction;
  const gapPerShareLoss = Math.max(0, priceCap - gapPrice) + friction;

  const qRisk = Math.max(0, Math.floor(riskBudget / perShareRisk));
  const qExposure = Math.max(0, Math.floor(exposureRemaining / priceCap));
  const qCash = Math.max(0, Math.floor(cash / (priceCap + entryFeePerShare)));
  const qLiquidity = 1583;
  const qPortfolio = Math.max(0, Math.floor((equity * 0.02) / perShareRisk));

  const pairs: [string, number][] = [
    ["risk", qRisk],
    ["exposure", qExposure],
    ["cash", qCash],
    ["liquidity", qLiquidity],
    ["portfolio", qPortfolio],
  ];
  let binding = pairs[0];
  for (const p of pairs) {
    if (p[1] < binding[1]) binding = p;
  }

  const qFinal = binding[1];
  const maxPurchase = qFinal * priceCap;
  const estFees = qFinal * entryFeePerShare;
  const plannedLoss = qFinal * perShareRisk;
  const gapLoss = qFinal * gapPerShareLoss;

  return {
    hypothetical_only: true,
    note: "Stateless stress preview — never modifies any approved proposal.",
    shocked_stop_price: fmt(shockedStop),
    equity: fmt(equity),
    cash_available: fmt(cash),
    risk_budget: fmt(riskBudget),
    price_cap: fmt(priceCap),
    stop_price: fmt(shockedStop),
    round_trip_friction_per_share: fmt(friction),
    exposure_remaining: fmt(exposureRemaining),
    q_risk: qRisk,
    q_exposure: qExposure,
    q_cash: qCash,
    q_liquidity: qLiquidity,
    q_portfolio: qPortfolio,
    q_final: qFinal,
    binding_constraint: binding[0],
    max_purchase_value: fmt(maxPurchase),
    estimated_entry_fees: fmt(estFees),
    total_cash_required: fmt(maxPurchase + estFees),
    planned_loss_at_stop: fmt(plannedLoss),
    gap_exit_price: fmt(gapPrice),
    gap_loss_at_shock: fmt(gapLoss),
    veto_reasons: qFinal === 0 ? ["HYPOTHETICAL_SIZE_ZERO"] : [],
  };
}
