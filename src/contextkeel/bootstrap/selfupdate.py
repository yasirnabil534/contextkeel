"""Self-upgrade and state migration."""

from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

from contextkeel import platform as ckplat
from contextkeel.__about__ import __version__
from contextkeel.state import SCHEMA_VERSION, State

log = logging.getLogger("contextkeel")

CHECK_INTERVAL_SECONDS = 24 * 60 * 60

#: The only install source. Never the bare package name: it is unclaimed on
#: PyPI, so resolving it there would install whoever registers it.
REPOSITORY = "yasirnabil534/contextkeel"
TAGS_URL = f"https://api.github.com/repos/{REPOSITORY}/tags?per_page=100"
PYTHON_MIN = "3.11"
_RELEASE_TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")


def tarball_for(tag: str) -> str:
    return f"https://github.com/{REPOSITORY}/archive/refs/tags/{tag}.tar.gz"


def _fetch_json(url: str) -> object:
    import urllib.request

    request = urllib.request.Request(  # noqa: S310 - fixed https URL
        url, headers={"Accept": "application/vnd.github+json"}
    )
    with urllib.request.urlopen(request, timeout=5) as response:  # noqa: S310
        return json.load(response)


def latest_tag() -> str:
    """The highest ``vX.Y.Z`` tag on GitHub. Raises ``OSError`` when unreachable."""
    try:
        tags = _fetch_json(TAGS_URL)
    except ValueError as exc:
        raise OSError(f"unreadable reply from {TAGS_URL}") from exc
    versions = []
    for item in tags if isinstance(tags, list) else []:
        name = item.get("name", "") if isinstance(item, dict) else ""
        match = _RELEASE_TAG.match(name)
        if match:
            versions.append((tuple(int(g) for g in match.groups()), name))
    if not versions:
        raise OSError(f"no release tags at {TAGS_URL}")
    return max(versions)[1]


@dataclass(frozen=True)
class UpgradeResult:
    ok: bool
    detail: str
    from_version: str = ""
    to_version: str = ""


def upgrade(*, dry_run: bool = False) -> UpgradeResult:
    """Reinstall the tool from the latest release tag's GitHub tarball.

    ``CONTEXTKEEL_REF`` overrides the source, as it does for the installers.
    Callers are expected to re-render the agent configs afterwards, so an
    upgraded package refreshes the files it previously generated.
    """
    uv = ckplat.which("uv")
    if not uv:
        return UpgradeResult(False, "uv is not available; re-run the installer")

    source = os.environ.get("CONTEXTKEEL_REF", "").strip()
    to_version = ""
    if not source:
        try:
            tag = latest_tag()
        except OSError as exc:
            return UpgradeResult(
                False,
                f"could not find the latest release ({exc}); "
                "set CONTEXTKEEL_REF to install a specific source",
                from_version=__version__,
            )
        source, to_version = tarball_for(tag), tag.removeprefix("v")

    if dry_run:
        return UpgradeResult(
            True,
            f"would install {source} (currently {__version__})",
            from_version=__version__,
            to_version=to_version,
        )

    cmd = [str(uv), "tool", "install", "--force", "--python", PYTHON_MIN, source]
    result = ckplat.run(cmd, timeout=600)
    if not result.ok:
        return UpgradeResult(False, result.output[:400], from_version=__version__)
    return UpgradeResult(
        True,
        result.output.strip() or f"installed {source}",
        from_version=__version__,
        to_version=to_version,
    )


# --------------------------------------------------------------------------
# State migration
# --------------------------------------------------------------------------

#: schema_version -> function upgrading a raw dict to the next version.
_MIGRATIONS: dict[int, callable] = {}


def register_migration(from_version: int):
    def decorator(fn):
        _MIGRATIONS[from_version] = fn
        return fn

    return decorator


def migrate_state(state: State, state_path: Path) -> State:
    """Step a state file forward to the current schema. Never destructive."""
    if state.schema_version >= SCHEMA_VERSION:
        return state

    if state_path.is_file():
        backup = state_path.with_suffix(f".json.v{state.schema_version}.bak")
        try:
            backup.write_text(state_path.read_text(encoding="utf-8"), encoding="utf-8")
        except OSError:
            log.warning("could not back up state before migration")

    from dataclasses import asdict

    raw = asdict(state)
    version = state.schema_version
    while version < SCHEMA_VERSION:
        migration = _MIGRATIONS.get(version)
        if migration is None:
            break
        raw = migration(raw)
        version += 1
        raw["schema_version"] = version

    known = set(State().__dataclass_fields__)
    return State(**{k: v for k, v in raw.items() if k in known})


# --------------------------------------------------------------------------
# Update check — best effort, cached, never blocks a command
# --------------------------------------------------------------------------


def check_for_update(cache_file: Path) -> str | None:
    """Return a newer version string, or None. Silent on any failure."""
    try:
        if cache_file.is_file():
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if time.time() - cached.get("checked_at", 0) < CHECK_INTERVAL_SECONDS:
                latest = cached.get("latest")
                return latest if latest and latest != __version__ else None
    except Exception:  # noqa: BLE001 - a cache read must never break a command
        pass

    try:
        latest = latest_tag().removeprefix("v")
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(
            json.dumps({"checked_at": time.time(), "latest": latest}), encoding="utf-8"
        )
        return latest if latest != __version__ else None
    except Exception:  # noqa: BLE001 - offline is normal, not an error
        return None


__all__ = [
    "REPOSITORY",
    "UpgradeResult",
    "latest_tag",
    "tarball_for",
    "check_for_update",
    "migrate_state",
    "register_migration",
    "upgrade",
]
