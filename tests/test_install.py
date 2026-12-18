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


# -- self-update ----------------------------------------------------------


def _tarball(tag: str) -> str:
    return (
        f"https://github.com/yasirnabil534/contextkeel/archive/refs/tags/{tag}.tar.gz"
    )


@posix_only
def test_upgrade_reinstalls_from_the_latest_release_tag(tmp_path: Path, monkeypatch):
    from contextkeel.bootstrap import selfupdate

    record = tmp_path / "uv-calls.txt"
    _stub_uv(tmp_path / "stubs", record)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", f"{tmp_path / 'stubs'}:/usr/bin:/bin")
    monkeypatch.delenv("CONTEXTKEEL_REF", raising=False)
    monkeypatch.setattr(selfupdate, "_fetch_json", lambda url: [{"name": "v9.9.9"}])

    result = selfupdate.upgrade()

    assert result.ok, result.detail
    calls = record.read_text(encoding="utf-8").splitlines()
    assert [c for c in calls if c.startswith("tool install")], calls
    assert all(c.split()[-1] == _tarball("v9.9.9") for c in calls), calls
    assert not any("upgrade" in c for c in calls), calls


@posix_only
def test_upgrade_honours_an_explicit_ref(tmp_path: Path, monkeypatch):
    from contextkeel.bootstrap import selfupdate

    record = tmp_path / "uv-calls.txt"
    _stub_uv(tmp_path / "stubs", record)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", f"{tmp_path / 'stubs'}:/usr/bin:/bin")
    monkeypatch.setenv("CONTEXTKEEL_REF", "/some/checkout")

    assert selfupdate.upgrade().ok
    calls = record.read_text(encoding="utf-8").splitlines()
    assert calls and calls[0].split()[-1] == "/some/checkout"


def test_upgrade_fails_clearly_when_no_release_can_be_found(monkeypatch):
    from contextkeel.bootstrap import selfupdate

    monkeypatch.delenv("CONTEXTKEEL_REF", raising=False)

    def offline(url):
        raise OSError("offline")

    monkeypatch.setattr(selfupdate, "_fetch_json", offline)
    result = selfupdate.upgrade()
    assert not result.ok
    assert "CONTEXTKEEL_REF" in result.detail


def test_update_check_asks_github_not_pypi(tmp_path: Path, monkeypatch):
    from contextkeel.bootstrap import selfupdate

    asked: list[str] = []

    def fetch(url):
        asked.append(url)
        return [{"name": "v0.0.1"}, {"name": "v99.0.0"}, {"name": "nightly"}]

    monkeypatch.setattr(selfupdate, "_fetch_json", fetch)
    assert selfupdate.check_for_update(tmp_path / "cache.json") == "99.0.0"
    assert asked and all("api.github.com" in u for u in asked)


# -- the auto-installed indexer --------------------------------------------


@posix_only
def test_indexer_auto_install_is_pinned_and_includes_sql(tmp_path: Path, monkeypatch):
    from contextkeel.graph.graphify_backend import GraphifyBackend

    record = tmp_path / "uv-calls.txt"
    _stub_uv(tmp_path / "stubs", record)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", f"{tmp_path / 'stubs'}:/usr/bin:/bin")

    GraphifyBackend(allow_install=True).is_available()

    installs = [
        c
        for c in record.read_text(encoding="utf-8").splitlines()
        if c.startswith("tool install")
    ]
    assert len(installs) == 1, installs
    requirement = installs[0].split()[-1]
    assert requirement.startswith("graphifyy[sql]"), requirement
    assert ">=" in requirement and ",<" in requirement, requirement
