"""Merging generated config into files a user, or their editor, also owns.

``.claude/settings.json``, ``.cursor/hooks.json`` and the MCP server files are
shared: this tool owns some entries, and the developer owns the rest. Editors
write to them too -- Claude Code appends to the allow-list on "always allow",
``claude mcp add`` adds servers. So ownership is per entry, not per file:

* hooks this tool writes are tagged ``_owner: contextkeel``;
* in ``permissions``, the entries this tool generates;
* in ``mcpServers``, the servers this tool generates, by name.

Rendering replaces exactly those and keeps everything else, which is why a
foreign addition is never treated as a hand-edit of the file.
"""

from __future__ import annotations

import json
from typing import Any

OWNER = "contextkeel"

MCP_FILES = {".mcp.json", ".cursor/mcp.json", ".continue/mcpServers/mcp.json"}
MERGEABLE = {".claude/settings.json", ".cursor/hooks.json", *MCP_FILES}

#: Entries earlier versions generated and this one no longer does. They are
#: ours to remove; anything else in the lists belongs to someone else.
RETIRED_PERMISSIONS: dict[str, set[str]] = {
    "allow": set(),
    "deny": {
        "Read(**/.env.*)",  # also blocked .env.example
        "Read(**/secrets.json)",  # subsumed by Read(**/secrets*)
    },
}


def is_mergeable(rel: str) -> bool:
    return rel.replace("\\", "/") in MERGEABLE


def merge(rel: str, generated: str, existing: str) -> str | None:
    """Merge ``generated`` into ``existing``, preserving entries we do not own.

    Returns None when ``existing`` is not a JSON object: there is no safe way
    to merge into it, so the caller leaves it alone and reports it.
    """
    new = json.loads(generated)
    try:
        old = json.loads(existing)
    except json.JSONDecodeError:
        return None
    if not isinstance(old, dict):
        return None

    rel = rel.replace("\\", "/")
    if rel == ".claude/settings.json":
        merged = _merge_claude(new, old)
    elif rel in MCP_FILES:
        merged = _merge_mcp(new, old)
    else:
        merged = _merge_cursor(new, old)
    return json.dumps(merged, indent=2) + "\n"


def _merge_claude(new: dict, old: dict) -> dict:
    merged: dict[str, Any] = dict(old)
    perms_old = old.get("permissions") or {}
    perms_new = new.get("permissions", {})
    permissions = dict(perms_old)
    for key in ("allow", "deny"):
        theirs = set(perms_old.get(key) or []) - RETIRED_PERMISSIONS[key]
        permissions[key] = sorted(theirs | set(perms_new.get(key, [])))
    merged["permissions"] = permissions
    merged["hooks"] = _merge_hooks(new.get("hooks", {}), old.get("hooks") or {})
    return merged


def _merge_cursor(new: dict, old: dict) -> dict:
    merged: dict[str, Any] = dict(old)
    merged["version"] = new.get("version", old.get("version", 1))
    merged["hooks"] = _merge_hooks(new.get("hooks", {}), old.get("hooks") or {})
    return merged


def _merge_mcp(new: dict, old: dict) -> dict:
    merged: dict[str, Any] = dict(old)
    ours = new.get("mcpServers", {})
    theirs = {
        name: server
        for name, server in (old.get("mcpServers") or {}).items()
        if name not in ours
    }
    merged["mcpServers"] = {**theirs, **ours}
    return merged


def _merge_hooks(hooks_new: dict, hooks_old: dict) -> dict[str, list]:
    """Drop only the entries we previously wrote, then add ours back."""
    merged: dict[str, list] = {}
    # Sorted: set iteration order varies per process (string hash
    # randomisation), which would reorder the JSON keys and make every
    # sync report a spurious config change.
    for event in sorted(set(hooks_old) | set(hooks_new)):
        kept = [entry for entry in hooks_old.get(event, []) if not _owned(entry)]
        merged[event] = kept + hooks_new.get(event, [])
    return merged


def _owned(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    if entry.get("_owner") == OWNER:
        return True
    inner = entry.get("hooks")
    if isinstance(inner, list):
        return any(isinstance(h, dict) and h.get("_owner") == OWNER for h in inner)
    command = entry.get("command", "")
    return isinstance(command, str) and command.startswith(("ckeel ", "contextkeel "))


__all__ = ["MERGEABLE", "OWNER", "RETIRED_PERMISSIONS", "is_mergeable", "merge"]
