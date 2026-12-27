# DeskPilot Threat Model & Regulatory Compliance Matrix

## Trust Boundaries

1. **LLM Runtime Boundary (Untrusted Output):** Bull, Bear, Single Reviewer, and Risk Manager outputs are treated as untrusted text/JSON. No arbitrary Python execution, no filesystem/repo access, no broker credentials, no internet access.
2. **Evidence / Tool Boundary:** Tools are strictly read-only, typed, cutoff-stamped (`cutoff_utc`), and masked (`SYN_001`). Prompt-injection strings embedded in data payloads are sanitized/flagged and never alter tool permissions or hard risk rules.
3. **Future-Outcome Isolation Boundary:** `/api/proposals/{id}/reveal` is isolated from all agent tools and experiment runner inputs. Decision replay hides future bars until explicitly revealed by the user.
4. **Approval Boundary (Telegram / UI):** Single-use proposal token bound to immutable `proposal_id`, `owner_id`, `chat_id`, `account_id`, `mode`, and `expires_at_utc`. Callback payloads never accept price or quantity.
5. **Broker / Real-Money Boundary:** Paper, Sandbox, and Live configs/secrets/endpoints are strictly separated. `LiveDisabledAdapter` raises `LiveTradingDisabledError` unless *every* compliance gate is explicitly configured outside Telegram.

## Threats & Mitigations

| Threat | Mitigation | Verification |
| --- | --- | --- |
| Fabricated evidence ID / hallucinated number | Strict validator checks `evidence_id` exists in snapshot, unit matches, comparison operator evaluates true against verified Python value | `tests/test_agents.py` adversarial suite |
| Reversed comparison (e.g., claiming `0.01 < 0.02` when actual is `0.03`) | Operator evaluated deterministically against tool value in code | `tests/test_agents.py` |
| Prompt injection embedded in news/metric note | Narrow schema (`extra="forbid"`), role cannot call broker/change sizing, fail-closed `VETO`/`ABSTAIN` | `tests/test_agents.py` |
| Look-ahead bias / data leakage | Strict `as_of_utc` cutoff filtering, purged walk-forward splits, locked holdout, intentional-leakage detector | `tests/test_research.py` |
| Pretraining leakage on famous ticker names | Masked symbols (`SYN_001`) and relative session numbers (`0, -1, -5`) sent to models; residual limitation disclosed | `docs/report.md` |
| Double-click / concurrent approval race | DB `UNIQUE(proposal_id)` on `approvals`, `cash_reservations`, `order_intents` + `BEGIN IMMEDIATE` serialization | `tests/test_execution.py` |
| Two proposals competing for same cash | Remaining cash computed as `account.cash - sum(active_reservations)` inside atomic transaction | `tests/test_execution.py` |
| Worker crash after broker accept before local commit | Reconcile via `broker.get_order_by_client_id()` before any resubmit; persistent uncertain state moves to `FROZEN_MANUAL_REVIEW` | `tests/test_execution.py` |
| Unauthorized Telegram webhook / callback spoof | Constant-time `X-Telegram-Bot-Api-Secret-Token` validation (`hmac.compare_digest`), sender & private chat allowlist, prompt `query.answer()` | `tests/test_integrations.py` |
| Stale/vetoed proposal approved or user overriding veto | Hard risk veto fails closed; user override forbidden; recheck expiry, halt, price cap, and risk before broker submission | `tests/test_execution.py`, `tests/test_e2e_demo.py` |
| Accidental live trading or secret leakage | `DESKPILOT_LIVE_ENABLED=false` default, kill switch default `true`, Telegram cannot enable live mode, `.env` gitignored | `tests/test_integrations.py` |
| Unattended live exit without broker protection | Live adapter requires explicit per-order exit instruction approval and blocks unattended live exits | `tests/test_integrations.py` |

## SEBI & Upstox Retail Algo-Trading Compliance Notes

Reference circulars checked during implementation:
- **SEBI Circular `SEBI/HO/MIRSD/MIRSD-PoD/P/CIR/2025/0000013` (Feb 4, 2025)** and phased rollout circular **`SEBI/HO/MIRSD/MIRSD-PoD/P/CIR/2025/132` (Sep 30, 2025)** — full mandatory implementation effective **April 1, 2026**.
- **Upstox API Algo Trading Circular** & Sandbox docs (`https://api-sandbox.upstox.com/v2/order/place`, `X-Algo-Name` header, static IP whitelisting).

| Requirement | DeskPilot Handling |
| --- | --- |
| Broker principal-agent & empanelment | Disclosed as requirement before any live use; DeskPilot runs paper-only |
| Unique exchange Algo-ID / `X-Algo-Name` | `LiveDisabledAdapter` requires configured `algo_name` matching broker dashboard (never internal Algo ID) |
| Static IP whitelisting | `LiveDisabledAdapter` checks `static_ip_registered=True` gate |
| White-box vs Black-box classification | DeskPilot documents rules openly (white-box research prototype); warns that commercial black-box distribution requires RA registration |
| Kill switch & hard monetary caps | Hard kill switch + daily loss/drawdown/per-symbol caps; Telegram cannot turn live mode on |
| Real-money prohibition in build | Hard-locked `LIVE_DISABLED` mode; zero real credentials or live orders |
