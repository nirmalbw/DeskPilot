# DeskPilot — Evaluating Multi-Agent Debate for Risk-Controlled Equity Trading

[![CI](https://github.com/Nirmalbw/DeskPilot/actions/workflows/ci.yml/badge.svg)](https://github.com/Nirmalbw/DeskPilot/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

An AI trading desk for Indian stocks, built so that its claims can be checked. A Bull and a Bear agent argue over each trade and a Risk Manager rules on it. Plain Python then verifies every number they cited, sets the position size and has the last word.

It trades **virtual money only**. Real-money execution is disabled in code.

![Market study: a model trained on 2010–2019 made 12.7% a year in 2020–2026, against 17.0% for the average stock](docs/images/market-study.png)

## Market study: trained on 2010–2019, tested on 2020–2026

A model learned to rank the 200 most-traded NSE companies from 20 price and volume signals. Every choice was fixed using data up to 2019 before the test years were opened.

| 2020–2026 | Return a year | Sharpe | Worst drop |
| --- | ---: | ---: | ---: |
| Trained model, after costs | 12.7% | 0.47 | −30.3% |
| Average of the same 200 stocks, no costs | 17.0% | 0.59 | −41.4% |
| Nifty 50 index | 11.1% | 0.35 | −38.4% |
| Momentum rule, after costs | 31.8% | 0.93 | −38.0% |

- **The model did not beat the average stock.** It grew 3.6% a year slower, with a 95% range of −12.7% to +5.8%.
- **It had learned a pattern that stopped holding.** The most volatile stocks lost money before 2020, so the model learned to avoid them. After 2020 they did well.
- **An untrained rule did better.** Buying the past year's strongest stocks beat the average by 12.7% a year (95% range +0.7% to +26.7%). That comparison was made after the test years were opened, so it needs new data before anyone relies on it.
- **Common backtesting mistakes would have hidden all this.** The same model over the same years shows 66.9% a year if it is tested on companies that are large today, trained on the test years and allowed to trade for free.

The method, data checks and limits are in [docs/market_study.md](docs/market_study.md). These are historical simulations, not a live record or investment advice.

## What is inside

- **A debate with checked evidence.** Agents see masked symbols and time-stamped evidence. Code checks the value, unit and comparison behind each claim, and any failure means no trade.
- **Risk rules the AI cannot override.** Position size, fees and stops are exact `Decimal` arithmetic in [src/deskpilot/math/](src/deskpilot/math/), separate from the agents.
- **Orders that survive a crash.** Approving a trade reserves the cash and creates the order in one database transaction. After a crash, the worker asks the broker what happened before it sends anything again.
- **An autopilot on live prices.** During NSE hours it scans, debates and places virtual trades on its own.
- **A research terminal.** The React interface also runs without a server, using bundled data.

![Decision replay: Bull and Bear agents argue over a trade, with every cited number checked](docs/images/decision-replay.png)

**The open question:** does a Bull–Bear debate pick better trades than a quantitative model or a single AI reviewer, and what does each extra decision cost? The comparison runs end to end, but its offline agents are scripted and give the same verdicts with or without a debate. Answering it needs a recorded run with a real language model.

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

### Reproduce the market study
```bash
uv run deskpilot study show    # print the published result; needs no data
uv run deskpilot study fetch   # download and check 18 years of NSE prices (about 3 minutes, 160 MB)
uv run deskpilot study test    # recompute the 2020-2026 result from the locked design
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
uv run deskpilot integrations   # shows whether integration settings are present; prints no secrets
```

Telegram currently runs as an offline simulator, and the Upstox client targets the sandbox only.

### Live prices and paper trading (MegaBull)
[MegaBull](https://megabull.in/paper-trading-api-india.html) provides NSE/BSE prices and a virtual-money account. Generate a key in your MegaBull profile and set `DESKPILOT_MEGABULL_API_KEY` in `.env`. Keys expire after one month.

```bash
uv run deskpilot paper price RELIANCE TCS
uv run deskpilot paper account
uv run deskpilot paper buy RELIANCE 1               # virtual market order
uv run deskpilot paper buy RELIANCE 1 --limit 1200  # virtual limit order
uv run deskpilot paper orders
uv run deskpilot paper positions
uv run deskpilot paper cancel ORDER_ID
```

These commands place manual virtual orders, outside the autopilot's risk limits.

### AI autopilot (real prices, virtual money)
Needs `DESKPILOT_MEGABULL_API_KEY` and `GROQ_API_KEY` in `.env`. Build the web UI once, then start it:

```bash
cd web && npm install && npm run build && cd ..
uv run deskpilot autopilot          # web UI at http://127.0.0.1:8000
uv run deskpilot autopilot --once   # one cycle, no web UI
```

During NSE hours it scans ten large stocks every 15 minutes:

1. A trend rule on real daily prices (Upstox public data) picks candidates: the Nifty 50 and the stock must be above their 200-day averages, and the stock must be up over 126 sessions. Stronger trends go first.
2. Python sizes the trade: 0.5% of equity at risk, 10% per stock, 50% in total, at most 5 positions.
3. Bull, Bear, two rebuttals and a Risk Manager debate it. Every number they cite is checked, and any failure means no trade.
4. A PASS is approved and sent to MegaBull automatically.
5. Rules sell at the stop (4× the average daily range) or after a close below the 200-day average. There is no time limit. New trades stop after a 2% daily loss or a 10% drawdown.

The kill switch stops everything, including stop-loss sells. "Pause new trades" keeps exits running. Stops only work while the program is running. In a replay of 2022–2026 prices the trend rule only slightly beat break-even after costs and trailed buy and hold, so do not treat it as a proven money-maker. That replay does not include the AI agents or dividends.

## Documentation Map
- [Market Study: Method, Results & Limits](docs/market_study.md)
- [Architecture & Sequence Diagrams](docs/architecture.md)
- [API Contract (Frozen v1.0.0)](docs/api.md)
- [Plain-English Formulas & Worked Examples](docs/formulas.md)
- [Threat Model & SEBI/Upstox Compliance](docs/threat_model.md)
- [Reproducibility Guide](docs/reproducibility.md)
- [Academic Research Report](docs/report.md)
- [3-Minute Viva Demo Script & Slide Outline](docs/demo_script.md)
- [Milestone Teaching Notes & Exercises](docs/milestones_teaching.md)
- [Project Status & Agent Assignment Log](STATUS.md)

## Related Work
Cites **TradingAgents** ([arXiv:2412.20138](https://arxiv.org/abs/2412.20138), Xiao et al., 2024) as related work. DeskPilot implements its own pipeline with strict single-source-of-truth Python risk math, cutoff-stamped masked read-only tools, deterministic citation/operator validation, paired moving-block bootstrap evaluation over a frozen candidate stream, transactional outbox crash recovery, and SEBI/NSE Apr 2026 compliance gates.

## Safety & Limitations
- The default demo runs on synthetic bars and simulated agent outputs. Those numbers are never market returns.
- Real-money execution is hard-locked (`LiveDisabledAdapter` raises `LiveTradingDisabledError`).
- Telegram live webhook delivery, Upstox sandbox live calls, Docker PostgreSQL tests, and local Ollama inference are implemented cleanly and explicitly labeled **unverified** where external credentials/binaries are absent.
- For research and education only. This is not investment advice.

## Contributing & License
See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md). Released under the [MIT License](LICENSE).
