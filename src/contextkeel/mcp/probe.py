"""Start an MCP server command and complete an ``initialize`` handshake.

``doctor`` uses this to prove that the server written into the editor configs
actually answers, rather than trusting that a config file exists.
"""

from __future__ import annotations

import contextlib
import json
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path

HANDSHAKE_TIMEOUT = 30.0

INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "contextkeel-doctor", "version": "1"},
    },
}


@dataclass(frozen=True)
class HandshakeResult:
    ok: bool
    detail: str


def handshake(
    command: list[str], *, cwd: Path | None = None, timeout: float = HANDSHAKE_TIMEOUT
) -> HandshakeResult:
    try:
        proc = subprocess.Popen(  # noqa: S603 - argument list, never shell
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(cwd) if cwd else None,
        )
    except OSError as exc:
        return HandshakeResult(False, f"could not start {command[0]}: {exc}")

    reply: list[dict] = []
    answered = threading.Event()

    def _read() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            with contextlib.suppress(json.JSONDecodeError):
                message = json.loads(line)
                if isinstance(message, dict) and message.get("id") == 1:
                    reply.append(message)
                    break
        answered.set()

    reader = threading.Thread(target=_read, daemon=True)
    reader.start()
    try:
        assert proc.stdin is not None
        proc.stdin.write(json.dumps(INITIALIZE) + "\n")
        proc.stdin.flush()
    except OSError:
        pass  # the process already exited; its stderr says why
    answered.wait(timeout)

    with contextlib.suppress(OSError, ValueError):
        proc.stdin.close()  # type: ignore[union-attr]
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
    stderr = proc.stderr.read() if proc.stderr else ""

    if reply and "result" in reply[0]:
        info = reply[0]["result"].get("serverInfo", {})
        return HandshakeResult(
            True, f"{info.get('name', 'server')} {info.get('version', '')}".strip()
        )
    if reply:
        return HandshakeResult(False, f"initialize failed: {reply[0].get('error')}")
    reason = (stderr or "").strip().splitlines()
    why = reason[-1] if reason else f"no reply within {timeout:.0f}s"
    return HandshakeResult(False, f"exited ({proc.returncode}): {why}")


__all__ = ["HandshakeResult", "handshake"]
