# Contributing to JITAA

Thank you for your interest in contributing to **JITAA (Just-in-Time Agent Access, formerly Ephemeral Agents)**.

## Prerequisites

- **Python 3.12+** — required for the core library and offline acceptance suite (zero third-party runtime dependencies).
- **Rust 1.97.0 via `rustup` + C linker (`cc`)** — required only when modifying or testing `rust/` (pinned in [rust-toolchain.toml](rust-toolchain.toml)).
- **Node 26** — required only for the Operations UI, Playground, and local MCP gateway in [dashboard](dashboard/README.md).
- **Docker** — optional; used for PostgreSQL, Kubernetes (`first_tool.py`), Docker-worker, and SPIRE integration suites.

## Local Checks Before Opening a Pull Request

Run these from the repository root. [offline.yml](.github/workflows/offline.yml) is the full list that a pull request must pass.

```sh
# Offline Python core and acceptance suite (no Cargo, Docker, or cloud account required)
python3 -m unittest discover -s tests -v
```

When changing `rust/bench` or `tools/local_ci`:

```sh
python3 -B -m unittest discover -s rust/bench -v
python3 -B -m unittest discover -s tools/local_ci -v  # As root, set PYTHONDONTWRITEBYTECODE=1.
```

When changing files under `rust/`:

```sh
cargo fmt --manifest-path rust/Cargo.toml --check
cargo clippy --manifest-path rust/Cargo.toml --locked --offline --all-targets -- -D warnings
cargo test --manifest-path rust/Cargo.toml --locked --offline
for part in host service; do
  cargo fmt --manifest-path rust/$part/Cargo.toml --check
  cargo clippy --manifest-path rust/$part/Cargo.toml --locked --all-targets -- -D warnings
  cargo test --manifest-path rust/$part/Cargo.toml --locked
done
# The service suite runs this binary.
cargo build --manifest-path rust/service/Cargo.toml --locked
python3 -B -m unittest discover -s tests -p rust_service_suite.py -v
```

When changing files under `dashboard`:

```sh
python3 -m pip install kubernetes==29.0.0
# The Rust host tests run this binary. Without Rust, skip this line and use EA_SKIP_RUST=1 npm test.
cargo build --manifest-path rust/service/Cargo.toml --locked
cd dashboard
npm ci
npm test
npm run build
```

When changing documentation or UI files:

- Verify relative Markdown links resolve and keep `docs/python.md` and `docs/guide.md` first code blocks synchronized (`tests/test_read_bindings.py`).
- Keep the links in `docs/` working, and the Python blocks in `docs/tutorials/` equal to the programs in `examples/tutorials/` (`tests/test_docs.py`).
- Keep `docs/first-protected-tool.md` code blocks and expected stdout synchronized with `examples/task/first_tool.py` (`tests/test_first_tool.py`).
- Keep `docs/architecture-principles.md` status headings and counts matching test tags (`npm test` in `dashboard`).

## Pull Requests and Review

- Target **`dev`** for all pull requests (`gh pr create --base dev`). `main` holds releases and accepts promotions from `dev` merged by the maintainer.
- External contributors do not need to set any GitHub commit statuses; open a standard pull request describing:
  - What changed and which requirement or issue it addresses.
  - Observed evidence for authorization changes: an **allowed call**, a **denied call with zero provider calls**, and an **unaffected peer** (using synthetic data only — never commit real credentials, inventory, or payloads).
  - Relevant principle IDs (`P*` in [docs/architecture-principles.md](docs/architecture-principles.md)) and pitfall IDs (`PFL-*` in [PITFALLS.md](dev-docs/PITFALLS.md)).
  - Exact commands run and any skipped checks.
- [AGENTS.md](AGENTS.md) documents the maintainer's internal multi-agent review and `agent-review` status workflow.

## Publish the Python packages

Only the maintainer, `tyree88`, publishes. `jitaa` and `jitaa-client` go to PyPI together, with one version, from a release on `main`. PyPI never takes the same version twice, so a fix needs a new version.

1. Raise `version` in `pyproject.toml` and `sdk/python/pyproject.toml`, and release that to `main`. The first release keeps `0.1.0`.
2. On that commit, run `tools/build_python.sh NEW_DIRECTORY`. It builds both wheels, tries each in a new environment and prints their hashes. It publishes nothing.
3. Push the tag `v<version>` on that commit. [publish.yml](.github/workflows/publish.yml) runs the same script and uploads the wheels.

**Once, before the first release:** in the [PyPI publishing settings](https://pypi.org/manage/account/publishing/), add a pending publisher for each project: owner `tyree88`, repository `jitaa`, workflow `publish.yml`, environment `pypi-jitaa` for `jitaa` and `pypi-jitaa-client` for `jitaa-client`. In the GitHub settings of the repository, create both environments with `tyree88` as required reviewer. On each, allow deployments from tags that match `v*` only, and turn off the bypass for administrators: a branch can carry its own version of the workflow. Do this before any `v*` tag: GitHub creates a missing environment without protection, and the tag would then publish with no further question. A pending publisher does not reserve the name. So add no `pip install` line with a PyPI name to the README or the guides until the package is there.

`jitaa-rust` is not published. Its build must come from the same commit as the `jitaa` that it runs with ([PFL-198](dev-docs/PITFALLS.md)).

## Security Issues

Please do not report security vulnerabilities in public issues or pull requests. See [SECURITY.md](SECURITY.md).

## Licensing

By submitting a contribution, you agree that your contribution will be licensed under the **Apache License, Version 2.0** (see Section 5 of [LICENSE](LICENSE)). Preserve third-party notices in [NOTICE](NOTICE) and embedded assets (such as `docs/*.svg`).
