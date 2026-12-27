# DeskPilot 3-Minute Viva Demo Script & Slide Outline

## Three-Minute Live Demo Flow

### 0:00 – 0:45 | Disagreement & Evidence Verification (Decision Replay)
1. Open the DeskPilot UI (`Decision Replay` tab) — point out the persistent **`PAPER MODE · SIMULATED FIXTURES · LIVE TRADING DISABLED`** banner.
2. Select `prop_slice1_001` (`SYN_001`). Note that **future bar outcomes are hidden by default**.
3. Click a Bull citation (`ev_mom5_001` / `ev_prob_001`) and a Bear citation (`ev_gap_001` / `ev_vol_001`) to highlight the exact verified Python `EvidenceItem`, unit, operator check, and UTC/IST cutoff.
4. Emphasize why agents cannot see raw tickers, broker credentials, or the isolated `/reveal` endpoint.

### 0:45 – 1:30 | The 40-Share Calculation & Double-Click Approval
1. Walk through the 5 sizing caps on screen:
   - Risk budget: ₹100,000 × 0.5% = ₹500 → `floor(500 / (250 − 240 + 1)) = 45`
   - Exposure cap: 10% = ₹10,000 → `floor(10,000 / 250) = 40` (**binding constraint**)
   - Planned loss at stop: ₹440 vs **gap shock at ₹230: ₹840** (stop ≠ ceiling!)
2. Click **Approve**, then immediately click **Approve** again (or `Test Duplicate`). Show the duplicate badge pointing to the **original `order_intent_id`** — still 1 cash reservation and 1 order intent.

### 1:30 – 2:15 | Worker Crash & Reconciliation Recovery
1. Switch to **Order History & Recovery**.
2. Click **Simulate Crash After Broker Accept** — show state paused in `UNKNOWN_OUTCOME` while `broker_order_count = 1`.
3. Click **Run Worker** — show reconciliation via `client_order_id` (`get_order_by_client_id`) settling the existing fill with **zero duplicate submission**, exact cash delta, and full ledger conservation.

### 2:15 – 3:00 | Experiment Comparison & Honest Failure Case
1. Switch to **Experiment Comparison** and toggle `A / B / C / D` + `Equal-Weight B&H` + `Random Filter`.
2. State the predeclared primary metric (`D − B` mean daily net return) and read the **paired moving-block bootstrap 95% CI** honestly (if it spans zero, explicitly say superiority is not supported!).
3. Click a disagreement row where **debate hurt** (missed winner or took a loss; clearly label synthetic fixture examples if running offline) and explain why a negative/null finding is valuable.

---

## Slide Outline (10 Slides for Final-Year Viva)

1. **Title & Research Question** — Does Bull–Bear debate + Risk Manager beat quant alone or a single reviewer under identical risk limits, and at what latency/cost?
2. **Related Work & Distinctions** — Citing TradingAgents (`arXiv:2412.20138`) + DeskPilot's 5 concrete engineering additions.
3. **System Architecture** — Pure math library, cutoff-safe research engine, fail-closed LangGraph agents, durable DB outbox, isolated UI.
4. **Position Sizing & Gap Risk Math** — Section 3 worked example (40 shares, ₹440 vs ₹840).
5. **Leak-Free Quantitative Pipeline** — PIT adjustments, purged walk-forward folds, locked holdout, intentional-leakage detector.
6. **Evidence Validation & Threat Model** — Masked symbols, strict operator/unit validator, prompt-injection defense, fail-closed vs `VALID_ABSTAIN`.
7. **Execution Safety & Regulatory Gates** — Double-click idempotency, crash reconciliation, Telegram webhook security, SEBI Apr 2026 / Upstox gates.
8. **Experimental Design (A / B / C / D)** — Frozen candidate stream, common evidence, random filter, doubled friction, moving-block bootstrap.
9. **Results & Honest Limitations** — Measured figures from `artifacts/experiment_latest.json` (explicitly labeling synthetic + fixture replay vs pending real Ollama run).
10. **Takeaways & Future Work** — Real NSE licensed feed, real Ollama local pilot, disposable PostgreSQL multi-connection CI.
