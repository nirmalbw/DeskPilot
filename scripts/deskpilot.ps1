param(
    [Parameter(Position = 0)]
    [ValidateSet("demo", "check", "lint", "typecheck", "test", "experiment", "api", "ui", "audit")]
    [string]$Task = "check"
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $RepoRoot

try {
    switch ($Task) {
        "demo" {
            uv run deskpilot demo
        }
        "lint" {
            uv run ruff check src tests
            if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
            uv run ruff format --check src tests
        }
        "typecheck" {
            uv run mypy src
        }
        "test" {
            uv run pytest
        }
        "check" {
            Write-Host "=== Ruff check ==="
            uv run ruff check src tests
            if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
            Write-Host "=== Ruff format check ==="
            uv run ruff format --check src tests
            if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
            Write-Host "=== mypy ==="
            uv run mypy src
            if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
            Write-Host "=== pytest ==="
            uv run pytest
            if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
            if (Test-Path "web/package.json") {
                Write-Host "=== Frontend typecheck/build/test ==="
                Push-Location web
                try {
                    npm run typecheck
                    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
                    npm run build
                    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
                    npm test
                } finally {
                    Pop-Location
                }
            } else {
                Write-Host "SKIPPED: web/package.json not present yet"
            }
            Write-Host "SKIPPED: PostgreSQL Docker test (requires Docker + DESKPILOT_DATABASE_URL)"
            Write-Host "SKIPPED: Network dependency audits (run '.\scripts\deskpilot.ps1 audit')"
        }
        "experiment" {
            uv run deskpilot experiment
        }
        "api" {
            uv run deskpilot serve
        }
        "ui" {
            Push-Location web
            try {
                npm run build
                if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
                npm test
            } finally {
                Pop-Location
            }
        }
        "audit" {
            Write-Host "=== Python pip-audit (requires network) ==="
            uv run --group audit pip-audit
            if (Test-Path "web/package.json") {
                Write-Host "=== npm audit (requires network) ==="
                Push-Location web
                try { npm audit } finally { Pop-Location }
            }
        }
    }
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}
