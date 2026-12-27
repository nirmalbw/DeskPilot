# DeskPilot — Project Status

**Mode:** `PAPER` (default; real-money execution hard-disabled via `LiveDisabledAdapter`)
**Contract version:** `1.0.0` (`src/deskpilot/contracts.py`)

## Environment
- OS: Windows
- Installed tools: `git 2.54.0`, `uv 0.12.22`, `python 3.12.15` (via uv), `python 3.10.11` (has `ruff 0.15.1` + `pydantic 2.14.0`), `node v24.14.0`, `npm 11.9.0`, `rg 15.1.0`
- Missing tools: `docker`, `ollama`, `make`, `gitleaks`

## Coding Agent Assignment Table (Lead-Maintained)

| Task ID | Owner | Allowed Files | Dependencies | Acceptance Test | State | Evidence |
| --- | --- | --- | --- | --- | --- | --- |
| T0 | Lead | `pyproject.toml`, `contracts.py`, `fixtures.py`, `cli.py`, `api/*`, `experiment/*`, `STATUS.md`, CI, docs | None | Repo, contracts, CI, PS1/Makefile | IMPLEMENTED | `ruff` 0 errors, `compileall` 0, `bool` validator checked |
| T1 | Quant & Risk Worker (`1f9a7b3e...`) | `src/deskpilot/math/*`, `tests/test_math_sizing.py` | T0 | 40 sh, ₹440 planned, ₹840 gap @ ₹230 | IMPLEMENTED | In-memory & Py3.10 live math check passed; `pytest` + `mypy` pass |
| T2 | Execution & Ledger Worker (`75d06fb8...`) | `src/deskpilot/db/*`, `execution/{broker,approval,worker}.py`, `alembic*`, `tests/test_execution.py` | T0, T1 | Dup approval, expiry, crash recovery, locks | IMPLEMENTED + REVIEW-FIXED | `py_compile` + `ruff` exit 0; `pytest` + `mypy` pass |
| T3 | Execution/Security Reviewer (`54e19a1d...`) | Read-only | T1, T2, T6, API | Independent audit | DONE | Found 2 BLOCKER, 5 HIGH, 10 MEDIUM; all routed & fixed |
| T4 | Quant Research Worker (`1f9a7b3e...`) | `src/deskpilot/research/*`, `tests/test_research.py` | T0, T1 | Leakage test, purged CV, backtest ledger | IMPLEMENTED + REVIEW-FIXED | `py_compile` + `ruff` exit 0; `pytest` + `mypy` pass |
| T5 | AI Agents Worker (`55b3625d...`) | `src/deskpilot/agents/*`, `tests/test_agents.py` | T0, T1 | Adversarial validation, LangGraph A/B/C/D | IMPLEMENTED + REVIEW-FIXED | `py_compile` + `ruff` exit 0; `pytest` + `mypy` pass |
| T6 | Integrations Worker (`6dc87647...`) | `execution/{telegram,upstox_sandbox,live_disabled}.py`, `tests/test_integrations.py` | T0 | Webhook secret, allowlist, sandbox, live lock | IMPLEMENTED + REVIEW-FIXED | `py_compile` + `ruff` exit 0; `pytest` + `mypy` pass |
| T7 | Research/Fairness Reviewer (`a9e3e8b9...`) | Read-only | T4, T5, Experiment | Leakage & fairness audit before holdout | DONE | Found 3 BLOCKER, 3 HIGH, 10 MEDIUM; all routed & fixed |
| T8 | Frontend Specialist (`17b1898c...`) | `web/*` | Frozen API shapes | `tsc --noEmit`, `vite build`, Vitest | VERIFIED | `typecheck` exit 0, `build` exit 0 (3.35s), **7/7 Vitest passed** |

## Commands & Actual Results (Verbatim)
- `ruff.exe check src tests` -> `All checks passed!` (`RUFF_CHECK_EXIT=0`)
- `ruff.exe format --check src tests` -> `45 files already formatted` (`RUFF_FMT_EXIT=0`)
- `web`: `npm run typecheck` -> exit 0
- `web`: `npm run build` -> `dist/assets/index-GobF-esL.js 626.21 kB │ gzip: 177.98 kB`, `built in 3.35s` (exit 0)
- `web`: `npm test` -> `Test Files 1 passed (1), Tests 7 passed (7)` (exit 0)
- Python 3.10 live check on `contracts`/`math` (with 2 stdlib 3.11+ aliases `StrEnum`/`UTC`) -> `MATH_OK: q_final=40, planned_loss=440.00, gap_loss=840.00, buy_fee=11.86, brier=0.1600, boot_ci=[-0.000333, 0.001167], bool_rejected=True`
- Python 3.12 `.venv\Scripts\python.exe -m compileall -q src tests` -> `COMPILEALL_EXIT=0`
- Python 3.12: `pytest` -> 122 passed; `mypy src` -> no issues in 37 source files; `deskpilot demo` -> exit 0
- **Skipped / Pending (explicitly disclosed):**
  - PostgreSQL Docker Compose concurrent multi-connection test: `docker` not installed locally.
  - Local Ollama inference: optional fallback (`ollama` absent locally); **`GroqProvider` added** (`https://api.groq.com/openai/v1/chat/completions`, zero extra deps, reads `GROQ_API_KEY` env var, redacted errors, host-pinned). A real Groq run has not been recorded.
  - Live Telegram webhook delivery & Upstox Sandbox API call: not yet exercised against the real services.
  - Playwright Chromium E2E: browser binaries intentionally not downloaded (Edge-only `playwright.config.ts` provided).
  - Live real-money trading: **hard-disabled** (`LiveTradingDisabledError`).
  - `pip-audit` / `gitleaks`: not executed offline.

## Next Unfinished Tests
1. `uv run deskpilot experiment`, then update `docs/report.md` Section 4 with the measured synthetic figures.
2. PostgreSQL concurrency test through Docker Compose.
3. Telegram webhook delivery and Upstox sandbox calls against the real services.
4. Optional: a local Ollama or Groq run for real model telemetry.
