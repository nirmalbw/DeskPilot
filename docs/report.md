# DeskPilot — Academic Research Report

**Title:** DeskPilot: Evaluating Multi-Agent Debate for Risk-Controlled Equity Trading  
**Program:** Final-Year B.E. Information Technology  
**Mode:** Paper-first, zero real-money execution (`TradingMode.LIVE_DISABLED`)

---

## 1. Abstract & Research Question

This project asks a concrete empirical question:

> **Given the same historical information and hard risk limits, does a Bull–Bear debate reviewed by a Risk Manager improve trade selection over a quantitative model alone or a single AI reviewer — and what does each additional decision cost in latency and inference spend?**

Rather than claiming novelty for agent roles or optimizing for impressive backtest screenshots, DeskPilot treats a **null or negative result as scientifically valuable**. It builds an auditable, leak-checked, offline-reproducible experimental harness comparing four decision variants over a single frozen out-of-sample candidate stream.

> **Status Disclosure (Honesty Rule):** This report documents the implemented architecture, methodology, safeguards, and experimental protocol. **Measured portfolio return figures, bootstrap confidence intervals, and real local-model (Ollama) inference telemetry are currently `PENDING`** because PyPI bandwidth throttling prevented completing the `.venv` dependency sync in this build environment (see `STATUS.md`), and local Ollama installation was skipped due to hardware/disk constraints. Synthetic fixture runs are strictly labeled simulated and are **never** presented as market returns.

---

## 2. Related Work & Distinctions

DeskPilot cites **TradingAgents** (Xiao, Sun, Luo, & Wang, 2024, [arXiv:2412.20138](https://arxiv.org/abs/2412.20138)) as foundational related work. TradingAgents demonstrated that organizing LLM agents into specialized firm roles (Analysts, Bull/Bear Researchers, Trader, Risk Guardians, Fund Manager) can outperform standalone LLM baselines in equity backtests.

DeskPilot implements its **own independent codebase** with five engineering and methodological distinctions:

1. **Single-Source-of-Truth Pure Math Engine:** Sizing, fees, tick rules, and stress calculations live in `src/deskpilot/math/` using exact `Decimal` arithmetic with zero imports from web, database, broker, or LLM modules — reused identically across backtesting, paper execution, and UI stress previews.
2. **Evidence-Grounded, Fail-Closed Validation:** Agents never emit free-form probabilities or execute trades. They invoke narrow read-only tools returning cutoff-stamped, symbol-masked (`SYN_001`) typed `EvidenceItem` records. Deterministic Python code validates every evidence ID, unit, numeric tolerance, comparison operator direction, `reason_codes` format, and prompt-injection pattern — failing closed to `SYSTEM_FAILURE` (distinct from `VALID_ABSTAIN`).
3. **Controlled Frozen-Stream Experiment:** Instead of letting earlier decisions alter which snapshots a competing variant sees, Variants A/B/C/D evaluate the exact same frozen out-of-sample candidate stream using common reference portfolio evidence, paired with an exposure-matched random-filter baseline and doubled-friction sensitivity run.
4. **Statistical Rigor for Overlapping Returns:** Evaluates predeclared primary contrast `D − B` (mean daily net portfolio return including cash days) via **paired moving-block bootstrap** confidence intervals (`L = 5`, matching the 5-session holding horizon overlap).
5. **Production-Style Execution Safety & Indian Regulatory Gates:** Transactional outbox + atomic cash reservation (`UNIQUE(proposal_id)` + `BEGIN IMMEDIATE` / `SELECT ... FOR UPDATE`), reconcile-before-resubmit crash recovery, Telegram webhook constant-time secret verification and allowlisting, Upstox sandbox host pinning, and hard-disabled live gates reflecting **SEBI Circular `SEBI/HO/MIRSD/MIRSD-PoD/P/CIR/2025/0000013` (Feb 2025)** and phased rollout circular **`2025/132` (Sep 2025, mandatory April 1, 2026)**.

---

## 3. Methodology

### 3.1 Universe, Horizon & Fee Model
- Long-only daily NSE cash equities, INR, 5-session holding horizon (`open_{t+1}` → `open_{t+6}`).
- No leverage, short selling, or derivatives.
- UTC timestamps internally; `Asia/Kolkata` (IST) strictly for display.
- Dated NSE delivery fee schedule (`DEFAULT_NSE_DELIVERY_FEES`, `2026-04-01`): 0.1% STT (buy + sell), 0.015% stamp duty (buy), 0.00297% exchange charge, 0.0001% SEBI fee, 18% GST **only** on brokerage + exchange + SEBI, ₹15.93 DP charge (sell only), configurable adverse slippage (5 bps base; 10 bps doubled-friction sensitivity).

### 3.2 Feature & Prediction Pipeline
- Raw prices (`open_raw`, `high_raw`, `low_raw`, `close_raw`) retained untouched for execution and cash accounting.
- Point-in-time corporate-action adjustment (`adjust_ohlc_point_in_time`) enforces `session_date <= cutoff_date` and `available_at_utc <= cutoff_utc` (handling same-day split + dividend via pre-dividend post-split base).
- Features: 1-day log return, 5/20/60-session momentum, 20-day rolling volatility, 14-day ATR (normalized ratio and PIT raw INR scale), 20-day volume z-score, and 20-day benchmark relative strength.
- Baselines evaluated under purged expanding walk-forward CV (`purge_sessions = horizon + 1 = 6`, `exit_session_date < val_start`, dev labels capped strictly before locked `holdout_dates[0]`):
  1. Constant historical-frequency baseline
  2. Transparent momentum rule
  3. Regularized logistic regression (`SimpleImputer` + `StandardScaler` + `LogisticRegression`, optional chronological `TimeSeriesSplit` calibration)
  4. Histogram gradient boosting (`HistGradientBoostingClassifier`)
- Look-ahead detector (`check_no_lookahead_leakage`) mutates future OHLC, volume, `split_ratio`, `dividend_inr`, and `available_at_utc` after `cutoff_date`, proving clean features stay byte-identical while an injected `shift(-1)` bug is caught immediately.

### 3.3 Experimental Design (A / B / C / D)
| Variant | Decision Rule |
| --- | --- |
| **A** | Quantitative candidates + hard Python risk rules |
| **B** | A + single AI reviewer (same evidence budget & tools) |
| **C** | A + independent Bull & Bear briefs + Risk Manager (no rebuttal) |
| **D** | C + one bounded rebuttal round |

Additional controls:
- **Predeclared primary comparison:** `D − B` mean daily net portfolio return (including cash days).
- **Exploratory isolation comparison:** `D − C` (effect of the single rebuttal round).
- **Equal-weight benchmark:** Daily-rebalanced cost-free benchmark over identical `bt_dates` (forward-fill only; no `bfill` look-ahead).
- **Random-filter baseline:** Randomly retains the same candidate pass count as Variant D to distinguish genuine selection skill from simply holding more cash.
- **Doubled-friction sensitivity:** Re-runs Variant D at `2×` slippage, rates, and DP charge.

---

## 4. Results

| Metric | Value | Source Artifact | Status |
| --- | --- | --- | --- |
| Section 3 sizing proof | 40 sh, ₹10,000 buy, ₹440 planned loss, ₹840 gap loss @ ₹230 | Stdlib check + `tests/test_math_sizing.py` | Math verified statically & in-memory; `pytest` run **PENDING** `.venv` sync |
| Python lint & format | 0 errors, 45/45 files formatted | `ruff.exe check/format --check src tests` | **PASSED** |
| Frontend typecheck, build, tests | 0 TS errors, Vite build 3.35s, **7/7 Vitest tests passed** | `web/` (`npm run typecheck/build/test`) | **PASSED** |
| Independent code & fairness reviews | 2 read-only reviews completed; all BLOCKER/HIGH findings routed & fixed | Subagents `54e19a1d`, `a9e3e8b9` | **COMPLETED** |
| A/B/C/D synthetic cohort run | `D − B` CI, `D − C` CI, Brier scores, Sharpe, drawdowns, telemetry | `artifacts/experiment_latest.json` | **PENDING** `.venv` sync |
| Real local LLM pilot (`OllamaProvider`) | Citation accuracy, veto rate, latency p50/p95, RAM | Pending Ollama install | **PENDING** |
| Live NSE / Telegram / Upstox Sandbox | Real credentials absent | `STATUS.md` | **UNVERIFIED** |

---

## 5. Threats to Validity & Limitations

1. **Synthetic Data ≠ Market Returns:** Default cohort bars are seeded synthetic series. Real NSE equity behavior (fat tails, earnings announcements, circuit limits, regime shifts, survivorship bias) is not captured until a licensed point-in-time feed is connected.
2. **Pretraining Leakage on Masked Tickers:** Masking symbols (`SYN_001`) and using relative session numbers reduces ticker memorization, but cannot *prove* zero LLM pretraining leakage on historical patterns if real data is fed to hosted/pretrained models.
3. **Daily-Bar Ambiguity:** Daily OHLC cannot resolve whether the high or low occurred first intraday. DeskPilot chooses a conservative convention (gap fills at `open_raw` if opened below stop; intraday stops filled after opening exits so proceeds cannot fund same-morning buys).
4. **Offline Fixture Simulation vs Fresh Inference:** Fixture agent outputs verify pipeline mechanics, validation fail-closed behavior, and experiment accounting — they **do not** measure real LLM reasoning quality, latency, or cost.
5. **Non-Circular Moving-Block Bootstrap Power:** On short laptop-scale windows (e.g., 40–48 sessions, `block_length = 5`), standard non-circular MBB slightly underweights endpoints and produces wide confidence intervals.

---

## 6. Citations

1. Xiao, Y., Sun, E., Luo, D., & Wang, W. (2024). *TradingAgents: Multi-Agents LLM Financial Trading Framework*. arXiv:2412.20138. https://arxiv.org/abs/2412.20138
2. Securities and Exchange Board of India (SEBI). (2025, Feb 4). *Safer Participation of Retail Investors in Algorithmic Trading* (Circular No. `SEBI/HO/MIRSD/MIRSD-PoD/P/CIR/2025/0000013`) and phased rollout Circular `2025/132` (Sep 30, 2025; full mandatory effective date Apr 1, 2026). https://www.sebi.gov.in/legal/circulars/feb-2025/safer-participation-of-retail-investors-in-algorithmic-trading_91614.html
3. LangChain / LangGraph Documentation — Persistence & Interrupts. https://docs.langchain.com/oss/python/langgraph/persistence
4. Telegram Bot API Documentation. https://core.telegram.org/bots/api
5. Upstox Developer API Documentation — Sandbox & Algo Trading Circular. https://upstox.com/developer/api-documentation/sandbox/
