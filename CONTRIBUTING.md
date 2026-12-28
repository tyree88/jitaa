# Contributing to JITAA

Thank you for your interest in contributing to **JITAA (Just-in-Time Agent Access, formerly Ephemeral Agents)**.

## Prerequisites

- **Python 3.12+** — required for the core library and offline acceptance suite (zero third-party runtime dependencies).
- **Rust 1.97.0 via `rustup` + C linker (`cc`)** — required only when modifying or testing `rust/` (pinned in [rust-toolchain.toml](rust-toolchain.toml)).
- **Node 26** — required only for the Operations UI, Playground, and local MCP gateway in [examples/example-app](examples/example-app/README.md).
- **Docker** — optional; used for PostgreSQL, Kubernetes (`first_tool.py`), Docker-worker, and SPIRE integration suites.

## Local Checks Before Opening a Pull Request

From the repository root:

```sh
# Offline Python core and acceptance suite (no Cargo, Docker, or cloud account required)
python3 -m unittest discover -s tests -v
```

When changing files under `rust/`:

```sh
cargo fmt --manifest-path rust/Cargo.toml --check
cargo clippy --manifest-path rust/Cargo.toml --locked --offline --all-targets -- -D warnings
cargo test --manifest-path rust/Cargo.toml --locked --offline
cargo test --manifest-path rust/host/Cargo.toml --locked
cargo test --manifest-path rust/service/Cargo.toml --locked
```

When changing documentation or UI files:

- Verify relative Markdown links resolve and keep `docs/python.md` and `docs/guide.md` first code blocks synchronized (`tests/test_read_bindings.py`).
- Keep `docs/first-protected-tool.md` code blocks and expected stdout synchronized with `examples/task/first_tool.py` (`tests/test_first_tool.py`).
- Keep `docs/architecture-principles.md` status headings and counts matching test tags (`npm test` in `examples/example-app`).

## Pull Requests and Review

- Target **`dev`** for all pull requests (`gh pr create --base dev`). `main` holds releases and accepts promotions from `dev` merged by the maintainer.
- External contributors do not need to set any GitHub commit statuses; open a standard pull request describing:
  - What changed and which requirement or issue it addresses.
  - Observed evidence for authorization changes: an **allowed call**, a **denied call with zero provider calls**, and an **unaffected peer** (using synthetic data only — never commit real credentials, inventory, or payloads).
  - Relevant principle IDs (`P*` in [docs/architecture-principles.md](docs/architecture-principles.md)) and pitfall IDs (`PFL-*` in [PITFALLS.md](PITFALLS.md)).
  - Exact commands run and any skipped checks.
- [AGENTS.md](AGENTS.md) documents the maintainer's internal multi-agent review and `agent-review` status workflow.

## Security Issues

Please do not report security vulnerabilities in public issues or pull requests. See [SECURITY.md](SECURITY.md).

## Licensing

By submitting a contribution, you agree that your contribution will be licensed under the **Apache License, Version 2.0** (see Section 5 of [LICENSE](LICENSE)). Preserve third-party notices in [NOTICE](NOTICE) and embedded assets (such as `docs/*.svg`).
