import type {
  BacktestSummary,
  BarPoint,
  CurvePoint,
  ExperimentResponse,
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

function makeSummary(
  dates: string[],
  equities: number[],
  extraMetrics: Partial<BacktestSummary["metrics"]>,
): BacktestSummary {
  let peak = equities[0] ?? 100000;
  let maxDd = 0;
  const curve: CurvePoint[] = [];
  const dailyReturns: number[] = [];

  for (let i = 0; i < dates.length; i += 1) {
    const eq = equities[i];
    peak = Math.max(peak, eq);
    // Positive drawdown magnitude matching math/metrics.py & experiment/runner.py: (peak - equity) / peak
    const dd = peak > 0 ? (peak - eq) / peak : 0;
    if (dd > maxDd) maxDd = dd;
    const prev = i === 0 ? eq : equities[i - 1];
    dailyReturns.push(prev > 0 ? Number(((eq - prev) / prev).toFixed(8)) : 0);
    curve.push({
      session_date: dates[i],
      equity: eq,
      drawdown: Number(dd.toFixed(6)),
    });
  }

  const n = dailyReturns.length;
  const mean = n > 0 ? dailyReturns.reduce((a, b) => a + b, 0) / n : 0;
  const variance =
    n > 1 ? dailyReturns.reduce((s, r) => s + (r - mean) ** 2, 0) / (n - 1) : 0;
  const stdDaily = Math.sqrt(variance);
  const rfDaily = 0.06 / 252;
  const totalReturn = equities.length > 0 ? equities[equities.length - 1] / equities[0] - 1 : 0;
  const annReturn =
    equities.length > 0 && equities[equities.length - 1] > 0
      ? (equities[equities.length - 1] / equities[0]) ** (252 / n) - 1
      : 0;
  const annVol = stdDaily * Math.sqrt(252);
  const sharpe = stdDaily > 0 ? ((mean - rfDaily) / stdDaily) * Math.sqrt(252) : 0;

  return {
    equity_curve: curve,
    daily_returns: dailyReturns,
    metrics: {
      total_return: Number(totalReturn.toFixed(6)),
      mean_daily_return: Number(mean.toFixed(8)),
      annualized_return: Number(annReturn.toFixed(6)),
      annualized_vol: Number(annVol.toFixed(6)),
      sharpe: Number(sharpe.toFixed(4)),
      max_drawdown: Number(maxDd.toFixed(6)),
      n_sessions: n,
      ...extraMetrics,
    },
  };
}

const EXP_DATES = [
  "2026-01-05", "2026-01-08", "2026-01-12", "2026-01-15", "2026-01-19", "2026-01-22",
  "2026-01-26", "2026-01-29", "2026-02-02", "2026-02-05", "2026-02-09", "2026-02-12",
  "2026-02-16", "2026-02-19", "2026-02-23", "2026-02-26", "2026-03-02", "2026-03-05",
  "2026-03-09", "2026-03-12", "2026-03-16", "2026-03-19", "2026-03-23", "2026-03-26",
];

export const FIXTURE_EXPERIMENT: ExperimentResponse = {
  schema_version: CONTRACT_VERSION,
  generated_at_utc: "2026-03-26T10:30:00+00:00",
  is_synthetic: true,
  provider_name: "fixture",
  provider_label: "FIXTURE_REPLAY (simulated deterministic agent responses — local LLM run pending)",
  is_simulated: true,
  disclaimer:
    "Synthetic daily bars and simulated agent outputs are used for reproducible pipeline verification. Never present synthetic returns as real market returns. Real-money execution is disabled.",
  manifest: {
    seed: 42,
    code_revision: "offline-fixture",
    uv_lock_sha256: "offline",
    dataset_sha256: "synthetic-section3-fixture",
    window_start: "2026-01-05",
    window_end: "2026-03-19",
    window_days: 22,
    bt_start: "2026-01-05",
    bt_end: "2026-03-26",
    bt_days: 24,
    holdout_start: null,
    holdout_overlap_days: 0,
    prob_threshold: 0.45,
    candidate_count: 18,
    block_length: 5,
    block_length_rationale: "Matches the 5-session holding horizon overlap.",
    n_boot: 2000,
    risk_free_annual: 0.06,
    sessions_per_year: 252,
    peak_ram_mb: 142.4,
  },
  model_baselines: {},
  variants: {
    A: makeSummary(
      EXP_DATES,
      [100000, 100400, 99700, 99100, 100200, 101000, 100500, 99400, 98800, 99900, 100800, 101500, 100900, 101800, 102300, 101600, 102000, 101200, 100600, 101700, 102400, 102100, 102800, 103100],
      { turnover: 1.42, avg_exposure_fraction: 0.385, fill_rate: 0.962, trade_count: 18, candidate_count: 18, skipped_entries: 1, reconciliation_error_inr: 0 },
    ),
    B: makeSummary(
      EXP_DATES,
      [100000, 100300, 99900, 99500, 100400, 101200, 100900, 100000, 99600, 100500, 101300, 101800, 101500, 102100, 102700, 102200, 102600, 102000, 101700, 102400, 103000, 102800, 103400, 103700],
      { turnover: 1.184, avg_exposure_fraction: 0.33, fill_rate: 0.958, trade_count: 14, candidate_count: 18, skipped_entries: 1, reconciliation_error_inr: 0 },
    ),
    C: makeSummary(
      EXP_DATES,
      [100000, 100200, 100000, 99600, 100300, 101000, 100800, 100100, 99800, 100400, 101100, 101600, 101400, 102000, 102500, 102000, 102500, 101900, 101800, 102600, 103100, 102900, 103300, 103800],
      { turnover: 1.092, avg_exposure_fraction: 0.308, fill_rate: 0.95, trade_count: 12, candidate_count: 18, skipped_entries: 1, reconciliation_error_inr: 0 },
    ),
    D: makeSummary(
      EXP_DATES,
      [100000, 100300, 100100, 99800, 100500, 101300, 101100, 100400, 100100, 100800, 101500, 102000, 101800, 102300, 102900, 102500, 103000, 102500, 102200, 102900, 103500, 103400, 103900, 104200],
      { turnover: 1.035, avg_exposure_fraction: 0.294, fill_rate: 0.947, trade_count: 11, candidate_count: 18, skipped_entries: 1, reconciliation_error_inr: 0 },
    ),
  },
  doubled_friction_d: makeSummary(
    EXP_DATES,
    [100000, 100250, 100000, 99650, 100300, 101050, 100800, 100100, 99750, 100400, 101050, 101500, 101250, 101700, 102250, 101800, 102250, 101700, 101350, 102000, 102550, 102400, 102850, 103100],
    { turnover: 1.035, avg_exposure_fraction: 0.294, fill_rate: 0.947, trade_count: 11, candidate_count: 18 },
  ),
  equal_weight_buy_and_hold: makeSummary(
    EXP_DATES,
    [100000, 100800, 99400, 98200, 99500, 100600, 99100, 97600, 97200, 98800, 99900, 101200, 100300, 101500, 102400, 101000, 101900, 100400, 99700, 101100, 102200, 101600, 102500, 102900],
    { turnover: 0.12, avg_exposure_fraction: 1.0, fill_rate: 1.0, trade_count: 6, candidate_count: 6 },
  ),
  random_filter_baseline: makeSummary(
    EXP_DATES,
    [100000, 99800, 99500, 99200, 99600, 100100, 99700, 99100, 98900, 99400, 99800, 100000, 99500, 99900, 100200, 99800, 100100, 99600, 99200, 99700, 100000, 99800, 100100, 100300],
    { turnover: 0.88, avg_exposure_fraction: 0.26, fill_rate: 0.94, trade_count: 11, candidate_count: 18 },
  ),
  telemetry: {
    A: { pass_count: 18, veto_count: 0, valid_abstain_count: 0, system_failure_count: 0, coverage: 1.0, citation_accuracy: 1.0, schema_failures: 0, provider_failures: 0, injection_failures: 0, unsupported_claims: 0, p50_latency_ms: 1.2, p95_latency_ms: 3.1, tokens_in: 0, tokens_out: 0, uncached_tokens_in: 0, uncached_tokens_out: 0, estimated_cost_usd: 0.0, cache_hits: 0, fresh_calls: 18 },
    B: { pass_count: 14, veto_count: 3, valid_abstain_count: 1, system_failure_count: 0, coverage: 0.7778, citation_accuracy: 0.944, schema_failures: 0, provider_failures: 0, injection_failures: 0, unsupported_claims: 1, p50_latency_ms: 18.4, p95_latency_ms: 34.2, tokens_in: 8400, tokens_out: 2100, uncached_tokens_in: 6200, uncached_tokens_out: 1550, estimated_cost_usd: 0.0, cache_hits: 5, fresh_calls: 13 },
    C: { pass_count: 12, veto_count: 5, valid_abstain_count: 1, system_failure_count: 0, coverage: 0.6667, citation_accuracy: 0.972, schema_failures: 0, provider_failures: 0, injection_failures: 0, unsupported_claims: 0, p50_latency_ms: 42.7, p95_latency_ms: 78.1, tokens_in: 22100, tokens_out: 5400, uncached_tokens_in: 17000, uncached_tokens_out: 4100, estimated_cost_usd: 0.0, cache_hits: 6, fresh_calls: 12 },
    D: { pass_count: 11, veto_count: 6, valid_abstain_count: 1, system_failure_count: 0, coverage: 0.6111, citation_accuracy: 0.985, schema_failures: 0, provider_failures: 0, injection_failures: 0, unsupported_claims: 0, p50_latency_ms: 68.5, p95_latency_ms: 122.0, tokens_in: 34600, tokens_out: 8200, uncached_tokens_in: 24900, uncached_tokens_out: 5900, estimated_cost_usd: 0.0, cache_hits: 7, fresh_calls: 11 },
  },
  primary_comparison: {
    label: "D - B (mean daily net portfolio return, incl. cash days)",
    predeclared: true,
    mean_diff: 0.00021,
    ci_low: -0.00048,
    ci_high: 0.00091,
    n_obs: 24,
    block_length: 5,
    n_boot: 2000,
    seed: 42,
    ci_level: 0.95,
    spans_zero: true,
  },
  rebuttal_comparison: {
    label: "D - C (isolating single rebuttal round)",
    predeclared: false,
    mean_diff: 0.00016,
    ci_low: -0.00039,
    ci_high: 0.00072,
    n_obs: 24,
    block_length: 5,
    n_boot: 2000,
    seed: 42,
    ci_level: 0.95,
    spans_zero: true,
  },
  candidate_outcomes: {
    avoided_losses_d: 4,
    missed_winners_d: 2,
    net_avoided_minus_missed: 2,
    d_vs_b_disagreements: 3,
    debate_hurt_count: 2,
    cost_per_improvement_note:
      "Counts reported directly; ratio omitted because incremental gain is <= 0 or inference spend is ₹0 (offline/local).",
  },
  disagreements: [
    {
      snapshot_id: "exp_20260129_005",
      session_date: "2026-01-29",
      masked_symbol: "SYN_011",
      b_verdict: "PASS",
      d_verdict: "VETO",
      ref_trade_net_ret_5d: -0.054,
      impact: "helped_avoid_loss",
      is_synthetic: true,
    },
    {
      snapshot_id: "exp_20260212_009",
      session_date: "2026-02-12",
      masked_symbol: "SYN_017",
      b_verdict: "PASS",
      d_verdict: "VETO",
      ref_trade_net_ret_5d: 0.048,
      impact: "hurt_missed_winner",
      is_synthetic: true,
    },
    {
      snapshot_id: "exp_20260226_013",
      session_date: "2026-02-26",
      masked_symbol: "SYN_021",
      b_verdict: "VETO",
      d_verdict: "PASS",
      ref_trade_net_ret_5d: -0.031,
      impact: "hurt_took_loss",
      is_synthetic: true,
    },
  ],
};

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
