# GitCrab compatibility tools

These helpers compare [GitCrab](https://github.com/git-rust/git-crab) with GitLab FOSS CE 19.6.2 and support migration rehearsals. GitCrab builds and runs without this repository or Ruby.

Start with the [GitLab CE Compatibility and Performance Benchmark](benchmark/README.md) to inspect contract IDs, run the two-way database and storage exchange, or read an archived report. The summary separates schema diagnostics, direct startup, conversion, replay and performance.

## Use from GitCrab

Run these commands from the GitCrab checkout. The submodule pins the helpers to the revision expected by that checkout.

```sh
git submodule update --init tools/ce
```

Use [GitLab FOSS revision 1d622ae](https://gitlab.com/gitlab-org/gitlab-foss/-/tree/1d622aeef067af01274e9569ac3760c8c15c7e1d) and disposable instances with synthetic data. The labs can change users, permissions, repositories and stored data. Keep credentials, captures and exports outside both checkouts.

| Directory | Purpose | Instructions |
| --- | --- | --- |
| [api](api) | Validate REST responses with `json_schemer` 2.4.0 and export Rails routes | [REST comparisons](https://github.com/git-rust/git-crab/blob/main/tests/compat/README.md#rest-responses) |
| [qa](qa) | Run pinned GitLab QA suites and collect metadata with the upstream bundle | [GitLab QA](https://github.com/git-rust/git-crab/blob/main/tests/compat/README.md#upstream-gitlab-qa) |
| [gitaly](gitaly) | Run Gitaly labs and load the profile and work item bridges inside CE | [Adapter labs](interop/gitaly/README.md) |
| [interop](interop) | Build the CE web gateway, Gitaly adapter and work item library | [CE adapters](#ce-adapters) |
| [migration](migration) | Export external diffs and rehearse conversions on isolated snapshots | [External diffs](https://github.com/git-rust/git-crab/blob/main/docs/migration.md#external-merge-request-diffs) and [exchange](benchmark/README.md#run-the-two-way-exchange) |

## CE adapters

The [CE web gateway](interop/ce-web) uses GitCrab's CI trace formatter. From this repository's root, link the server checkout before building the gateway locally.

```sh
./benchmark/run prepare /absolute/gitcrab
cargo build --locked --manifest-path interop/ce-web/Cargo.toml --bin forge-ce-web
```

When this repository is checked out at `tools/ce`, run the [reference stack](https://github.com/git-rust/git-crab/blob/main/docs/ce-web.md) from the GitCrab root. Compose builds its own gateway image.

```sh
docker compose -f qa/ce-web.compose.yaml up -d --build --wait --wait-timeout 720
```

### Run the isolated CE adapter lab

The Gitaly adapter and work item library build independently of GitCrab. To repeat the [CI check](.github/workflows/adapter-lab.yml), use a disposable Linux x86_64 machine with local Docker, Python 3.11 or later, Ruby and Rust 1.100.0. Run from this repository's root.

```sh
set -eu
export RUSTUP_TOOLCHAIN=1.100.0 CARGO_BUILD_JOBS=2 CARGO_PROFILE_DEV_DEBUG=0 CARGO_INCREMENTAL=0
CARGO_TARGET_DIR=$(mktemp -d)
export CARGO_TARGET_DIR
cargo build --locked --manifest-path interop/gitaly/Cargo.toml
cargo build --locked --manifest-path interop/ce-work-items/Cargo.toml
python3 -B gitaly/adapter_lab.py "$CARGO_TARGET_DIR/debug"
```

The lab starts GitLab CE 19.6.2 with `--network none` and synthetic data. It compares proxied reads with Gitaly, checks refs and branch operations, and verifies work item creation and rollback in the Puma fixture without a browser. GitCrab compatibility requires a separate paired run.

The [manual Gitaly labs](interop/gitaly/README.md) use `interop/gitaly/target/debug/forge-gitaly` by default. For the build above, set `GITALY_BIN` to `$CARGO_TARGET_DIR/debug/forge-gitaly` and `FORGE_CE_WORK_ITEM_LIB` to `$CARGO_TARGET_DIR/debug/libforge_ce_work_items.so` for work item probes.

## Develop

From this repository, run the local checks with Bash, Ruby and the `json_schemer` gem. They use a temporary schema and require no server or credentials.

```sh
gem install json_schemer -v 2.4.0
bash test.sh
```

For changes that touch both repositories, publish the helper commit first. Check out that commit under `tools/ce`, run the affected comparisons, and stage the updated submodule in GitCrab with `git add tools/ce`.

The original helpers came from [GitCrab at 1d4a326](https://github.com/git-rust/git-crab/tree/1d4a3267eb9fc9c4c7ccec0c2d9bd9b6736597f8) and the three Rust adapters from [GitCrab at 706245b](https://github.com/git-rust/git-crab/tree/706245b68e276dc37fcf846cd76a9751cb942942/interop). See [LICENSE](LICENSE).
