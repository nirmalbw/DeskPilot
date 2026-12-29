# DeskPilot REST API Contract (Frozen v1.0.0)

Base URL (local dev): `http://127.0.0.1:8000`
OpenAPI schema served at `/openapi.json` (used to generate `web/src/api/generated.ts`).
All timestamps on the wire are ISO-8601 UTC; UI converts to `Asia/Kolkata` (IST) for display.
All monetary strings are exact INR `Decimal` formatted to 2 decimal places (e.g. `"100000.00"`).

## Endpoints

| Method & Path | Purpose | Security / Isolation |
| --- | --- | --- |
| `GET /api/health` | Mode, halt state, simulated flag, contract version | Read-only |
| `GET /api/proposals` | List candidate/demo proposals with binding constraint & verdict | **Never includes future outcome** |
| `GET /api/proposals/{proposal_id}` | Full replay detail: snapshot bars up to cutoff, masked symbol, evidence pack, Bull/Bear/Rebuttal/Risk Manager reports, sizing breakdown | **Never includes future outcome** |
| `POST /api/proposals/{proposal_id}/reveal` | Reveals subsequent realized/reference outcome on explicit request | **Isolated endpoint — never imported or callable by agent tools** |
| `POST /api/proposals/{proposal_id}/approve` | Approves proposal via token/owner/chat; duplicate returns original order intent with `duplicate: true` | Single-use token, hard risk veto cannot be overridden, atomic cash reservation |
| `POST /api/proposals/{proposal_id}/reject` | Rejects proposal cleanly | Owner/chat check |
| `GET /api/orders` | Account cash/equity, active reservations, order intents, events, fills, ledger entries | Read-only |
| `POST /api/worker/run` | Executes one outbox reconciliation/submission cycle (supports optional simulated crash toggle for demo) | Paper broker only; `LIVE_DISABLED` hard-blocked |
| `GET /api/autopilot` | Live prices, positions, agent decisions and activity | Only in `deskpilot autopilot`; virtual money |
| `POST /api/autopilot` | Pauses/resumes new trades (`enabled`) or requests a scan (`scan_now`) | Cannot bypass limits or the kill switch |
| `POST /api/halt` | Engages or clears kill switch (`halted`, `reason`) | Blocks new exposure; never enables live mode |
| `POST /api/stress` | Pure hypothetical gap & volatility shock sizing recalculation | Stateless — **never modifies any approved proposal** |
| `GET /api/study` | Returns the published market study: results, 95% ranges, yearly returns, backtesting mistakes and data checks | Read-only; 404 if the result file is missing |
| `GET /api/experiment` | Returns frozen A/B/C/D comparison artifact, CIs, equity/drawdown series, disagreements, telemetry, disclosures | Read-only |
