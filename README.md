# DeskPilot — Evaluating Multi-Agent Debate for Risk-Controlled Equity Trading

[![CI](https://github.com/Nirmalbw/DeskPilot/actions/workflows/ci.yml/badge.svg)](https://github.com/Nirmalbw/DeskPilot/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

> **Paper-first research prototype.** All defaults run offline on deterministic synthetic bars and simulated fixture agent outputs (`PAPER` mode). Real-money execution is hard-disabled. Never present synthetic returns as live market returns.

**Core research question:** Given the same historical information and hard risk limits, does a Bull–Bear debate reviewed by a Risk Manager improve trade selection over a quantitative model alone or a single AI reviewer — and what does each additional decision cost in latency and inference spend?

**Related work:** Cites **TradingAgents** ([arXiv:2412.20138](https://arxiv.org/abs/2412.20138), Xiao et al., 2024) as related work. DeskPilot implements its own pipeline with strict single-source-of-truth Python risk math, cutoff-stamped masked read-only tools, deterministic citation/operator validation, paired moving-block bootstrap evaluation over a frozen candidate stream, transactional outbox crash recovery, and SEBI/NSE Apr 2026 compliance gates.

## 5-Minute Quickstart

### Prerequisites
- Python `3.12` + [`uv`](https://docs.astral.sh/uv/)
- Node.js `20+` + `npm` (for the React research terminal under `web/`)
- Zero API keys, zero paid infrastructure, zero Docker required for the default offline demo.

### Windows PowerShell
```powershell
uv sync --frozen
.\scripts\deskpilot.ps1 demo        # Runs exact Section 3 slice (40 sh, ₹440 vs ₹840, dup & crash recovery)
.\scripts\deskpilot.ps1 experiment  # Runs frozen A/B/C/D evaluation -> artifacts/experiment_latest.json
.\scripts\deskpilot.ps1 check       # Runs Ruff, mypy, pytest, UI typecheck/build/Vitest
.\scripts\deskpilot.ps1 api         # Starts FastAPI on http://127.0.0.1:8000
```

### POSIX / Make
```bash
uv sync --frozen
make demo
make experiment
make check
make api
```

### Launch the Research Terminal UI
```bash
cd web
npm install
npm run dev   # http://127.0.0.1:5173 (proxies /api to :8000; falls back cleanly to offline fixtures)
```

## Optional Integrations
Copy `.env.example` to `.env` and fill in only what you need. `.env` is gitignored; never commit it.

```bash
uv run deskpilot integrations   # shows whether Telegram/Upstox settings are present; prints no secrets
```

Telegram currently runs as an offline simulator, and the Upstox client targets the sandbox only.

## Documentation Map
- [Architecture & Sequence Diagrams](docs/architecture.md)
- [API Contract (Frozen v1.0.0)](docs/api.md)
- [Plain-English Formulas & Worked Examples](docs/formulas.md)
- [Threat Model & SEBI/Upstox Compliance](docs/threat_model.md)
- [Reproducibility Guide](docs/reproducibility.md)
- [Academic Research Report](docs/report.md)
- [3-Minute Viva Demo Script & Slide Outline](docs/demo_script.md)
- [Milestone Teaching Notes & Exercises](docs/milestones_teaching.md)
- [Project Status & Agent Assignment Log](STATUS.md)

## Safety & Limitations
- Real-money execution is hard-locked (`LiveDisabledAdapter` raises `LiveTradingDisabledError`).
- Telegram live webhook delivery, Upstox sandbox live calls, Docker PostgreSQL tests, and local Ollama inference are implemented cleanly and explicitly labeled **unverified** where external credentials/binaries are absent.
- For research and education only. This is not investment advice.

## Contributing & License
See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md). Released under the [MIT License](LICENSE).
