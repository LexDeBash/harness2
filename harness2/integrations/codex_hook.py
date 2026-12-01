# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Adaptive Harness² lifecycle hooks for ordinary local Codex tasks."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable

STATE_ROOT = Path(
    os.environ.get("HARNESS2_CODEX_HOOK_STATE", Path.home() / ".codex" / "harness2" / "state")
).expanduser()
READINESS_MAX_AGE = 10 * 60
REFLECTION_MARKER = "[HARNESS2_REFLECTION]"

ACTION_TERMS = (
    "add ",
    "build ",
    "change ",
    "commit",
    "create ",
    "deploy",
    "fix ",
    "implement",
    "install",
    "migrate",
    "push",
    "refactor",
    "remove ",
    "update ",
    "добав",
    "запуш",
    "измен",
    "исправ",
    "коммит",
    "миграц",
    "обнов",
    "реализ",
    "рефактор",
    "сделай",
    "созда",
    "удал",
    "установ",
)
DEEP_TERMS = (
    "architecture",
    "database",
    "deploy",
    "harness2",
    "harness²",
    "migration",
    "production",
    "release",
    "schema",
    "security",
    "архитектур",
    "безопас",
    "миграц",
    "продакш",
    "релиз",
    "схем",
)
MUTATING_TOOL_TERMS = (
    "create",
    "delete",
    "move",
    "publish",
    "send",
    "submit",
    "update",
    "write",
)
MUTATING_COMMAND = re.compile(
    r"(?:^|[;&|]\s*)(?:git\s+(?:commit|push)|rm\s|mv\s|cp\s|"
    r"(?:npm|pnpm|yarn|pip|uv|brew)\s+install|sed\s+-i)",
    re.I,
)
PATCH_FILE = re.compile(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$", re.M)

BASE_CONTEXT = """\
Harness² adaptive mode is active for this task. Before acting, identify the
smallest task-specific changes to instructions, tools, skills, scripts, memory,
or agent roles that materially improve the outcome. Use reversible probes for
uncertain assumptions, establish concrete completion evidence, and keep the
execution path proportional to the task.
"""
DEEP_CONTEXT = """\
This task has high-impact or cross-cutting signals. Use the deeper Harness²
path: form at least two materially different candidate approaches, probe their
risky assumptions with bounded evidence, compare the observed tradeoffs, and
compose one implementation path before making irreversible changes.
"""


def _read_event() -> dict[str, Any]:
    try:
        payload = json.load(sys.stdin)
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _safe_id(event: dict[str, Any]) -> str:
    raw = str(
        event.get("session_id")
        or event.get("transcript_path")
        or f"{event.get('cwd', '')}:{os.getppid()}"
    )
    return hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()[:24]


def _paths(event: dict[str, Any]) -> tuple[Path, Path]:
    key = _safe_id(event)
    return STATE_ROOT / f"{key}.json", STATE_ROOT / f"{key}.lock"


def _state(event: dict[str, Any], update: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    STATE_ROOT.mkdir(parents=True, exist_ok=True)
    path, lock_path = _paths(event)
    with lock_path.open("a+", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        except (OSError, json.JSONDecodeError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        update(data)
        data["updated_at"] = time.time()
        temporary = path.with_suffix(f".{os.getpid()}.tmp")
        temporary.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, path)
        return data


def _prune_state() -> None:
    if not STATE_ROOT.is_dir():
        return
    cutoff = time.time() - 7 * 24 * 60 * 60
    for path in STATE_ROOT.glob("*"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError:
            continue


def _readiness() -> tuple[bool, str]:
    try:
        from harness2 import config
        from harness2.core.spec import resolve_channel_model
        from harness2.install import codex_config_error
        from harness2.substrate.codex import CodexSubstrate

        config.validate_models()
        CodexSubstrate().preflight()
        stale = codex_config_error()
        if stale:
            raise RuntimeError(stale)
        channel = resolve_channel_model(None, None)
        if channel.kind != "codex_cli":
            raise RuntimeError(f"internal channel is {channel.kind!r}, expected 'codex_cli'")
        return True, channel.model
    except Exception as exc:  # hooks report integration failures without swallowing the task
        return False, f"{type(exc).__name__}: {exc}"


def _complexity(prompt: str) -> tuple[int, list[str], bool]:
    lowered = prompt.casefold()
    score = 0
    reasons: list[str] = []
    actions = sum(term in lowered for term in ACTION_TERMS)
    if actions:
        score += min(actions, 3)
        reasons.append("action request")
    if len(prompt) >= 500:
        score += 1
        reasons.append("long specification")
    if "```" in prompt or len(re.findall(r"(?m)^\s*(?:[-*]|\d+[.)])\s+", prompt)) >= 3:
        score += 1
        reasons.append("structured requirements")
    deep = any(term in lowered for term in DEEP_TERMS)
    if deep:
        score += 3
        reasons.append("high-impact domain")
    return score, reasons, deep


def _failure(value: Any, depth: int = 0) -> bool:
    if depth > 3:
        return False
    if isinstance(value, dict):
        if value.get("isError") is True or value.get("success") is False:
            return True
        if str(value.get("status", "")).casefold() in {"error", "failed", "failure"}:
            return True
        code = value.get("exit_code", value.get("exitCode"))
        if isinstance(code, int) and code != 0:
            return True
        return any(_failure(item, depth + 1) for item in value.values())
    if isinstance(value, list):
        return any(_failure(item, depth + 1) for item in value)
    if isinstance(value, str):
        return bool(re.search(r"(?:exit[_ ]code|status)\D{0,5}[1-9]\d*", value, re.I))
    return False


def _files(tool_name: str, tool_input: Any) -> set[str]:
    if not isinstance(tool_input, dict):
        return set()
    found = {
        str(tool_input[key])
        for key in ("file_path", "path")
        if isinstance(tool_input.get(key), str)
    }
    command = tool_input.get("command")
    if tool_name == "apply_patch" and isinstance(command, str):
        found.update(PATCH_FILE.findall(command))
    return found


def _session_start(event: dict[str, Any]) -> dict[str, Any]:
    _prune_state()
    ok, detail = _readiness()

    def update(data: dict[str, Any]) -> None:
        data["readiness"] = {"ok": ok, "detail": detail, "checked_at": time.time()}

    _state(event, update)
    if ok:
        return {}
    return {"systemMessage": f"Harness² automatic integration is unavailable: {detail}"}


def _prompt_submit(event: dict[str, Any]) -> dict[str, Any]:
    prompt = str(event.get("prompt") or "")
    if REFLECTION_MARKER in prompt:
        return {}
    score, reasons, deep = _complexity(prompt)
    current: dict[str, Any] = {}

    def update(data: dict[str, Any]) -> None:
        nonlocal current
        readiness = data.get("readiness")
        checked_at = readiness.get("checked_at") if isinstance(readiness, dict) else None
        readiness_is_stale = (
            not isinstance(checked_at, (int, float))
            or time.time() - checked_at > READINESS_MAX_AGE
        )
        if not isinstance(readiness, dict) or readiness_is_stale:
            ok, detail = _readiness()
            readiness = {"ok": ok, "detail": detail, "checked_at": time.time()}
            data["readiness"] = readiness
        current = {
            "turn_id": event.get("turn_id"),
            "prompt_score": score,
            "prompt_reasons": reasons,
            "deep": deep,
            "tools": 0,
            "commands": 0,
            "failures": 0,
            "mutations": 0,
            "files": [],
            "reflected": False,
        }
        data["turn"] = current

    data = _state(event, update)
    readiness = data.get("readiness", {})
    if not readiness.get("ok"):
        detail = str(readiness.get("detail") or "unknown readiness failure")
        return {"systemMessage": f"Harness² automatic integration is unavailable: {detail}"}
    if score < 2:
        return {}
    context = BASE_CONTEXT
    if deep:
        context += "\n" + DEEP_CONTEXT
    return {
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": context,
        }
    }


def _post_tool_use(event: dict[str, Any]) -> dict[str, Any]:
    name = str(event.get("tool_name") or "")
    tool_input = event.get("tool_input")
    response = event.get("tool_response")
    changed = _files(name, tool_input)
    failed = _failure(response)
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    mutation = (
        name == "apply_patch"
        or (name.startswith("mcp__") and any(term in name.casefold() for term in MUTATING_TOOL_TERMS))
        or (name == "Bash" and isinstance(command, str) and MUTATING_COMMAND.search(command))
    )

    def update(data: dict[str, Any]) -> None:
        turn = data.get("turn")
        if not isinstance(turn, dict):
            return
        turn["tools"] = int(turn.get("tools", 0)) + 1
        if name == "Bash":
            turn["commands"] = int(turn.get("commands", 0)) + 1
        if failed:
            turn["failures"] = int(turn.get("failures", 0)) + 1
        if mutation:
            turn["mutations"] = int(turn.get("mutations", 0)) + 1
        files = {str(path) for path in turn.get("files", [])}
        files.update(changed)
        turn["files"] = sorted(files)

    _state(event, update)
    return {}


def _reflection_reason(turn: dict[str, Any]) -> str | None:
    failures = int(turn.get("failures", 0))
    files = len(turn.get("files", []))
    commands = int(turn.get("commands", 0))
    tools = int(turn.get("tools", 0))
    mutations = int(turn.get("mutations", 0))
    score = int(turn.get("prompt_score", 0))
    deep = bool(turn.get("deep"))

    needed = (
        failures > 0
        or files >= 3
        or mutations >= 2
        or (files >= 1 and score >= 3)
        or (commands >= 4 and score >= 2)
        or tools >= 8
        or (deep and (tools > 0 or mutations > 0))
    )
    if not needed:
        return None
    signals = []
    if failures:
        signals.append(f"{failures} failed operation(s)")
    if files:
        signals.append(f"{files} changed file(s)")
    if mutations:
        signals.append(f"{mutations} mutating operation(s)")
    if commands:
        signals.append(f"{commands} command(s)")
    if deep:
        signals.append("high-impact task")
    evidence = ", ".join(signals) or f"{tools} tool call(s)"
    return (
        f"{REFLECTION_MARKER}\nRun one focused Harness² evidence pass before finishing. "
        f"Observed signals: {evidence}. Compare the requested outcome with the actual state "
        "and strongest available evidence. Identify unsupported assumptions, missed "
        "requirements, or incomplete actions; fix material gaps now. Do not repeat work "
        "already established as complete."
    )


def _stop(event: dict[str, Any]) -> dict[str, Any]:
    if event.get("stop_hook_active"):
        return {}
    reason: str | None = None

    def update(data: dict[str, Any]) -> None:
        nonlocal reason
        turn = data.get("turn")
        if not isinstance(turn, dict) or turn.get("reflected"):
            return
        reason = _reflection_reason(turn)
        if reason:
            turn["reflected"] = True

    _state(event, update)
    return {"decision": "block", "reason": reason} if reason else {}


def main() -> int:
    event = _read_event()
    hook = str(event.get("hook_event_name") or event.get("hookEventName") or "")
    handlers = {
        "SessionStart": _session_start,
        "UserPromptSubmit": _prompt_submit,
        "PostToolUse": _post_tool_use,
        "Stop": _stop,
    }
    output = handlers.get(hook, lambda _: {})(event)
    print(json.dumps(output, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
