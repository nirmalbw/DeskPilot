# DeskPilot Architecture & Sequence Diagrams

DeskPilot is a **paper-first, modular equity research and risk-controlled trading evaluation platform** built for NSE cash equities (long-only, INR, 5-session holding horizon). Real-money execution stays hard-disabled (`TradingMode.LIVE_DISABLED`).

> **Related work distinction:** Inspired by TradingAgents (`arXiv:2412.20138`, Xiao et al., 2024), DeskPilot implements its own clean pipeline rather than cloning the paper's codebase. Key distinctions: (1) strict **single source of truth** Python sizing library isolated from LLM/web/broker code, (2) **symbol masking + cutoff-stamped typed read-only tools** with deterministic citation/operator/unit validation (never trusting LLM self-rated confidence as probability), (3) **paired moving-block bootstrap** evaluation over a frozen candidate stream comparing Variants A/B/C/D at matched portfolio constraints, (4) durable **transactional outbox + reconcile-before-resubmit** execution state machine with human-in-the-loop Telegram/UI approvals, and (5) explicit SEBI/NSE retail algo-trading compliance gates.

## High-Level System Architecture

```mermaid
flowchart TD
    Data["CSV / Parquet / Seeded Synthetic Bars"] --> Research["Research Engine (data, features, models, walkforward, backtest)"]
    Research --> Frozen["Frozen Out-of-Sample Candidate Stream (cutoff UTC, masked symbol)"]
    Frozen --> Tools["Typed Read-Only Tools (get_features, get_model_forecast, get_liquidity, run_stress_scenario)"]
    Tools --> Agents["LangGraph Debate Pipeline (Bull, Bear, Rebuttal, Risk Manager)"]
    Agents --> Validator["Evidence & Schema Validator (fail-closed)"]
    Math["Pure Math Library (fees, sizing, stress, metrics) — ZERO IO"] --> RiskGate["Hard Python Risk Engine"]
    Validator --> RiskGate
    RiskGate --> DB["Operational DB (SQLAlchemy + Alembic: SQLite WAL / PostgreSQL)"]
    DB --> Approval["Human Approval (UI / Telegram Webhook w/ secret + allowlist)"]
    Approval --> Outbox["Transactional Outbox & Cash Reservation"]
    Outbox --> Worker["Execution Worker (reconcile-before-resubmit)"]
    Worker --> Paper["PaperBroker (default)"]
    Worker --> MegaBull["MegaBull virtual account (autopilot)"]
    Worker --> Sandbox["Upstox Sandbox Adapter (optional, mocked-HTTP tested)"]
    Worker -.-> Live["LiveDisabledAdapter (hard-blocked)"]
    DB --> API["FastAPI (OpenAPI; /reveal isolated from all agent tools)"]
    API --> UI["React + TypeScript Research Terminal"]
```

## Module Dependency Rules

- `src/deskpilot/math/` imports **only** Python stdlib, `pydantic`, `numpy`/`scipy` (no DB, web, broker, or agent imports).
- `src/deskpilot/agents/tools.py` **never** imports `reveal` endpoints, future bars past `cutoff_utc`, broker clients, credentials, or repository files.
- `src/deskpilot/study/` **never** imports agent, broker or database code. It shares the fee schedule and the bootstrap in `math/`.
- Real symbols (`RELIANCE`, `ACME-SYN`) stay inside the trusted application layer; historical experiment prompts receive masked IDs (`SYN_001`) and relative session numbers (`0`, `-1`, `-5`).

## Approval, Reservation & Crash-Recovery Sequence

```mermaid
sequenceDiagram
    participant U as User (UI / Telegram)
    participant A as Approval Service
    participant DB as Operational DB
    participant W as Outbox Worker
    participant B as PaperBroker

    U->>A: Approve(proposal_id, token, actor_id, chat_id, mode)
    A->>DB: BEGIN IMMEDIATE
    A->>DB: Verify token, owner, chat, mode, not expired, not halted, risk_passed
    A->>DB: INSERT approval (UNIQUE proposal_id)
    A->>DB: INSERT cash_reservation (UNIQUE proposal_id)
    A->>DB: INSERT order_intent (UNIQUE proposal_id, client_order_id)
    A->>DB: INSERT outbox_event (PENDING)
    A->>DB: COMMIT
    Note over U,DB: Duplicate approval hits UNIQUE(proposal_id) and returns original order_intent_id

    W->>DB: Load PENDING / UNKNOWN_OUTCOME intent
    W->>B: get_order_by_client_id(client_order_id)
    B-->>W: None (first submission)
    W->>DB: Mark PENDING_SUBMISSION, recheck halt/expiry/price/cash
    W->>B: submit_order(client_order_id, qty, price_cap)
    B-->>W: Accepted + Filled
    Note over W,DB: Simulated crash happens here before local DB commit
    W->>DB: State left UNKNOWN_OUTCOME

    Note over W,B: Worker restarts
    W->>B: get_order_by_client_id(client_order_id)
    B-->>W: Existing order (FILLED) — ZERO duplicate submission
    W->>DB: Record fill, consume reservation, update cash/position, write ledger entry
```

## Experiment Variant Architecture (A / B / C / D)

```mermaid
flowchart LR
    Stream["Frozen Candidate Stream (common reference portfolio evidence)"] --> A["Variant A: Quant + Hard Risk Rules"]
    Stream --> B["Variant B: A + Single AI Reviewer"]
    Stream --> C["Variant C: A + Independent Bull & Bear + Risk Manager"]
    Stream --> D["Variant D: C + One Bounded Rebuttal Round"]
    A --> Sim["Isolated Portfolio Simulator (identical fees, cap, fills, risk limits)"]
    B --> Sim
    C --> Sim
    D --> Sim
    Sim --> Stats["Paired Moving-Block Bootstrap CI (D-B primary, D-C rebuttal isolation)"]
```

## Market Study Pipeline

The study runs on its own, apart from the trading system. Choosing a model and judging it are separate commands, and the second refuses to run if anything locked by the first has changed.

```mermaid
flowchart LR
    Archive["Public NSE price archive (pinned revision)"] --> Panel["Cleaned prices (renames joined, splits repaired)"]
    Upstox["Upstox daily prices"] -.->|"cross-check"| Panel
    Panel -->|"2010–2019 only"| Freeze["study freeze: choose the model, lock the design"]
    Freeze --> Lock["market_study_protocol.json"]
    Lock --> Test["study test: refit, check against the lock, judge 2020–2026"]
    Panel --> Test
    Test --> Result["market_study.json"]
    Result --> API["GET /api/study"]
    Result --> UI["Market Study tab (also bundled for offline use)"]
```
