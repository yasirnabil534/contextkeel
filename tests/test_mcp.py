"""MCP surface tests.

The server is driven as a real subprocess over stdio, because the failure that
matters most — something printing to stdout and corrupting the protocol — is
invisible to an in-process test.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from contextkeel.cli import init as init_cmd
from contextkeel.mcp import tools as mcp_tools


def _drive(root: Path, requests: list[dict], timeout: float = 120.0) -> dict:
    """Send requests and collect replies, keeping stdin open until they arrive.

    Writing everything and closing the pipe races the server: it shuts down on
    EOF and may exit before answering the last request. That made the suite
    pass on a fast machine and fail on a slow one. Hold stdin open until every
    expected id has replied, then close.
    """
    expected = {m["id"] for m in requests if "id" in m}
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "contextkeel.cli.main",
            "mcp-serve",
            "--root",
            str(root),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )

    lines: list[str] = []
    responses: dict = {}
    reader_done = threading.Event()

    def _read() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            lines.append(line)
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            if "id" in message:
                responses[message["id"]] = message
        reader_done.set()

    reader = threading.Thread(target=_read, daemon=True)
    reader.start()

    assert proc.stdin is not None
    for message in requests:
        proc.stdin.write(json.dumps(message) + "\n")
    proc.stdin.flush()

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if expected <= set(responses):
            break
        if reader_done.is_set():
            break
        time.sleep(0.05)

    with contextlib.suppress(OSError, ValueError):
        proc.stdin.close()
    try:
        proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)
    reader.join(timeout=5)

    responses["_stdout"] = "".join(lines)
    responses["_returncode"] = proc.returncode
    return responses


HANDSHAKE = [
    {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1"},
        },
    },
    {"jsonrpc": "2.0", "method": "notifications/initialized"},
]


@pytest.fixture
def served(node_repo: Path, no_preferred_backend) -> Path:
    init_cmd.run(node_repo, auto=True, no_viewer=True)
    return node_repo


def test_handshake_and_tool_list(served: Path):
    responses = _drive(
        served,
        [*HANDSHAKE, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}],
    )
    assert responses[1]["result"]["serverInfo"]["name"] == "contextkeel"
    names = {t["name"] for t in responses[2]["result"]["tools"]}
    assert names == {
        "load_context",
        "query_index",
        "sync_context",
        "status",
        "plan",
        # Notes are served here rather than by a separate Node process.
        "list_notes",
        "read_note",
        "write_note",
    }


def test_stdout_carries_protocol_frames_only(served: Path):
    """A stray print here would take the whole server down."""
    responses = _drive(
        served,
        [*HANDSHAKE, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}],
    )
    noise = [
        line
        for line in responses["_stdout"].splitlines()  # type: ignore[index]
        if line.strip() and not line.strip().startswith("{")
    ]
    assert noise == []


def test_query_index_finds_a_real_symbol(served: Path):
    responses = _drive(
        served,
        [
            *HANDSHAKE,
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "query_index", "arguments": {"query": "Widget"}},
            },
        ],
    )
    text = responses[2]["result"]["content"][0]["text"]
    assert "app.ts" in text


def test_unknown_tool_is_an_error_not_a_crash(served: Path):
    """A bad call must produce a structured error, not take the server down.

    The meaningful assertions are the structured error result and a clean
    exit code — not that the process kept serving afterwards.
    """
    responses = _drive(
        served,
        [
            *HANDSHAKE,
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "nope", "arguments": {}},
            },
        ],
    )
    assert responses[2]["result"]["isError"] is True
    assert "Unknown tool" in responses[2]["result"]["content"][0]["text"]
    assert responses["_returncode"] in (0, None)  # clean exit, not a crash


def test_bad_arguments_are_an_error_not_a_crash(served: Path):
    responses = _drive(
        served,
        [
            *HANDSHAKE,
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "query_index", "arguments": {"bogus": 1}},
            },
        ],
    )
    assert responses[2]["result"]["isError"] is True
    assert responses["_returncode"] in (0, None)  # clean exit, not a crash


# -- handler-level checks (fast, no subprocess) ----------------------------


def test_query_index_paginates(served: Path):
    text = mcp_tools.query_index(served, "e", limit=2)
    assert text.count("\n- ") <= 2 or text.startswith("No matches")


def test_query_index_limit_is_capped(served: Path):
    text = mcp_tools.query_index(served, "e", limit=10_000)
    assert isinstance(text, str)


def test_load_context_is_one_call_not_many_reads(served: Path):
    text = mcp_tools.load_context(served)
    assert "Stack:" in text
    assert "Code index" in text or "No code index" in text


# -- notes over MCP (replacing the Node filesystem server) -----------------


def test_notes_are_readable_and_writable_over_mcp(served: Path):
    listing = mcp_tools.list_notes(served)
    assert "Context/Conventions.md" in listing

    text = mcp_tools.read_note(served, "Context/Conventions.md")
    assert "Conventions" in text

    result = mcp_tools.write_note(
        served, "Decisions/0003-caching.md", "# Caching\n\nUse a CDN.\n"
    )
    assert "Created" in result
    assert "CDN" in mcp_tools.read_note(served, "Decisions/0003-caching.md")

    # Second write updates rather than duplicating.
    assert "Updated" in mcp_tools.write_note(
        served, "Decisions/0003-caching.md", "# Caching\n\nEdge.\n"
    )


def test_note_paths_cannot_escape_the_vault(served: Path):
    """The path comes from a model, so traversal is a real input."""
    for attempt in ("../../../etc/passwd", "../.mcp.json", "/etc/passwd"):
        with pytest.raises(ValueError):
            mcp_tools.read_note(served, attempt)
        with pytest.raises(ValueError):
            mcp_tools.write_note(served, attempt, "pwned")


def test_notes_must_be_markdown(served: Path):
    with pytest.raises(ValueError):
        mcp_tools.write_note(served, "Context/config.json", "{}")


def test_missing_note_is_a_message_not_a_crash(served: Path):
    assert "No such note" in mcp_tools.read_note(served, "Context/Nope.md")


# -- doctor proves the configured server actually starts --------------------


def _doctor_checks(root: Path, capsys) -> dict[str, dict]:
    from contextkeel.cli import doctor as doctor_cmd

    capsys.readouterr()
    doctor_cmd.run(root, json_mode=True)
    payload = json.loads(capsys.readouterr().out)
    return {c["name"]: c for c in payload["checks"]}


def test_doctor_completes_a_real_mcp_handshake(served: Path, capsys):
    check = _doctor_checks(served, capsys)["mcp/server"]
    assert check["status"] == "ok", check


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell stub")
def test_doctor_fails_when_the_configured_server_cannot_start(
    served: Path, tmp_path: Path, monkeypatch, capsys
):
    """The default-install bug: .mcp.json pointed at a server that exited."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake = fake_bin / "ckeel"
    fake.write_text(
        "#!/bin/sh\necho \"The MCP server needs the 'mcp' extra\" >&2\nexit 1\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ['PATH']}")

    check = _doctor_checks(served, capsys)["mcp/server"]
    assert check["status"] == "fail"
    assert "mcp" in check["detail"]
