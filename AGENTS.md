## Agent skills

### Issue tracker

Issues and specs tracked in GitHub Issues (`michel4j/gtkdm`, via `gh` CLI). See `docs/agents/issue-tracker.md`.

### Triage labels

Default five canonical labels (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context (`GLOSSARY.md` + `docs/adr/` at repo root). See `docs/agents/domain.md`.

### Commands
- Run the full test suite: `uv run python -m unittest`
- Run a specific test: `uv run python -m unittest tests.test_video` (or `uv run python -m unittest tests/test_video.py`)
