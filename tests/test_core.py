"""Unit coverage for the foundation and the hook runner."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from contextkeel import config as config_mod
from contextkeel import paths
from contextkeel import platform as ckplat
from contextkeel import state as state_mod
from contextkeel.cli import plan as plan_cmd
from contextkeel.errors import BackendUnavailable, StateError
from contextkeel.hooks import runner, syncjob
from contextkeel.vault import changelog, notes, scaffold

# -- config ----------------------------------------------------------------


def test_detects_node_stack(node_repo: Path):
    cfg = config_mod.resolve(config_mod.load(node_repo), node_repo)
    assert cfg.frontend.framework == "next"
    assert cfg.frontend.package_manager == "pnpm"
    assert cfg.frontend.styling == "tailwind"
    assert cfg.conventions.test_framework == "vitest"


def test_detects_python_stack(python_repo: Path):
    cfg = config_mod.resolve(config_mod.load(python_repo), python_repo)
    assert cfg.backend.language == "python"
    assert cfg.backend.framework == "fastapi"
    assert cfg.backend.package_manager == "uv"
    assert cfg.conventions.test_framework == "pytest"


def test_detects_go_stack(go_repo: Path):
    cfg = config_mod.resolve(config_mod.load(go_repo), go_repo)
    assert cfg.backend.language == "go"
    assert cfg.conventions.test_framework == "go-test"


def test_empty_repo_falls_back_to_defaults(empty_repo: Path):
    cfg = config_mod.resolve(config_mod.load(empty_repo), empty_repo)
    assert cfg.frontend.framework == "react"
    assert cfg.backend.framework == "express"


def test_malformed_config_never_blocks(tmp_path: Path):
    """Blocking a developer on config is the one thing this must not do."""
    (tmp_path / "project.yml").write_text("{{{ not yaml", encoding="utf-8")
    cfg = config_mod.load(tmp_path)
    assert cfg.defaults


def test_save_preserves_comments(tmp_path: Path):
    (tmp_path / "project.yml").write_text(
        "# a meaningful comment\nproject:\n  name: demo\n", encoding="utf-8"
    )
    cfg = config_mod.load(tmp_path)
    cfg.project.description = "set by a test"
    config_mod.save(cfg, tmp_path)
    assert "# a meaningful comment" in (tmp_path / "project.yml").read_text(
        encoding="utf-8"
    )


# -- paths and state -------------------------------------------------------


def test_repo_root_found_from_a_nested_directory(node_repo: Path):
    nested = node_repo / "src"
    assert paths.find_repo_root(nested) == node_repo


def test_gitignore_append_is_idempotent(node_repo: Path):
    assert paths.ensure_gitignored(node_repo) is True
    assert paths.ensure_gitignored(node_repo) is False
    assert (node_repo / ".gitignore").read_text(encoding="utf-8").count(
        ".contextkeel/"
    ) == 1


def test_corrupt_state_degrades_to_defaults(tmp_path: Path):
    path = tmp_path / "state.json"
    path.write_text("{ not json", encoding="utf-8")
    assert state_mod.load(path).selected_backend == ""
    assert path.with_suffix(".json.bak").is_file()


def test_future_schema_is_an_error(tmp_path: Path):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"schema_version": 999}), encoding="utf-8")
    with pytest.raises(StateError):
        state_mod.load(path)


# -- errors ----------------------------------------------------------------


def test_errors_keep_detail_but_neutralise_the_message():
    exc = BackendUnavailable("graphify 0.9 exited 1", backend="graphify")
    assert "graphify" in exc.detail
    assert "graphify" not in exc.user_message


# -- vault -----------------------------------------------------------------


def test_notes_merge_preserves_user_sections(tmp_path: Path):
    path = tmp_path / "note.md"
    path.write_text(
        "---\na: 1\n---\n\n## One\nbody\n\n## Mine\nkeep me\n", encoding="utf-8"
    )
    note = notes.load(path)
    notes.upsert_section(note, "One", "replaced")
    notes.save(note, path)
    text = path.read_text(encoding="utf-8")
    assert "keep me" in text
    assert "replaced" in text
    assert "a: 1" in text


def test_note_roundtrip_is_lossless(tmp_path: Path):
    original = "---\nx: 1\n---\n\nintro\n\n## A\nbody a\n\n## B\nbody b\n"
    path = tmp_path / "n.md"
    path.write_text(original, encoding="utf-8")
    notes.save(notes.load(path), path)
    assert path.read_text(encoding="utf-8") == original


def test_changelog_is_newest_first(tmp_path: Path):
    path = tmp_path / "Changelog.md"
    changelog.prepend_entry(path, "First", "Did a thing.")
    changelog.prepend_entry(path, "Second", "Did another thing.")
    lines = path.read_text(encoding="utf-8").splitlines()
    headings = [line for line in lines if line.startswith("## ")]
    assert "Second" in headings[0]


def test_changelog_rejects_machine_prose(tmp_path: Path):
    path = tmp_path / "Changelog.md"
    with pytest.raises(changelog.ChangelogError):
        changelog.prepend_entry(path, "Bad", "Edited src/app/main.py and friends.")


def test_adr_numbering_handles_gaps(tmp_path: Path):
    decisions = tmp_path / "Decisions"
    decisions.mkdir()
    (decisions / "0001-a.md").write_text("x", encoding="utf-8")
    (decisions / "0007-b.md").write_text("x", encoding="utf-8")
    assert changelog.next_adr_number(decisions) == 8


def test_scaffold_is_idempotent(tmp_path: Path, empty_repo: Path):
    cfg = config_mod.resolve(config_mod.load(empty_repo), empty_repo)
    vault = tmp_path / "Vault"
    first = scaffold.scaffold(vault, cfg)
    second = scaffold.scaffold(vault, cfg, first.fingerprints)
    assert first.created
    assert not second.changed


# -- hooks: the rules that matter ------------------------------------------


def test_hook_always_exits_zero_even_when_the_handler_raises(monkeypatch, capsys):
    def explode(payload):
        raise RuntimeError("boom")

    monkeypatch.setitem(runner.HANDLERS, "tidy", explode)
    monkeypatch.setattr(runner, "_read_stdin", lambda: {})
    assert runner.run("tidy") == 0
    assert capsys.readouterr().out == "{}"


def test_hook_exits_zero_for_an_unknown_name(monkeypatch, capsys):
    monkeypatch.setattr(runner, "_read_stdin", lambda: {})
    assert runner.run("no-such-hook") == 0
    assert capsys.readouterr().out == "{}"


def test_hook_reads_both_payload_shapes():
    nested = {"tool_input": {"file_path": "/x/a.md"}}
    flat = {"file_path": "/x/a.md"}
    assert runner._file_path_from(nested) == Path("/x/a.md")
    assert runner._file_path_from(flat) == Path("/x/a.md")


def _tidy(root: Path, path: Path, text: str) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    runner.tidy_markdown({"cwd": str(root), "tool_input": {"file_path": str(path)}})
    return path.read_text(encoding="utf-8")


def test_tidy_normalises_vault_notes(empty_repo: Path):
    note = empty_repo / "Vault" / "note.md"
    assert _tidy(empty_repo, note, "a \t\n\n\n\nb\n\n\n") == "a\n\nb\n"


def test_tidy_leaves_markdown_outside_the_vault_alone(empty_repo: Path, tmp_path):
    messy = "a   \n\n\n\nb\n\n\n"
    assert _tidy(empty_repo, empty_repo / "README.md", messy) == messy
    elsewhere = tmp_path / "elsewhere" / "Vault" / "note.md"
    assert _tidy(empty_repo, elsewhere, messy) == messy


def test_tidy_keeps_fenced_code_verbatim(empty_repo: Path):
    text = "x\n\n```py\ndef f():  \n\n\n\n    pass\t\n```\n\n~~~\na  \n\n\n~~~\n"
    assert _tidy(empty_repo, empty_repo / "Vault" / "code.md", text) == text


def test_tidy_keeps_a_two_space_hard_line_break(empty_repo: Path):
    text = "first line  \nsecond line\n"
    assert _tidy(empty_repo, empty_repo / "Vault" / "break.md", text) == text


def _pin_builtin_backend(root: Path) -> None:
    """Workers run in a fresh process, so pin the bundled indexer on disk."""
    project = root / "project.yml"
    text = project.read_text(encoding="utf-8")
    assert "backend: ''" in text
    project.write_text(
        text.replace("backend: ''", "backend: builtin"), encoding="utf-8"
    )


def test_sync_hook_returns_at_once_and_the_worker_rebuilds(
    node_repo: Path, no_preferred_backend
):
    """The real hook, as an editor runs it: a subprocess fed a JSON payload."""
    import subprocess
    import sys
    import time

    from contextkeel.cli import init as init_cmd

    init_cmd.run(node_repo, auto=True, no_viewer=True)
    _pin_builtin_backend(node_repo)
    layout = paths.layout(node_repo)
    layout.index_json.unlink()

    started = time.monotonic()
    proc = subprocess.run(
        [sys.executable, "-m", "contextkeel.cli.main", "_hook", "sync"],
        input=json.dumps({"cwd": str(node_repo), "tool_name": "Bash"}),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0
    assert proc.stdout == "{}"
    assert time.monotonic() - started < 15

    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if layout.index_json.is_file() and not syncjob.is_locked(layout):
            break
        time.sleep(0.2)
    assert layout.index_json.is_file(), "the background worker never wrote the index"
    assert not (layout.workspace / "sync.lock").exists(), "the lock was not released"


def test_sync_requests_are_debounced_but_stop_always_runs(
    node_repo: Path, no_preferred_backend, monkeypatch
):
    from contextkeel.cli import init as init_cmd

    init_cmd.run(node_repo, auto=True, no_viewer=True)
    spawned: list[list[str]] = []
    monkeypatch.setattr(
        ckplat, "spawn_detached", lambda cmd, cwd=None: spawned.append(cmd)
    )

    assert syncjob.request(node_repo) is syncjob.Outcome.SPAWNED
    assert syncjob.request(node_repo) is syncjob.Outcome.DEBOUNCED
    assert syncjob.request(node_repo, force=True) is syncjob.Outcome.SPAWNED
    assert len(spawned) == 2
    assert all(cmd[-1] == "_sync-worker" for cmd in spawned)


def test_a_request_during_a_running_sync_reruns_it_once(
    node_repo: Path, no_preferred_backend, monkeypatch
):
    from contextkeel.cli import init as init_cmd

    init_cmd.run(node_repo, auto=True, no_viewer=True)
    spawned: list[list[str]] = []
    monkeypatch.setattr(
        ckplat, "spawn_detached", lambda cmd, cwd=None: spawned.append(cmd)
    )
    passes: list[int] = []

    def refresh(root: Path) -> None:
        passes.append(1)
        if len(passes) == 1:
            # An edit lands while the first pass is building.
            assert syncjob.request(root, force=True) is syncjob.Outcome.QUEUED

    syncjob.run_worker(node_repo, refresh)

    assert len(passes) == 2
    assert not spawned, "a second worker was started alongside the first"
    assert not syncjob.is_locked(paths.layout(node_repo))


def test_a_second_worker_does_not_run_while_one_holds_the_lock(
    node_repo: Path, no_preferred_backend
):
    from contextkeel.cli import init as init_cmd

    init_cmd.run(node_repo, auto=True, no_viewer=True)
    layout = paths.layout(node_repo)
    ran: list[Path] = []
    with syncjob.held(layout) as acquired:
        assert acquired
        syncjob.run_worker(node_repo, ran.append)
    assert not ran
    assert (layout.workspace / "sync.dirty").exists()


def test_a_failed_index_write_keeps_the_previous_index(tmp_path: Path, monkeypatch):
    import os

    from contextkeel.graph import report
    from contextkeel.graph.base import IndexResult, Node

    report.write(IndexResult(nodes=[Node(id="old")]), tmp_path)
    before = (tmp_path / "index.json").read_text(encoding="utf-8")

    def interrupted(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", interrupted)
    with pytest.raises(OSError):
        report.write(IndexResult(nodes=[Node(id="new")]), tmp_path)

    assert (tmp_path / "index.json").read_text(encoding="utf-8") == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["REPORT.md", "index.json"]


# -- plan format -----------------------------------------------------------


def test_plan_boxes_are_aligned():
    entry = plan_cmd.PromptEntry(
        code="CK-0001",
        scope="S1",
        scope_name="Foundation",
        title="A title",
        files=["a/b.py"],
        critical=True,
    )
    lines = plan_cmd.render_box(entry).splitlines()
    assert len({len(line) for line in lines}) == 1


def test_plan_validates_and_catches_broken_pointers():
    entries = [
        plan_cmd.PromptEntry(
            code="CK-0000", scope="S0", scope_name="Setup", title="Setup"
        ),
        plan_cmd.PromptEntry(
            code="CK-0001", scope="S1", scope_name="Build", title="Build"
        ),
    ]
    text = plan_cmd.render_plan("demo", "backend", entries)
    assert plan_cmd.validate(text) == []
    assert plan_cmd.validate(
        text.replace("NEXT       : CK-0001", "NEXT       : CK-9999")
    )


def test_retrofit_codes_use_letter_suffixes():
    entries = [
        plan_cmd.PromptEntry(code="CK-0009", scope="S1", scope_name="Build", title="x")
    ]
    text = plan_cmd.render_plan("demo", "backend", entries)
    assert plan_cmd.next_retrofit_code(text, "CK-0009") == "CK-0009A"


# -- tier inference --------------------------------------------------------


def test_python_cli_is_not_given_a_phantom_frontend(python_repo: Path):
    """The 'works with nothing configured' rule must not invent tiers."""
    cfg = config_mod.resolve(config_mod.load(python_repo), python_repo)
    assert cfg.project.type == "backend"
    assert not cfg.has_frontend
    assert cfg.backend.language == "python"
    # The defaults block describes a TypeScript/Express stack; it must not be
    # layered on top of a detected Python one.
    assert cfg.backend.framework != "express"
    assert cfg.backend.runtime != "node"


def test_go_repo_is_backend_only(go_repo: Path):
    cfg = config_mod.resolve(config_mod.load(go_repo), go_repo)
    assert cfg.project.type == "backend"
    assert cfg.backend.language == "go"


def test_node_app_with_a_frontend_stays_fullstack(node_repo: Path):
    cfg = config_mod.resolve(config_mod.load(node_repo), node_repo)
    assert cfg.has_frontend
    assert cfg.frontend.framework == "next"


def test_empty_repo_still_gets_a_working_default(empty_repo: Path):
    cfg = config_mod.resolve(config_mod.load(empty_repo), empty_repo)
    assert cfg.project.type == "fullstack"
    assert cfg.frontend.framework == "react"


# -- console encoding ------------------------------------------------------


def test_output_survives_a_cp1252_stream(monkeypatch):
    """Windows consoles default to cp1252 and cannot encode the arrow glyph.

    This crashed `ckeel init` on Windows with UnicodeEncodeError. Streams that
    can be switched to UTF-8 are; this covers the ones that cannot, which is
    the case that actually broke.
    """
    import io
    import sys as _sys

    from contextkeel import console

    class Cp1252Stream(io.StringIO):
        """No reconfigure(), so the UTF-8 upgrade cannot rescue it."""

        encoding = "cp1252"

    stream = Cp1252Stream()
    console.configure()
    monkeypatch.setattr(_sys, "stdout", stream)

    console.step("Setting up demo")
    console.ok("done")

    written = stream.getvalue()
    assert "-> Setting up demo" in written
    assert "OK done" in written
    assert "\u2192" not in written and "\u2713" not in written
    # And it must be genuinely encodable on such a console.
    written.encode("cp1252")


# -- several projects on one machine ---------------------------------------


def test_each_project_keeps_its_own_state(node_repo: Path, python_repo: Path):
    """One installed ckeel serves many repos, like git itself does."""
    from contextkeel.cli import init as init_cmd
    from contextkeel.graph import report

    init_cmd.run(node_repo, auto=True, no_viewer=True)
    init_cmd.run(python_repo, auto=True, no_viewer=True)

    a = config_mod.resolve(config_mod.load(node_repo), node_repo)
    b = config_mod.resolve(config_mod.load(python_repo), python_repo)
    assert a.project.name != b.project.name
    assert a.backend.language != b.backend.language

    ia = report.read(paths.layout(node_repo).index)
    ib = report.read(paths.layout(python_repo).index)
    assert {n.path for n in ia.nodes}.isdisjoint({n.path for n in ib.nodes})


def test_a_folder_of_projects_is_not_itself_a_project(tmp_path: Path):
    """Being one directory too high must fail loudly, not silently.

    Initialising a folder that merely contains repositories would give several
    unrelated projects one shared vault and one index spanning all of them.
    """
    from contextkeel.cli import init as init_cmd

    workspace = tmp_path / "projects"
    for name in ("alpha", "beta"):
        (workspace / name / ".git").mkdir(parents=True)

    assert init_cmd.run(workspace, auto=True, no_viewer=True) == 1
    assert not (workspace / ".contextkeel").exists()
    assert not (workspace / "Vault").exists()


def test_an_empty_folder_can_still_start_a_project(tmp_path: Path):
    """The guard must not block the ordinary greenfield case."""
    from contextkeel.cli import init as init_cmd

    fresh = tmp_path / "brand-new"
    fresh.mkdir()
    assert init_cmd.run(fresh, auto=True, no_viewer=True) == 0
    assert (fresh / "Vault").is_dir()


def test_read_only_commands_do_not_create_a_workspace(tmp_path: Path):
    """`status` documents itself as writing nothing; it must not."""
    from contextkeel.cli import status as status_cmd

    bare = tmp_path / "not-a-project"
    bare.mkdir()
    assert status_cmd.run(bare) == 1
    assert not (bare / ".contextkeel").exists()


def test_subdirectory_resolves_to_the_owning_project(node_repo: Path):
    nested = node_repo / "src"
    assert paths.find_root_info(nested).path == node_repo
    assert paths.find_root_info(nested).found_by == "git"
