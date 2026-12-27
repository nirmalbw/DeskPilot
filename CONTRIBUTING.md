# Contributing to DeskPilot

1. Fork the repository and create a branch from `main`.
2. Run the checks before opening a pull request: `make check`, or `.\scripts\deskpilot.ps1 check` on Windows. For UI changes on POSIX, also run `make ui`.
3. Add or update tests for any behaviour you change.

## Ground rules

- Never commit credentials. Copy `.env.example` to `.env`, which is gitignored.
- Use fake values in tests, and never call real broker or Telegram endpoints from them.
- Changes must not weaken the live-trading lock or the hard risk limits.
- Label synthetic results as synthetic.

By contributing, you agree that your work is licensed under the [MIT License](LICENSE).
