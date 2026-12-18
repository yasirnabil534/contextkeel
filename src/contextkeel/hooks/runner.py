"""The ``ckeel _hook <name>`` entry point.

This runs on every file edit in every agent session, so its failure modes
matter far more than its features. The governing rule:

    **It always exits 0 and always writes valid JSON to stdout.**

A hook that breaks a developer's edit loop is a catastrophic failure of the
product promise. A hook that silently does nothing is a missed optimisation.
Those are not close, so every exception is caught, logged to file, and
swallowed.

Nothing slow runs here. Index refreshes are handed to a detached background
worker (see :mod:`contextkeel.hooks.syncjob`), which is debounced and locked
per repository, so the hook returns at once and a build is never cut off
mid-write.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from pathlib import Path

log = logging.getLogger("contextkeel")

_ENVELOPE = "{}"


def _file_path_from(payload: dict) -> Path | None:
    """Tolerate both payload shapes.

    Claude Code nests tool arguments under ``tool_input``; Cursor passes them
    flat. Support both rather than assuming one.
    """
    nested = payload.get("tool_input") or {}
    candidates = [
        payload.get("file_path"),
        payload.get("filePath"),
        payload.get("path"),
        nested.get("file_path"),
        nested.get("path"),
        (payload.get("file") or {}).get("path")
        if isinstance(payload.get("file"), dict)
        else None,
    ]
    for candidate in candidates:
        if candidate:
            return Path(str(candidate))
    return None


def _project_root(payload: dict) -> Path:
    """The session's repository, not wherever the edited file happens to be.

    Claude Code sends ``cwd``; Cursor sends ``workspace_roots``. Hooks run
    with the project as their working directory either way.
    """
    from contextkeel import paths

    roots = payload.get("workspace_roots") or []
    start = payload.get("cwd") or (roots[0] if roots else None)
    return paths.find_repo_root(Path(str(start)) if start else None)


_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


def tidy_text(text: str) -> str:
    """Trim trailing whitespace and collapse blank runs, outside code fences.

    Fenced code is copied verbatim, and a trailing two-space hard line break
    is kept, because both are meaningful markdown rather than noise.
    """
    out: list[str] = []
    fence = ""
    blank_run = 0
    for line in text.split("\n"):
        if fence:
            out.append(line)
            if line.strip().startswith(fence) and set(line.strip()) == {fence[0]}:
                fence = ""
            continue
        opening = _FENCE.match(line)
        if opening:
            fence = opening.group(1)
            out.append(line.rstrip())
            blank_run = 0
            continue
        stripped = line.rstrip()
        if not stripped:
            blank_run += 1
            if blank_run > 1:
                continue
            out.append("")
            continue
        blank_run = 0
        hard_break = line[len(stripped) :].startswith("  ")
        out.append(stripped + ("  " if hard_break else ""))
    return "\n".join(out).rstrip("\n") + "\n"


def tidy_markdown(payload: dict) -> None:
    """Normalise a note in this repository's vault that was just written."""
    from contextkeel.config import load as load_config

    path = _file_path_from(payload)
    if path is None or path.suffix.lower() != ".md" or not path.is_file():
        return
    root = _project_root(payload)
    vault = (root / load_config(root).context.vault).resolve()
    if not path.resolve().is_relative_to(vault):
        return
    original = path.read_text(encoding="utf-8", errors="replace")
    tidied = tidy_text(original)
    if tidied != original:
        path.write_text(tidied, encoding="utf-8")


def sync_index(payload: dict, *, force: bool = False) -> None:
    """Hand the refresh to a background worker; never build in the hook."""
    from contextkeel.hooks import syncjob

    outcome = syncjob.request(_project_root(payload), force=force)
    log.debug("sync hook: %s", outcome)


HANDLERS = {
    "tidy": tidy_markdown,
    "sync": sync_index,
    "sync-on-stop": lambda payload: sync_index(payload, force=True),
}


def _read_stdin() -> dict:
    try:
        if sys.stdin is None or sys.stdin.closed:
            return {}
        raw = sys.stdin.read()
        return json.loads(raw) if raw.strip() else {}
    except Exception:  # noqa: BLE001 - a malformed payload is not our problem
        return {}


def run(name: str) -> int:
    """Execute a hook. Returns 0 unconditionally."""
    try:
        payload = _read_stdin()
        handler = HANDLERS.get(name)
        if handler is None:
            log.debug("unknown hook %r", name)
        else:
            handler(payload)
    except BaseException as exc:  # noqa: BLE001 - nothing may escape
        log.warning("hook %s failed: %s", name, exc, exc_info=exc)

    # stdout carries the protocol envelope and nothing else.
    sys.stdout.write(_ENVELOPE)
    sys.stdout.flush()
    return 0


__all__ = ["HANDLERS", "run", "tidy_text"]
