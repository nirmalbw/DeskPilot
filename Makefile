.PHONY: demo check test lint typecheck experiment api ui

demo:
	uv run deskpilot demo

check: lint typecheck test

lint:
	uv run ruff check src tests
	uv run ruff format --check src tests

typecheck:
	uv run mypy src

test:
	uv run pytest

experiment:
	uv run deskpilot experiment

api:
	uv run deskpilot serve

ui:
	cd web && npm run build && npm test
