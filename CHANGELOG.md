# Changelog

Releases of the **contextkeel package**. Not to be confused with the
`Vault/Changelog.md` that contextkeel generates inside *your* project — that
one records what shipped in your work, in plain language, for you.

Format follows [Keep a Changelog](https://keepachangelog.com/).

## [Unreleased]

### Security
- The installers install only the GitHub tarball of a pinned release tag
  (`CONTEXTKEEL_TAG`, default `v<version>`; `CONTEXTKEEL_REF` still overrides)
  and never the unclaimed `contextkeel` name on PyPI. `ckeel upgrade` and the
  update check use the latest `vX.Y.Z` tag from GitHub the same way.
- The auto-installed indexer is pinned to `graphifyy[sql]>=0.9.43,<0.10`.
- Documentation goes to an LLM provider only with
  `context.index_docs_with_llm: true`; an API key in the environment is no
  longer enough. `ckeel internals` says which mode was chosen and why.
- Wider secret deny rules (`.env` variants, keys, certificates, SSH keys,
  credentials and secrets files) for the Read tool, plus best-effort Bash
  denies for `cat`/`head`/`tail`/`less`. `.env.example` stays readable.

### Fixed
- The MCP server works on a default install: `mcp` is a regular dependency,
  and `ckeel doctor` starts the configured server and completes an MCP
  handshake.
- Hooks no longer build the index in-process under a 5-second wall clock.
  They spawn a detached background worker, locked per repository, that
  re-runs once for edits made during a build. Index and state writes are
  atomic.
- The index also refreshes after shell commands (Claude Code `Bash`, Cursor
  `afterShellExecution`), and Cursor now refreshes on `stop`.
- `.claude/settings.json` and the MCP files are merged by entry, so editor
  additions such as "always allow" no longer freeze contextkeel's hooks and
  deny rules as a "hand-edit". Unrelated keys like `permissions.ask` survive.
- The tidy hook only touches notes in the repository's vault, and keeps
  fenced code and two-space hard line breaks.
- One runtime failure no longer leaves the backend marked degraded forever,
  a cached fallback is re-probed, and an empty repository yields an empty
  index instead of a backend failure.

## [0.1.0] — 2026-08-16

### Added
- One-line installers for macOS/Linux (`install.sh`) and Windows
  (`install.ps1`) that need nothing pre-installed: uv is bootstrapped first and
  supplies its own Python, so no system package manager and no sudo is
  involved on the normal path.
- `ckeel init` — detects the stack, writes editor configs, scaffolds notes,
  installs hooks, and builds a code index in one command.
- `ckeel doctor` / `doctor --fix`, `ckeel sync`, `ckeel status`, `ckeel plan`.
- Pluggable index backends: graphify when available, otherwise a bundled
  tree-sitter indexer that works offline. Degradation is silent and the output
  is identical either way.
- `ckeel internals` and `--expert` — full disclosure of every underlying tool,
  command and override for anyone who wants it.
- MCP server exposing `load_context`, `query_index`, `sync_context`, `status`
  and `plan`, registered automatically for every supported editor.
- Claude Code, Cursor and Continue configs generated from one canonical source,
  so they cannot drift apart.
