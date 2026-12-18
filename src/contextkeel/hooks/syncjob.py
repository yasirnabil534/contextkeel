"""Out-of-process index refresh, one at a time per repository.

A hook must return in milliseconds, but an index build can take minutes. So
the hook only *requests* a refresh: it spawns a detached ``ckeel _sync-worker``
and exits. The worker owns the build start to finish and is never killed
mid-write by the hook's own deadline.

Coordination is three files in the workspace:

* ``sync.lock`` -- held by whichever process is writing the index and state.
  Created exclusively, so two workers cannot both hold it.
* ``sync.dirty`` -- set by any request that arrives while the lock is held.
  The worker re-runs once more when it finds it, so edits made during a build
  are not lost.
* ``sync.requested`` -- touched when a worker is spawned. Its age is the
  debounce: a burst of edits spawns one worker, not twenty.
"""

from __future__ import annotations

import contextlib
import logging
import os
import sys
import time
from collections.abc import Callable, Iterator
from enum import StrEnum
from pathlib import Path

from contextkeel import paths
from contextkeel import platform as ckplat
from contextkeel.graph.graphify_backend import BUILD_TIMEOUT

log = logging.getLogger("contextkeel")

DEBOUNCE_SECONDS = 45.0
#: A lock older than this belongs to a worker that died without releasing it.
#: Generous: one run is at most two indexer calls of BUILD_TIMEOUT each.
STALE_LOCK_SECONDS = 2 * BUILD_TIMEOUT + 300
#: Upper bound on re-runs, so a constant stream of edits cannot pin a worker.
MAX_PASSES = 3


class Outcome(StrEnum):
    SPAWNED = "spawned"
    QUEUED = "queued"  # a worker is running; it will re-run for this request
    DEBOUNCED = "debounced"
    SKIPPED = "skipped"  # not an initialised workspace


def _lock(layout: paths.Layout) -> Path:
    return layout.workspace / "sync.lock"


def _dirty(layout: paths.Layout) -> Path:
    return layout.workspace / "sync.dirty"


def _stamp(layout: paths.Layout) -> Path:
    return layout.workspace / "sync.requested"


def _age(path: Path) -> float:
    try:
        return time.time() - path.stat().st_mtime
    except OSError:
        return float("inf")


def is_locked(layout: paths.Layout) -> bool:
    return _age(_lock(layout)) < STALE_LOCK_SECONDS


def _try_acquire(layout: paths.Layout) -> bool:
    lock = _lock(layout)
    if lock.exists() and not is_locked(layout):
        log.warning("removing stale sync lock (%.0fs old)", _age(lock))
        with contextlib.suppress(OSError):
            lock.unlink()
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(str(os.getpid()))
    return True


@contextlib.contextmanager
def held(layout: paths.Layout, *, wait: float = 0.0) -> Iterator[bool]:
    """Hold the repository's sync lock. Yields whether it was acquired."""
    layout.workspace.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + wait
    acquired = _try_acquire(layout)
    while not acquired and time.monotonic() < deadline:
        time.sleep(0.25)
        acquired = _try_acquire(layout)
    try:
        yield acquired
    finally:
        if acquired:
            with contextlib.suppress(OSError):
                _lock(layout).unlink()


def mark_dirty(layout: paths.Layout) -> None:
    _dirty(layout).touch()


def request(root: Path, *, force: bool = False) -> Outcome:
    """Ask for a refresh. Cheap and non-blocking: safe to call from a hook."""
    layout = paths.Layout(root=root)
    if not layout.workspace.is_dir():
        return Outcome.SKIPPED
    if is_locked(layout):
        mark_dirty(layout)
        return Outcome.QUEUED
    if not force and _age(_stamp(layout)) < DEBOUNCE_SECONDS:
        return Outcome.DEBOUNCED
    _stamp(layout).touch()
    ckplat.spawn_detached(worker_command(root), cwd=root)
    return Outcome.SPAWNED


def worker_command(root: Path) -> list[str]:
    """The same interpreter and package as the hook, never whatever is on PATH."""
    return [
        sys.executable,
        "-m",
        "contextkeel.cli.main",
        "--quiet",
        "--root",
        str(root),
        "_sync-worker",
    ]


def run_worker(root: Path, refresh: Callable[[Path], None] | None = None) -> int:
    """Refresh under the lock, re-running while requests arrived meanwhile."""
    refresh = refresh or refresh_index
    layout = paths.Layout(root=root)
    with held(layout) as acquired:
        if not acquired:
            mark_dirty(layout)
            return 0
        for _ in range(MAX_PASSES):
            with contextlib.suppress(OSError):
                _dirty(layout).unlink()
            refresh(root)
            if not _dirty(layout).exists():
                break
    return 0


def refresh_index(root: Path) -> None:
    """Incrementally update the index and record the outcome in state."""
    from contextkeel import state as state_mod
    from contextkeel.config import load as load_config
    from contextkeel.config import resolve
    from contextkeel.graph import registry, report

    layout = paths.Layout(root=root)
    layout.ensure()
    current = state_mod.load(layout.state_file)
    cfg = resolve(load_config(root), root)
    selection = registry.select(
        current,
        pinned=cfg.context.backend,
        allow_install=False,
        use_claude_cli=cfg.context.use_claude_cli,
        index_docs_with_llm=cfg.context.index_docs_with_llm,
    )
    result = registry.build_index(selection, root, incremental=True)
    report.write(result, layout.index)
    registry.remember(current, selection)
    current.touch_sync()
    state_mod.save(current, layout.state_file)


__all__ = [
    "DEBOUNCE_SECONDS",
    "MAX_PASSES",
    "Outcome",
    "held",
    "is_locked",
    "mark_dirty",
    "refresh_index",
    "request",
    "run_worker",
    "worker_command",
]
