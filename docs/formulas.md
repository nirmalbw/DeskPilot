# Plain-English Guide to DeskPilot Formulas

Every formula below lives once in `src/deskpilot/math/` and is reused identically across research backtesting, paper execution, API stress previews, and tests.

## 1. Position Sizing (Risk, Exposure, Cash, Liquidity, Portfolio)

Let:
- **E** = marked portfolio equity (INR)
- **r** = allowed risk fraction per trade (e.g., `0.005` = 0.5%)
- **P** = maximum entry limit price (INR, tick-floored to ₹0.05 for order placement)
- **S** = reference stop-loss price strictly below **P** (INR)
- **c** = estimated round-trip friction per share (INR, brokerage + taxes + slippage)
- **A** = remaining per-symbol exposure allowance = `max(0, E × exposure_cap_fraction − current_symbol_exposure)`

Quantities (all floored to whole shares):
- `q_risk = floor((E × r) / (P − S + c))`
- `q_exposure = floor(max(0, A) / P)`
- `q_cash = largest integer q such that q × P + entry_fees(q, P) ≤ cash_available` (computed via exact binary search so nonlinear fees like flat DP/brokerage caps never cause overshoot)
- `q_liquidity` = explicit share cap from ADV liquidity limit
- `q_portfolio` = explicit share cap from aggregate portfolio limit
- `q_final = max(0, min(q_risk, q_exposure, q_cash, q_liquidity, q_portfolio))`

### Worked Example (Section 3 Synthetic Fixture)
- `E = ₹100,000`, `cash = ₹100,000`, `r = 0.005` → **Risk budget = ₹500.00**
- `P = ₹250.00`, `S = ₹240.00`, `c = ₹1.00` → Per-share risk = `250 − 240 + 1 = ₹11.00`
- `q_risk = floor(500 / 11) = 45 shares`
- Exposure cap 10% → `A = ₹10,000.00` → `q_exposure = floor(10000 / 250) = 40 shares`
- `q_final = min(45, 40, ...) = 40 shares` (**binding constraint: `exposure`**)
- Max buy value before fees = `40 × ₹250 = ₹10,000.00`
- Planned loss at stop = `40 × ₹11 = ₹440.00`
- **Gap exit at ₹230.00 (same friction):** `40 × (250 − 230 + 1) = 40 × 21 = ₹840.00`

> **Key takeaway:** A stop price is a *reference trigger*, never a guaranteed loss ceiling. An overnight gap can jump past ₹240 and lose ₹840 even when the trade was sized for a ₹500 risk budget.

## 2. NSE Equity Delivery Fee Schedule (Configurable & Dated)

Effective reference schedule (`DEFAULT_NSE_DELIVERY_FEES`, `2026-04-01`):
- **Brokerage:** ₹0.00 default (configurable rate + per-order cap for brokers charging up to ₹20)
- **STT:** 0.1% on **both** buy and sell turnover
- **Stamp duty:** 0.015% on **buy** turnover only
- **Exchange transaction charge (NSE):** 0.00297% on both sides
- **SEBI turnover charge:** 0.0001% (₹10/crore) on both sides
- **GST:** 18% on **(brokerage + exchange + SEBI)** only — **never** on STT or stamp duty
- **DP charge:** ₹15.93 (₹13.50 + 18% GST) per **sell** order when quantity > 0
- **Adverse slippage:** configurable bps (default 5 bps; doubled to 10 bps in sensitivity runs), rounded adversely to paise (`ROUND_CEILING` for buy, `ROUND_FLOOR` for sell).

## 3. Research Features & Reference Label

- **Log return:** `ln(adj_close_t / adj_close_{t-1})`
- **Momentum (k ∈ {5, 20, 60}):** `(adj_close_t / adj_close_{t-k}) − 1`
- **Rolling volatility (20d):** sample std of `log_ret_1d` over 20 sessions
- **ATR (14d):** 14-session mean of True Range (`max(H−L, |H−C_{t-1}|, |L−C_{t-1}|)`), both in INR and divided by `adj_close_t`
- **Volume z-score (20d):** `(volume_t − mean20) / std20` (`NaN` when `std20 == 0`)
- **Benchmark relative strength (20d):** `mom_20d − bench_mom_20d`
- **Forward reference label:** At close of session `t`, predict whether a raw-price trade from `open_{t+1}` to `open_{t+6}` has strictly positive net return after adverse slippage and fees. Unresolved windows are excluded from training.

## 4. Calibration & Portfolio Evaluation

- **Brier score:** `(1/N) Σ (p_i − y_i)^2` (lower is better; compared against a constant historical-frequency baseline).
- **Sharpe ratio:** `((mean(r_d) − r_f/252) / std(r_d)) × √252` with stated annual risk-free rate `r_f = 6%`.
- **Maximum drawdown:** `min_t ((equity_t − max_{s≤t} equity_s) / max_{s≤t} equity_s)`.
- **Paired moving-block bootstrap CI:** Given aligned daily net return differences `d_t = r_D,t − r_B,t`, resample contiguous blocks of length `L = 5` (matching the 5-session holding horizon overlap) with replacement `B = 2000` times using a fixed RNG seed. Take empirical percentile bounds `[2.5%, 97.5%]`. If the CI spans zero, **do not claim superiority**.
