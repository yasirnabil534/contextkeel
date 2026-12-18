"""The regression net for the failures that motivated this project.

Each test here corresponds to something that actually went wrong in the
template contextkeel replaces.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from contextkeel import console
from contextkeel.cli import init as init_cmd
from contextkeel.cli.common import open_workspace
from contextkeel.hooks.payloads import default_hooks
from contextkeel.render import engine
from contextkeel.render.model import load_content


@pytest.fixture
def initialised(node_repo: Path, no_preferred_backend) -> Path:
    init_cmd.run(node_repo, auto=True, no_viewer=True)
    return node_repo


def generated_files(root: Path) -> dict[Path, str]:
    found: dict[Path, str] = {}
    for path in root.rglob("*"):
        if not path.is_file() or ".contextkeel" in path.parts or ".git" in path.parts:
            continue
        if any(
            p in path.parts for p in (".claude", ".cursor", ".continue")
        ) or path.name in {
            "AGENTS.md",
            ".mcp.json",
        }:
            found[path] = path.read_text(encoding="utf-8", errors="replace")
    return found


# -- Invariant 1: no foreign absolute paths --------------------------------


def test_no_foreign_absolute_paths(initialised: Path):
    """The bug: three MCP files hardcoded one developer's D:\\Learnings path."""
    offenders: list[str] = []
    pattern = re.compile(r"[A-Za-z]:\\\\+[^\"\s]+|/Users/[^\"\s]+|/home/[^\"\s]+")
    # JSON escapes backslashes, so the on-disk form of a Windows path has
    # doubled separators while str(root) has single ones. Compare against both
    # or every legitimate in-repo path looks foreign.
    roots = {str(initialised), str(initialised).replace("\\", "\\\\")}
    for path, text in generated_files(initialised).items():
        for match in pattern.finditer(text):
            found = match.group(0)
            if not any(root in found or found in root for root in roots):
                offenders.append(f"{path.name}: {found}")
    assert not offenders, f"foreign absolute paths leaked: {offenders}"


def test_mcp_paths_resolve_inside_the_repo(initialised: Path):
    for rel in (".mcp.json", ".cursor/mcp.json", ".continue/mcpServers/mcp.json"):
        payload = json.loads((initialised / rel).read_text(encoding="utf-8"))
        for server in payload["mcpServers"].values():
            for arg in server["args"]:
                if arg.startswith(("/", "C:", "D:")):
                    assert str(initialised) in arg, f"{rel}: {arg} escapes the repo"


def test_all_three_mcp_files_agree(initialised: Path):
    """One function builds the dict; the three files cannot disagree."""
    payloads = [
        json.loads((initialised / rel).read_text(encoding="utf-8"))
        for rel in (".mcp.json", ".cursor/mcp.json", ".continue/mcpServers/mcp.json")
    ]
    assert payloads[0] == payloads[1] == payloads[2]


def test_relocating_the_repo_rewrites_paths(initialised: Path, tmp_path: Path):
    """Moving a repo used to leave every generated path pointing at the old one."""
    moved = tmp_path / "relocated"
    initialised.rename(moved)

    from contextkeel.cli import sync as sync_cmd

    sync_cmd.run(moved)
    payload = json.loads((moved / ".mcp.json").read_text(encoding="utf-8"))
    args = [a for s in payload["mcpServers"].values() for a in s["args"]]
    assert any(str(moved) in a for a in args)
    assert not any("initialised" in a for a in args)


# -- Invariant 2: the two registers, in both directions ---------------------


def test_default_register_hides_internal_names(initialised: Path, capsys):
    for path, text in generated_files(initialised).items():
        assert not re.search(r"graphif|obsidian", text, re.I), (
            f"{path.name} leaks a tool name"
        )

    from contextkeel.cli import doctor as doctor_cmd

    console.configure()
    doctor_cmd.run(initialised)
    out = capsys.readouterr().out
    assert not re.search(r"graphif|obsidian", out, re.I)


def test_expert_register_reveals_them(initialised: Path, capsys):
    """Hiding information from someone who asked is a bug too."""
    from contextkeel.cli import internals as internals_cmd

    console.configure(expert=True)
    internals_cmd.run(initialised)
    out = capsys.readouterr().out
    assert re.search(r"graphif", out, re.I), "expert mode must name the real backend"
    assert "obsidian" in out.lower(), "expert mode must name the notes viewer"


def test_json_output_is_always_the_expert_register(initialised: Path, capsys):
    from contextkeel.cli import status as status_cmd

    console.configure(json_mode=True)
    status_cmd.run(initialised, json_mode=True)
    payload = json.loads(capsys.readouterr().out)
    assert payload["index"]["backend"], "machine output must carry the real backend id"


def test_console_render_is_a_mapping_not_a_ban():
    console.configure()
    assert console.render("graphify") == "code index"
    console.configure(expert=True)
    assert console.render("graphify") == "graphify"


# -- Invariant 3: no unresolved template tokens in written notes ------------


def test_no_unresolved_tokens_in_notes(initialised: Path):
    """``Templates/`` legitimately keeps its tokens; nothing else may."""
    vault = initialised / "Vault"
    for path in vault.rglob("*.md"):
        if "Templates" in path.parts:
            continue
        assert "{{" not in path.read_text(encoding="utf-8"), (
            f"{path} has an unresolved token"
        )


def test_templates_keep_their_tokens(initialised: Path):
    templates = list((initialised / "Vault" / "Templates").glob("*.md"))
    assert templates
    assert all("{{" in p.read_text(encoding="utf-8") for p in templates)


# -- Invariant 4: no cross-tool references ---------------------------------


def test_continue_config_is_self_contained(initialised: Path):
    """Continue used to say "read .cursor/skills/..." and broke without it."""
    for path in (initialised / ".continue").rglob("*"):
        if path.is_file():
            text = path.read_text(encoding="utf-8", errors="replace")
            assert ".cursor/" not in text, f"{path.name} references .cursor/"
            assert ".claude/" not in text, f"{path.name} references .claude/"


# -- Invariant 5: one invocation flag, honoured everywhere ------------------


def test_model_invocable_is_consistent_across_targets(initialised: Path):
    """Cursor had 14 skills flagged and Claude 2 — for no reason."""

    def flagged(directory: Path) -> set[str]:
        return {
            skill.parent.name
            for skill in directory.glob("*/SKILL.md")
            if "disable-model-invocation" in skill.read_text(encoding="utf-8")
        }

    claude = flagged(initialised / ".claude" / "skills")
    cursor = flagged(initialised / ".cursor" / "skills")
    assert claude == cursor, f"invocation flags drifted: {claude ^ cursor}"
    assert claude == {"load-context", "update-context"}


def test_every_skill_renders_to_every_target(initialised: Path):
    bundle = load_content()
    names = {s.name for s in bundle.skills}
    for target in (".claude", ".cursor"):
        rendered = {
            p.parent.name for p in (initialised / target / "skills").glob("*/SKILL.md")
        }
        assert rendered == names


# -- Idempotency and hand-edit safety --------------------------------------


def test_second_init_changes_nothing(initialised: Path):
    workspace = open_workspace(initialised)
    known = {
        k: v
        for k, v in workspace.state.rendered_fingerprints.items()
        if not k.startswith("vault:")
    }
    report = engine.render(
        initialised,
        workspace.config,
        workspace.vault_dir,
        default_hooks(),
        known,
        check=True,
    )
    assert not report.created and not report.updated, report.summary()


def test_hand_edited_files_are_preserved_and_reported(initialised: Path):
    target = initialised / ".claude" / "CLAUDE.md"
    target.write_text(
        target.read_text(encoding="utf-8") + "\n## Mine\nkeep me\n", encoding="utf-8"
    )

    init_cmd.run(initialised, auto=True, no_viewer=True)
    assert "keep me" in target.read_text(encoding="utf-8")

    workspace = open_workspace(initialised)
    known = {
        k: v
        for k, v in workspace.state.rendered_fingerprints.items()
        if not k.startswith("vault:")
    }
    report = engine.render(
        initialised,
        workspace.config,
        workspace.vault_dir,
        default_hooks(),
        known,
        check=True,
    )
    assert ".claude/CLAUDE.md" in report.conflicts


def test_user_permissions_and_hooks_survive_a_rerender(initialised: Path):
    settings_path = initialised / ".claude" / "settings.json"
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    settings["permissions"]["allow"].append("Bash(my-own-tool:*)")
    settings.setdefault("hooks", {}).setdefault("PreToolUse", []).append(
        {"matcher": "*", "hooks": [{"type": "command", "command": "my-own-hook"}]}
    )
    settings_path.write_text(json.dumps(settings, indent=2), encoding="utf-8")

    init_cmd.run(initialised, auto=True, no_viewer=True)

    merged = json.loads(settings_path.read_text(encoding="utf-8"))
    assert "Bash(my-own-tool:*)" in merged["permissions"]["allow"]
    assert any(
        h["hooks"][0]["command"] == "my-own-hook"
        for h in merged["hooks"].get("PreToolUse", [])
    )
    assert "Bash(ckeel:*)" in merged["permissions"]["allow"]


# -- external runtimes are optional, never required ------------------------


def test_no_server_needs_node(tmp_path):
    """Every server must run on something the installer guarantees.

    The filesystem server used to be here, pointed at a folder inside the repo
    that the editor already reads natively -- duplicating existing access
    while dragging in a JavaScript runtime. Our own server covers notes now.
    """
    from contextkeel.render import mcp as mcp_render

    servers = mcp_render.servers_for(tmp_path, tmp_path / "Vault")
    commands = {s.command for s in servers}
    assert commands <= {"ckeel", "uvx"}, (
        f"a server needs an uninstalled runtime: {commands}"
    )
    assert "npx" not in commands
    assert {s.name for s in servers} == {"contextkeel", "git", "fetch"}


def test_vault_opens_as_an_obsidian_vault(initialised: Path):
    """A reviewer opening the folder should not meet a first-run wizard."""
    import json

    config = initialised / "Vault" / ".obsidian" / "app.json"
    assert config.is_file()
    assert json.loads(config.read_text(encoding="utf-8"))["attachmentFolderPath"]


def test_notes_are_readable_without_any_app(initialised: Path):
    """Obsidian is a viewer, never a dependency."""
    for name in ("Home.md", "Changelog.md", "Context/Conventions.md"):
        assert (initialised / "Vault" / name).read_text(encoding="utf-8").strip()


# -- what ends up in the user's repository ---------------------------------


def _tracked_after_add(root: Path) -> list[str]:
    """Files git would actually commit, honouring .gitignore."""
    import subprocess

    subprocess.run(["git", "add", "-A"], cwd=root, capture_output=True, check=False)
    out = subprocess.run(
        ["git", "diff", "--cached", "--name-only"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    return [line for line in out.stdout.splitlines() if line.strip()]


def test_no_committed_file_contains_a_machine_specific_path(initialised: Path):
    """The template's original sin, in a new hiding place.

    Generated MCP configs hold absolute paths. Committing them republishes one
    machine's home-directory layout and hands teammates a config that is wrong
    for them. They must be ignored, not merely regenerated.
    """
    offenders = []
    for rel in _tracked_after_add(initialised):
        path = initialised / rel
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if str(initialised) in text:
            offenders.append(rel)
    assert not offenders, f"machine-specific paths would be committed: {offenders}"


def test_generated_editor_configs_are_not_committed(initialised: Path):
    tracked = _tracked_after_add(initialised)
    for prefix in (".claude/", ".cursor/", ".continue/", ".mcp.json", ".contextkeel/"):
        leaked = [f for f in tracked if f.startswith(prefix)]
        assert not leaked, (
            f"{prefix} is generated and should not be committed: {leaked[:3]}"
        )


def test_authored_content_IS_committed(initialised: Path):
    """Ignoring generated files must not throw away the notes with them."""
    tracked = set(_tracked_after_add(initialised))
    assert any(f.startswith("Vault/") for f in tracked), (
        "notes must travel with the repo"
    )
    assert "AGENTS.md" in tracked, "shared conventions are human-readable and portable"


# -- shell edits refresh the index too -------------------------------------


def test_shell_commands_trigger_the_sync_hook_in_claude(initialised: Path):
    settings = json.loads(
        (initialised / ".claude" / "settings.json").read_text(encoding="utf-8")
    )
    bash_sync = [
        entry
        for entry in settings["hooks"]["PostToolUse"]
        if re.fullmatch(entry["matcher"], "Bash")
        and any(h["command"] == "ckeel _hook sync" for h in entry["hooks"])
    ]
    assert bash_sync, settings["hooks"]["PostToolUse"]
    tidy_on_bash = [
        entry
        for entry in settings["hooks"]["PostToolUse"]
        if re.fullmatch(entry["matcher"], "Bash")
        and any("tidy" in h["command"] for h in entry["hooks"])
    ]
    assert not tidy_on_bash


def test_cursor_refreshes_after_shell_commands_and_on_stop(initialised: Path):
    hooks = json.loads(
        (initialised / ".cursor" / "hooks.json").read_text(encoding="utf-8")
    )["hooks"]
    assert [h["command"] for h in hooks["afterShellExecution"]] == ["ckeel _hook sync"]
    assert [h["command"] for h in hooks["stop"]] == ["ckeel _hook sync-on-stop"]
    assert "ckeel _hook sync-on-stop" not in [
        h["command"] for h in hooks["afterFileEdit"]
    ]


# -- shared JSON configs: we own our entries, not the file ------------------


def _render(root: Path, *, check: bool = False) -> engine.RenderReport:
    workspace = open_workspace(root)
    known = {
        k: v
        for k, v in workspace.state.rendered_fingerprints.items()
        if not k.startswith("vault:")
    }
    return engine.render(
        root,
        workspace.config,
        workspace.vault_dir,
        default_hooks(),
        known,
        check=check,
    )


def test_editor_added_permissions_are_not_a_hand_edit(initialised: Path):
    """Claude Code's "always allow" appends to the file; we must keep updating it."""
    path = initialised / ".claude" / "settings.json"
    settings = json.loads(path.read_text(encoding="utf-8"))
    settings["permissions"]["allow"].append("Bash(npm run lint:*)")
    settings["permissions"]["defaultMode"] = "acceptEdits"
    settings["permissions"]["ask"] = ["Bash(git push:*)"]
    settings["model"] = "opus"
    # As if written by an older version: one of our hooks is missing.
    settings["hooks"]["PostToolUse"] = settings["hooks"]["PostToolUse"][:1]
    path.write_text(json.dumps(settings, indent=4), encoding="utf-8")

    report = _render(initialised)

    assert ".claude/settings.json" not in report.conflicts
    assert ".claude/settings.json" in report.updated
    merged = json.loads(path.read_text(encoding="utf-8"))
    assert "Bash(npm run lint:*)" in merged["permissions"]["allow"]
    assert merged["permissions"]["defaultMode"] == "acceptEdits"
    assert merged["permissions"]["ask"] == ["Bash(git push:*)"]
    assert merged["model"] == "opus"
    commands = [
        h["command"] for e in merged["hooks"]["PostToolUse"] for h in e["hooks"]
    ]
    assert commands.count("ckeel _hook sync") == 2
    assert not _render(initialised, check=True).changed, "merge is not stable"


def test_user_added_mcp_servers_survive_and_ours_stay_current(initialised: Path):
    for rel in (".mcp.json", ".cursor/mcp.json", ".continue/mcpServers/mcp.json"):
        path = initialised / rel
        config = json.loads(path.read_text(encoding="utf-8"))
        config["mcpServers"]["mine"] = {"command": "my-server", "args": []}
        config["mcpServers"]["contextkeel"]["args"] = ["stale"]
        path.write_text(json.dumps(config), encoding="utf-8")

    report = _render(initialised)

    for rel in (".mcp.json", ".cursor/mcp.json", ".continue/mcpServers/mcp.json"):
        assert rel not in report.conflicts
        servers = json.loads((initialised / rel).read_text(encoding="utf-8"))[
            "mcpServers"
        ]
        assert servers["mine"] == {"command": "my-server", "args": []}
        assert servers["contextkeel"]["args"][0] == "mcp-serve"


def test_unparseable_shared_config_is_preserved_and_reported(initialised: Path):
    path = initialised / ".claude" / "settings.json"
    path.write_text("{ not json", encoding="utf-8")

    report = _render(initialised)

    assert ".claude/settings.json" in report.conflicts
    assert path.read_text(encoding="utf-8") == "{ not json"


# -- secrets ----------------------------------------------------------------

SECRET_PATHS = [
    ".env",
    "app/.env.local",
    ".env.production",
    ".env.staging.local",
    "certs/server.pem",
    "tls.key",
    "home/.ssh/id_rsa",
    "id_ed25519",
    "keystore.p12",
    "credentials.json",
    "credentials-prod.json",
    "config/secrets.yaml",
]


def _deny(root: Path) -> list[str]:
    settings = json.loads((root / ".claude" / "settings.json").read_text("utf-8"))
    return settings["permissions"]["deny"]


def _rule_globs(deny: list[str], tool: str) -> list[str]:
    return [r[len(tool) + 1 : -1] for r in deny if r.startswith(f"{tool}(")]


def _read_denied(deny: list[str], path: str) -> bool:
    import fnmatch

    name = path.rsplit("/", 1)[-1]
    return any(
        fnmatch.fnmatchcase(name, glob.removeprefix("**/"))
        for glob in _rule_globs(deny, "Read")
    )


def _bash_denied(deny: list[str], command: str) -> bool:
    import fnmatch

    return any(fnmatch.fnmatchcase(command, g) for g in _rule_globs(deny, "Bash"))


@pytest.mark.parametrize("path", SECRET_PATHS)
def test_common_secret_files_are_denied_to_read(initialised: Path, path: str):
    assert _read_denied(_deny(initialised), path)


@pytest.mark.parametrize(
    "command",
    ["cat .env", "head config/secrets.yaml", "tail tls.key", "cat certs/server.pem"],
)
def test_common_shell_reads_of_secrets_are_denied(initialised: Path, command: str):
    assert _bash_denied(_deny(initialised), command)


def test_the_example_env_file_stays_readable(initialised: Path):
    deny = _deny(initialised)
    assert not _read_denied(deny, ".env.example")
    assert not _bash_denied(deny, "cat .env.example")


def test_retired_deny_rules_are_removed_and_user_rules_kept(initialised: Path):
    path = initialised / ".claude" / "settings.json"
    settings = json.loads(path.read_text(encoding="utf-8"))
    settings["permissions"]["deny"] += ["Read(**/.env.*)", "Read(**/my-vault.txt)"]
    path.write_text(json.dumps(settings, indent=2), encoding="utf-8")

    _render(initialised)

    deny = _deny(initialised)
    assert "Read(**/.env.*)" not in deny
    assert "Read(**/my-vault.txt)" in deny
