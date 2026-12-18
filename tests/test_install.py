"""Installer and self-update resolve the pinned GitHub source.

Both are driven for real with a stub ``uv`` on PATH that records its
arguments, so the test sees exactly what would have been installed.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

from contextkeel.__about__ import __version__

REPO = Path(__file__).resolve().parent.parent
PINNED = (
    "https://github.com/yasirnabil534/contextkeel/archive/refs/tags/"
    f"v{__version__}.tar.gz"
)

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell stubs")


def _stub_uv(bin_dir: Path, record: Path) -> None:
    """Record every call; `tool install` drops a working `ckeel` shim."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    uv = bin_dir / "uv"
    uv.write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$*" >> "{record}"\n'
        'if [ "$1 $2" = "tool install" ]; then\n'
        '  mkdir -p "$HOME/.local/bin"\n'
        '  printf "#!/bin/sh\\nexit 0\\n" > "$HOME/.local/bin/ckeel"\n'
        '  chmod +x "$HOME/.local/bin/ckeel"\n'
        "fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    uv.chmod(0o755)


def _run_installer(tmp_path: Path, **env: str) -> list[str]:
    home = tmp_path / "home"
    home.mkdir()
    stubs = tmp_path / "stubs"
    record = tmp_path / "uv-calls.txt"
    _stub_uv(stubs, record)
    result = subprocess.run(
        ["/bin/sh", str(REPO / "bootstrap" / "install.sh")],
        env={"HOME": str(home), "PATH": f"{stubs}:/usr/bin:/bin", **env},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return record.read_text(encoding="utf-8").splitlines()


@posix_only
def test_installer_installs_the_pinned_release_tag(tmp_path: Path):
    calls = _run_installer(tmp_path)
    installs = [c for c in calls if c.startswith("tool install")]
    assert installs, calls
    assert all(c.split()[-1] == PINNED for c in installs), installs


@posix_only
def test_installer_never_asks_pypi_for_the_package(tmp_path: Path):
    """The PyPI name is unclaimed: resolving it would install a stranger's code."""
    calls = _run_installer(tmp_path)
    assert not any(c.split()[-1] == "contextkeel" for c in calls), calls


@posix_only
def test_installer_honours_an_explicit_ref(tmp_path: Path):
    calls = _run_installer(tmp_path, CONTEXTKEEL_REF="git+https://example.test/x")
    installs = [c for c in calls if c.startswith("tool install")]
    assert installs and installs[0].split()[-1] == "git+https://example.test/x"


@pytest.mark.parametrize("script", ["install.sh", "install.ps1"])
def test_installers_pin_the_current_version(script: str):
    """Bumping the version without the installers would pin the old release."""
    text = (REPO / "bootstrap" / script).read_text(encoding="utf-8")
    pins = set(re.findall(r"\bv\d+\.\d+\.\d+\b", text))
    assert pins == {f"v{__version__}"}, pins
    assert "refs/tags/" in text
    assert "refs/heads/" not in text


def test_project_urls_point_at_the_real_repository():
    text = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    urls = re.findall(r"https://github\.com/[\w.-]+/[\w.-]+", text)
    assert urls and all(
        u.startswith("https://github.com/yasirnabil534/contextkeel") for u in urls
    ), urls
