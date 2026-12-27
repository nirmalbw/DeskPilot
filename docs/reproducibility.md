# Reproducibility Guide

## Environment Pinning
- Python version: `3.12` (`.venv` created via `uv venv --python 3.12`, locked in `uv.lock`).
- Frontend dependencies: locked in `web/package-lock.json` (Node `24.14.0` locally, CI runs Node `22`).
- Database schema: managed by Alembic (`alembic/versions/0001_initial.py`), default SQLite WAL (`PRAGMA foreign_keys=ON`), PostgreSQL 16 compatible (`docker-compose.yml`).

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
  - raw candidate-level decisions and daily return series in `artifacts/experiment_latest.json`.
- Paired moving-block bootstrap uses an explicit RNG seed (`seed=42`) over aligned trading dates, keeping all symbols together.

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

## Honesty Labels in Every Artifact
Every report and UI screen explicitly separates:
- `fixture` — deterministic simulated agent outputs (zero inference cost, offline reproducible)
- `recorded` — replay of previously recorded LLM responses
- `ollama` — fresh local model inference (pending locally until Ollama is installed with sufficient disk space)
