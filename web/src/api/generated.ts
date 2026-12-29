// API contract types matching src/deskpilot/api/app.py & src/deskpilot/experiment/runner.py verbatim (v1.0.0).

export const CONTRACT_VERSION = "1.0.0";

export type TradingMode = "PAPER" | "SANDBOX" | "LIVE_DISABLED";
export type Side = "BUY" | "SELL";
export type AgentVerdict = "PASS" | "VETO" | "ABSTAIN";
export type Variant = "A" | "B" | "C" | "D";
export type SeriesKey = Variant | "BNH" | "RANDOM";
export type CitationOperator = "<" | "<=" | ">" | ">=" | "==" | "!=";

export type OrderState =
  | "AWAITING_APPROVAL"
  | "REJECTED"
  | "EXPIRED"
  | "APPROVED"
  | "PENDING_SUBMISSION"
  | "SUBMITTED"
  | "UNKNOWN_OUTCOME"
  | "PARTIAL_FILL"
  | "FILLED"
  | "CANCELLED"
  | "FROZEN_MANUAL_REVIEW";

// GET /api/health
export interface HealthResponse {
  status: string;
  contract_version: string;
  mode: TradingMode;
  live_enabled: boolean;
  halted: boolean;
  halt_reason: string;
  simulated: boolean;
  autopilot?: boolean;
}

// GET /api/autopilot
export interface AutopilotStatus {
  enabled: boolean;
  market_open: boolean;
  activity: string;
  last_update_ist: string | null;
  last_error: string | null;
  provider: string;
  model: string;
  prices: { symbol: string; price: string; exchange: string }[];
  signals: Record<string, "BUY" | "HOLD" | "DOWN">;
  positions: {
    symbol: string;
    quantity: number;
    avg_price: string;
    last_price: string;
    unrealized_pnl: string;
    stop_price: string | null;
  }[];
  account: {
    equity: string;
    available: string;
    unrealized_pnl: string;
    daily_loss_pct: number;
    drawdown_pct: number;
  } | null;
  decisions: {
    at_ist: string;
    symbol: string;
    outcome: string;
    reason: string;
    order_state: string | null;
  }[];
  log: { at_ist: string; message: string }[];
}

export interface EvidenceItem {
  evidence_id: string;
  metric: string;
  value: number | string;
  unit: string;
  source: string;
  cutoff_utc: string;
  masked_symbol: string;
  relative_session: number;
}

export interface Citation {
  evidence_id: string;
  operator: CitationOperator;
  claimed_value: number | string;
  threshold: number | string | null;
  unit: string;
  claim: string;
}

export interface RoleReport {
  role: "bull" | "bear" | "bull_rebuttal" | "bear_rebuttal" | "single_reviewer";
  stance: "SUPPORT" | "OPPOSE" | "ABSTAIN";
  summary: string;
  invalidation_condition: string;
  citations: Citation[];
}

export interface RiskReviewOutput {
  verdict: AgentVerdict;
  reason_codes: string[];
  summary: string;
  counterargument: string;
  citations: Citation[];
}

export interface BarPoint {
  date: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

export interface SizingBreakdown {
  risk_budget: string;
  q_risk: number;
  q_exposure: number;
  q_cash: number;
  q_liquidity: number;
  q_portfolio: number;
  q_final: number;
  binding_constraint: string;
}

// GET /api/proposals item
export interface ProposalSummary {
  proposal_id: string;
  snapshot_id: string;
  account_id: string;
  mode: TradingMode;
  variant: Variant;
  symbol: string;
  masked_symbol: string;
  side: Side;
  as_of_utc: string;
  as_of_ist: string;
  expires_at_utc: string;
  expires_at_ist: string;
  holding_sessions: number;
  exit_policy: string;
  quantity: number;
  price_cap: string;
  stop_price: string;
  cash_required: string;
  estimated_fees: string;
  planned_loss: string;
  gap_loss: string;
  gap_price: string;
  binding_constraint: string;
  model_probability: number | null;
  ai_verdict: AgentVerdict;
  risk_passed: boolean;
  state: OrderState;
  disagreement_note: string;
  evidence_ids: string[];
  is_simulated: boolean;
}

// GET /api/proposals/{proposal_id}
export interface ProposalDetail extends ProposalSummary {
  bars_until_cutoff: BarPoint[];
  evidence: EvidenceItem[];
  reports: {
    bull: RoleReport;
    bear: RoleReport;
    bull_rebuttal?: RoleReport | null;
    bear_rebuttal?: RoleReport | null;
    risk_manager: RiskReviewOutput;
  };
  future_hidden: boolean;
  sizing_breakdown: SizingBreakdown;
}

// POST /api/proposals/{proposal_id}/reveal
export interface RevealOutcomeResponse {
  proposal_id: string;
  revealed_at_utc: string;
  entry_open: string;
  exit_open: string;
  exit_reason: string;
  realized_net_pnl: string;
  ref_trade_net_ret_5d: number;
  is_synthetic: boolean;
  note: string;
}

// POST /api/proposals/{proposal_id}/approve
export interface ApproveRequest {
  approval_token: string;
  actor_id?: string;
  chat_id?: string;
  idempotency_key?: string | null;
}

export interface ApproveResponse {
  order_intent_id: string;
  client_order_id: string;
  state: string;
  duplicate: boolean;
  message: string;
}

// POST /api/proposals/{proposal_id}/reject
export interface RejectRequest {
  actor_id?: string;
  chat_id?: string;
  reason?: string;
}

export interface RejectResponse {
  proposal_id: string;
  state: string;
}

// GET /api/orders
export interface AccountSummary {
  account_id: string;
  mode: TradingMode;
  cash: string;
  available_cash: string;
  equity: string;
}

export interface ReservationItem {
  reservation_id: string;
  proposal_id: string;
  amount: string;
  status: string;
}

export interface OrderIntentItem {
  order_intent_id: string;
  proposal_id: string;
  client_order_id: string;
  broker_order_id: string | null;
  symbol: string;
  side: Side;
  quantity: number;
  filled_qty: number;
  price_cap: string;
  avg_fill_price: string | null;
  state: OrderState;
  error_message: string | null;
}

export interface OrderEventItem {
  event_id: number | string;
  order_intent_id: string;
  from_state: string | null;
  to_state: string;
  detail: string;
  created_at_utc: string;
}

export interface FillItem {
  fill_id: string;
  broker_fill_id: string;
  order_intent_id: string;
  quantity: number;
  fill_price: string;
  fees: string;
}

export interface LedgerEntryItem {
  entry_id: number | string;
  entry_type: string;
  cash_delta: string;
  reserved_delta: string;
  shares_delta: number;
  symbol: string | null;
  ref_id: string;
  note: string;
}

export interface OrdersResponse {
  account: AccountSummary;
  reservations: ReservationItem[];
  orders: OrderIntentItem[];
  events: OrderEventItem[];
  fills: FillItem[];
  ledger: LedgerEntryItem[];
}

// POST /api/worker/run
export interface WorkerRunRequest {
  simulate_crash_after_broker_accept?: boolean;
}

export interface WorkerRunResponse {
  processed_intents: string[];
  crash_simulated: boolean;
  detail?: string;
  broker_order_count: number;
}

// POST /api/halt
export interface HaltRequest {
  halted: boolean;
  reason?: string;
}

export interface HaltResponse {
  halted: boolean;
  halt_reason: string;
  live_enabled: boolean;
}

// POST /api/stress
export interface StressRequest {
  equity: string;
  cash_available: string;
  risk_fraction: string;
  exposure_cap_fraction: string;
  price_cap: string;
  stop_price: string;
  friction_per_share: string;
  gap_price: string;
  vol_shock_multiplier: number;
}

export interface StressResponse {
  hypothetical_only: boolean;
  note: string;
  shocked_stop_price: string;
  equity: string;
  cash_available: string;
  risk_budget: string;
  price_cap: string;
  stop_price: string;
  round_trip_friction_per_share: string;
  exposure_remaining: string;
  q_risk: number;
  q_exposure: number;
  q_cash: number;
  q_liquidity: number;
  q_portfolio: number;
  q_final: number;
  binding_constraint: string;
  max_purchase_value: string;
  estimated_entry_fees: string;
  total_cash_required: string;
  planned_loss_at_stop: string;
  gap_exit_price: string;
  gap_loss_at_shock: string;
  veto_reasons: string[];
}

// GET /api/experiment (exact runner.py report dict)
export interface CurvePoint {
  session_date: string;
  equity: number;
  cash?: number;
  drawdown: number; // positive magnitude: (peak - equity) / peak
  exposure?: number;
}

export interface EquityMetrics {
  total_return: number;
  mean_daily_return: number;
  annualized_return: number;
  annualized_vol: number;
  sharpe: number;
  max_drawdown: number; // positive magnitude: (peak - equity) / peak
  n_sessions: number;
  turnover?: number;
  avg_exposure_fraction?: number;
  fill_rate?: number;
  skipped_entries?: number;
  trade_count?: number;
  candidate_count?: number;
  reconciliation_error_inr?: number;
}

export interface BacktestSummary {
  equity_curve: CurvePoint[];
  daily_returns: number[];
  metrics: EquityMetrics;
}

export interface VariantTelemetry {
  pass_count: number;
  veto_count: number;
  valid_abstain_count: number;
  system_failure_count: number;
  coverage: number;
  citation_accuracy: number | null;
  schema_failures: number;
  provider_failures: number;
  injection_failures: number;
  unsupported_claims: number;
  p50_latency_ms: number;
  p95_latency_ms: number;
  tokens_in: number;
  tokens_out: number;
  uncached_tokens_in: number;
  uncached_tokens_out: number;
  estimated_cost_usd: number | null;
  cache_hits: number;
  fresh_calls: number;
}

export interface BootstrapComparison {
  label: string;
  predeclared: boolean;
  mean_diff: number;
  ci_low: number;
  ci_high: number;
  n_obs: number;
  block_length: number;
  n_boot: number;
  seed: number;
  ci_level: number;
  spans_zero: boolean;
}

export interface DisagreementCase {
  snapshot_id: string;
  session_date: string;
  masked_symbol: string;
  b_verdict: AgentVerdict;
  d_verdict: AgentVerdict;
  ref_trade_net_ret_5d: number;
  impact:
    | "neutral"
    | "helped_avoid_loss"
    | "hurt_missed_winner"
    | "hurt_took_loss"
    | "helped_took_winner";
  is_synthetic: boolean;
}

export interface ExperimentManifest {
  seed: number;
  code_revision: string;
  uv_lock_sha256: string;
  dataset_sha256: string;
  window_start: string;
  window_end: string;
  window_days: number;
  bt_start: string;
  bt_end: string;
  bt_days: number;
  holdout_start: string | null;
  holdout_overlap_days: number;
  prob_threshold: number;
  candidate_count: number;
  block_length: number;
  block_length_rationale: string;
  n_boot: number;
  risk_free_annual: number;
  sessions_per_year: number;
  peak_ram_mb: number;
}

export interface ExperimentResponse {
  schema_version: string;
  generated_at_utc: string;
  is_synthetic: boolean;
  provider_name: string;
  provider_label: string;
  is_simulated: boolean;
  disclaimer: string;
  manifest: ExperimentManifest;
  model_baselines: Record<string, unknown>;
  variants: Record<Variant, BacktestSummary>;
  doubled_friction_d: BacktestSummary;
  equal_weight_buy_and_hold: BacktestSummary;
  random_filter_baseline: BacktestSummary;
  telemetry: Record<Variant, VariantTelemetry>;
  primary_comparison: BootstrapComparison;
  rebuttal_comparison: BootstrapComparison;
  candidate_outcomes: {
    avoided_losses_d: number;
    missed_winners_d: number;
    net_avoided_minus_missed: number;
    d_vs_b_disagreements: number;
    debate_hurt_count: number;
    cost_per_improvement_note: string;
  };
  disagreements: DisagreementCase[];
}

// Real-market study: GET /api/study, written by `deskpilot study test`.
export type StudyVerdict = "better" | "worse" | "unclear";

export interface StudyPerformance {
  yearly_return: number;
  volatility: number;
  sharpe: number;
  worst_drop: number;
  growth_of_1: number;
}

export interface StudyGap {
  yearly_gap: number;
  low: number;
  high: number;
  verdict: StudyVerdict;
}

export interface StudyRankingTest {
  mean_ic: number;
  low: number;
  high: number;
  verdict: StudyVerdict;
  by_year: Record<string, number>;
}

export interface MarketStudy {
  generated_at: string;
  disclosure: string;
  data: {
    companies_seen: number;
    first_date: string;
    last_date: string;
    second_source: {
      companies_compared: number;
      daily_returns_compared: number;
      agree_within_half_a_percent: number;
    };
  };
  protocol: {
    frozen_at: string;
    design_sha256: string;
    chosen_model: string;
    times_test_years_opened: number;
    validation: Record<string, { mean_ic: number; by_year: Record<string, number> }>;
  };
  test: {
    period: {
      trained_until: string;
      first: string;
      last: string;
      sessions: number;
      companies: number;
      companies_no_longer_trading: number;
    };
    ranking_test: StudyRankingTest;
    money_test: StudyGap;
    versus_nifty50: StudyGap;
    market_adjusted: StudyGap & { beta: number };
    results: Record<"model" | "average" | "nifty50" | "nifty500", StudyPerformance>;
    by_year: Record<"model" | "average" | "nifty50" | "nifty500", Record<string, number>>;
    trading: {
      yearly_turnover: number;
      costs_inr: number;
      start_value_inr: number;
      final_value_inr: number;
    };
    luck: {
      portfolios: number;
      model_before_costs: number;
      share_beaten: number;
      median: number;
      bin_edges: number[];
      bin_counts: number[];
    };
    start_day: { tried: number; ahead_min: number; ahead_max: number };
    robustness: ({ key: string } & StudyPerformance)[];
    after_the_fact: {
      month_ahead_return_calmest_to_wildest: { training_years: number[]; test_years: number[] };
      holdings_calmer_than: number;
      momentum_rule_versus_average: StudyGap;
      bias_ladder: { key: string; yearly_return: number }[];
    };
    curve: { dates: string[]; model: number[]; average: number[]; nifty50: number[] };
  };
}
