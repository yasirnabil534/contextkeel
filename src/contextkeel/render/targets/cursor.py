"""Cursor target.

Cursor auto-applies ``.cursor/rules/*.mdc`` by file glob, so the language
idioms render as real rule files here. The frontmatter dialect differs from
Continue's (unquoted globs, ``alwaysApply``), which is exactly the kind of
per-tool shaping that belongs in a target and nowhere else.
"""

from __future__ import annotations

import json
from pathlib import Path

from contextkeel.hooks.payloads import SHELL_MATCHER
from contextkeel.render import mcp as mcp_render
from contextkeel.render.model import CAPABILITIES, ContentBundle, HookDef

CAPS = CAPABILITIES["cursor"]


def render(
    *,
    bundle: ContentBundle,
    root: Path,
    vault_dir: Path,
    hooks: list[HookDef],
    allowed_commands: list[str],
) -> dict[str, str]:
    files: dict[str, str] = {}

    for rule in bundle.rules:
        front = [f"description: {rule.description}"]
        if rule.globs:
            front.append(f"globs: {rule.globs}")
        front.append(f"alwaysApply: {str(rule.always_apply).lower()}")
        files[f".cursor/rules/{rule.name}.mdc"] = (
            "---\n" + "\n".join(front) + "\n---\n\n" + rule.body
        )

    for skill in bundle.skills:
        front = [f"name: {skill.name}", f"description: {skill.description}"]
        if CAPS.per_skill_invocation_flag and not skill.model_invocable:
            front.append("disable-model-invocation: true")
        files[f".cursor/skills/{skill.name}/SKILL.md"] = (
            "---\n" + "\n".join(front) + "\n---\n\n" + skill.body
        )
        for extra_name, extra_body in skill.extras.items():
            files[f".cursor/skills/{skill.name}/{extra_name}"] = extra_body

    for command in bundle.commands:
        files[f".cursor/commands/{command.name}.md"] = (
            f"# {command.description or command.name}\n\n{command.body}"
        )

    if CAPS.supports_hooks:
        grouped: dict[str, list[dict]] = {}
        for hook in hooks:
            event = _cursor_event(hook)
            if event:
                grouped.setdefault(event, []).append(
                    {"command": " ".join(hook.command), "_owner": hook.owner}
                )
        files[".cursor/hooks.json"] = (
            json.dumps({"version": 1, "hooks": grouped}, indent=2) + "\n"
        )

    files[".cursor/mcp.json"] = (
        json.dumps(mcp_render.build(root, vault_dir), indent=2) + "\n"
    )
    return files


def _cursor_event(hook: HookDef) -> str | None:
    """Map a canonical hook onto Cursor's event names."""
    if hook.event == "Stop":
        return "stop"
    if hook.event == "PostToolUse":
        return (
            "afterShellExecution" if hook.matcher == SHELL_MATCHER else "afterFileEdit"
        )
    return None


__all__ = ["CAPS", "render"]
