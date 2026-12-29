# Reproducibility Guide

## Environment Pinning
- Python version: `3.12` (`.venv` created via `uv venv --python 3.12`, locked in `uv.lock`).
- Frontend dependencies: locked in `web/package-lock.json` (Node `24.14.0` locally, CI runs Node `22`).
- Database schema: managed by Alembic (`alembic/versions/`), default SQLite WAL (`PRAGMA foreign_keys=ON`), PostgreSQL 16 compatible (`docker-compose.yml`).

## Hardware Notes (Reference Laptop)
- CPU: 11th Gen Intel Core i5-11400H (6 cores / 12 threads)
- RAM: 16 GB (`16,889,200,640` bytes)
- GPU: Intel UHD visible (`nvidia-smi` unavailable in this environment; all core paths run deterministically on CPU).
- Disk headroom during build: ~5.2 GB free, so local multi-GB model downloads were deferred.

## Deterministic Controls
- Seeded synthetic data generator (`src/deskpilot/research/synthetic.py`) uses an explicit integer seed (default `42`).
- Experiment runner (`src/deskpilot/experiment/runner.py`) records:
  - `seed`, `window_days`, `block_length`, `n_boot`, `provider`, `code_revision` (`git rev-parse HEAD` or `uncommitted`),
  - dataset SHA-256 checksum,
  - environment lock indicator (`uv.lock` SHA-256),
  - peak memory of the whole process (`peak_ram_mb`),
  - raw candidate-level decisions and daily return series in `artifacts/experiment_latest.json`.
- Paired moving-block bootstrap uses an explicit RNG seed (`seed=42`) over aligned trading dates, keeping all symbols together.

## Market Study
```bash
uv run deskpilot study fetch   # download, clean and cross-check (about 3 minutes, 160 MB)
uv run deskpilot study test    # recompute 2020-2026, under a minute
```
- The price archive is pinned to revision `10645f9dd9ec`. The fingerprint of the cleaned prices is stored in `artifacts/market_study.json`.
- `artifacts/market_study_protocol.json` holds the locked design, a fingerprint of the training data, the learned weights and a log of when the test years were opened.
- `study test` stops if the design or the training data has changed, or if any refitted weight moves by more than 0.00001.
- Running it again on the reference laptop gives the same result to every stored digit.

## Exact Reproduction Commands (Windows PowerShell)
```powershell
uv sync --frozen
.\scripts\deskpilot.ps1 demo
.\scripts\deskpilot.ps1 experiment
.\scripts\deskpilot.ps1 check
```

## Exact Reproduction Commands (POSIX / Makefile)
```bash
uv sync --frozen
make demo
make experiment
make check
```

`experiment` uses the provider named in `.env`, or scripted agents if there is none. To be sure it stays offline and free, run `uv run deskpilot experiment --provider fixture`.

## Honesty Labels in Every Artifact
Every report and UI screen explicitly separates:
- `fixture` — deterministic simulated agent outputs (zero inference cost, offline reproducible)
- `recorded` — replay of previously recorded LLM responses
- `ollama` — fresh local model inference (pending locally until Ollama is installed with sufficient disk space)
