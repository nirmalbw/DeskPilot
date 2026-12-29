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

### 2:15 – 3:00 | The Market Study & an Honest Negative Result
1. Switch to **Market Study**. State the result first: trained on 2010–2019, the model made 12.7% a year in 2020–2026, and the average stock made 17.0%.
2. Point to **Why the model fell behind**: volatile stocks lost money before 2020 and did well afterwards.
3. Point to **How to turn 12.7% into 66.9%**: the same model looks brilliant once common backtesting mistakes are added. That is why the design was locked before the test years were opened.
4. Close on the open question. The debate comparison runs end to end, but its offline agents follow a script, so **Experiment Comparison** shows no difference between B and D. A run with a real language model is the next step.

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
9. **Results & Honest Limitations** — The market study on real prices (`artifacts/market_study.json`), then the scripted debate run (`artifacts/experiment_latest.json`), which checks the machinery only.
10. **Takeaways & Future Work** — A recorded debate run with a real language model, new data to check the momentum lead, disposable PostgreSQL multi-connection CI.
