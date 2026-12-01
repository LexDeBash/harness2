# Adaptive Codex integration

Harness² can add lightweight task harnessing to ordinary local Codex sessions through lifecycle
hooks. The integration does not keep a daemon running and does not call an additional model merely
to classify a task.

The hook uses four events:

- `SessionStart` checks the local Codex login, selected model, and Harness² configuration once.
  `UserPromptSubmit` refreshes a missing or stale readiness result locally as a fallback.
- `UserPromptSubmit` classifies the prompt with local rules and adds a small context block only for
  substantive tasks. Architecture, migrations, releases, security, and explicit Harness² requests
  receive deeper candidate-and-probe guidance.
- `PostToolUse` records bounded evidence such as changed files, failed operations, commands, and
  mutating external actions. It emits no model context.
- `Stop` requests one completion pass only when the collected evidence indicates material risk.
  Codex's `stop_hook_active` flag prevents a continuation loop.

State is stored under `~/.codex/harness2/state` and entries older than seven days are removed at
session start. If readiness fails, Codex shows the integration error and continues the normal task.

The user-level hook definition is intentionally separate from the repository. Install it as inline
hook tables in `~/.codex/config.toml` and review each Harness² hook in Codex before use.
