# GitLab CE Compatibility and Performance Benchmark

Compare GitCrab and [GitLab FOSS CE 19.6.2](https://gitlab.com/gitlab-org/gitlab-foss/-/tree/1d622aeef067af01274e9569ac3760c8c15c7e1d) on the same synthetic workload, exchange their databases and storage, then repeat the workload on the converted data.

**A passing schema diagnostic can mean both direct starts failed.** The paired run expects two specific failures before it tries conversion. Even if both conversions succeed and round B completes, those failed starts keep full replacement at `NO-GO`.

## Prepare and inspect the inventory

Start in a clean [GitCrab](https://github.com/git-rust/git-crab) checkout that pins this [companion repository](../README.md) under `tools/ce`. GitCrab can build and run without the benchmark. For the inventory you need Git, Python 3.11+ and the Rust toolchain from GitCrab. No running servers are required.

```bash
git submodule update --init -- tools/ce
server=$(pwd -P)
cd tools/ce/benchmark
./run prepare "$server"
./run build
./run inventory
```

With separate checkouts, start in `git-crab-compat/benchmark` and pass the absolute path of the GitCrab checkout to `./run prepare`. Run the remaining commands from this directory.

Preparation creates ignored links to the server sources, migrations, frontend, fixtures and helpers. The GraphQL examples always read `benchmark/frontend`. This link points to GitCrab's `tools/frontend` when present and to `frontend` on older revisions. If you switch layouts, inspect the existing link before removing it and running `./run prepare` again. The launcher refuses to overwrite a conflicting link or file.

Keep the printed `server_sha` and `benchmark_sha` with the server binary digest and the CE revision `1d622aeef067af01274e9569ac3760c8c15c7e1d`. Record the revision that built the actual server if it differs from the linked checkout.

`./run build` builds only the workload, evaluator and CI artifact tools. `./run inventory` writes the contract IDs and planned checks as JSON. A listed contract earns no compatibility credit. To bind a workload to that inventory, see the [scope compiler](tests/compat/benchmark/inventory.md) and [observation ledger](tests/compat/benchmark/ledger.md).

## Run a driver test

After `./run prepare`, run the examples in the [workload guides](tests/compat/benchmark/inventory.md) and [direct database exchange guide](tests/compat/db_swap/README.md) from `benchmark/`. Use the companion test launcher for both suites. For example, these commands exercise the inventory compiler and the database exchange driver with offline fixtures.

```bash
python3 -B driver.py run compat.benchmark.test_inventory --timeout 90
python3 -B driver.py run compat.db_swap.test_bench --timeout 90
```

When adapting an older `scripts/compat.py run` command for these two suites, keep the test ID and timeout. GitCrab's own compatibility tests still run from its checkout.

## Run the two-way exchange

Use an isolated Linux host and disposable synthetic data. The driver stops writers, copies databases and storage, runs shell jobs and changes the test instances. Keep credentials, logs, dumps and reports in private directories outside both checkouts. Never point the driver at a production instance.

1. Choose a trusted release build of `forge-server`. Set `FORGE_BIN` to its absolute path and verify its SHA-256 against the build record. Set `E8_FORGE_SHA` to its full commit if you override the prepared revision. Run this local preflight before changing the lab.

   ```bash
   ./run schema
   ```

   This checks the candidate migration history and import capabilities. The direct startup probes run later against restored databases.

2. Follow the [exchange runbook](tools/e8/exchange.md#set-up-the-lab) for the pinned CE image, browser clients, Runner 19.6.0 and Registry. Prepare the [synthetic CE fixture](tools/e8/reverse/README.md) with its original stores parked, four confirmed test users and no projects. Apply equal resource limits and disable external mail. Verify the [isolation manifest](tools/e8/exchange.md#check-lab-isolation). For a capacity study, start the [supplemental record](tools/e8/capacity.md#observe-a-paired-run) before round A.

3. Set `E8_LAB` to a fresh absolute path shorter than 65 characters on the private lab disk. Leave that directory absent so the driver can create it. With the runbook variables set, start the comparison.

   ```bash
   umask 077
   ./run compare
   ```

Round A exercises Git, API, CI, Registry and browser clients. The driver stops writes and checkpoints both databases and their storage. It restores copies, tries each application on the opposite database, then checks the two failure signatures. It converts both directions from the same checkpoint and checks inherited reads on both targets before admitting round B writes. Round B repeats the workload and verifies persistence after restart.

Inspect `$E8_LAB/a/results` if the run stops before B. Use `./run compare --from-checkpoint` only after the [checkpoint recovery checks](tools/e8/exchange.md#run-both-rounds). Keep interrupted attempts separate. Follow the [teardown instructions](tools/e8/exchange.md#teardown) even after a failure.

## Read or recompute a result

`./run report --input PATH` reads an evaluator **report.json** and prints a JSON summary. You can read an archived report without preparing a server. Exit zero means the summary was produced. Check the fields for the outcome.

```bash
./run report --input "$E8_LAB/b/results/report.json"
```

To recompute the evaluator result offline, use the same trusted evaluator version and the sealed **final.json** input. Save the new output separately. A failed evaluation can still produce a report. Set `PRIVATE` to an existing private directory and `E8_EXE` to the absolute evaluator path in your shell. The default debug build is `target/debug/examples/e8`.

```bash
recomputed=$(mktemp "${PRIVATE:?}/recomputed.XXXXXXXX")
"${E8_EXE:?}" "$E8_LAB/b/results/final.json" > "$recomputed"
./run report --input "$recomputed"
```

For a capacity study, pair the original input bytes with the [completed record](tools/e8/capacity.md#evaluate-and-inspect).

```bash
./run performance --input "$E8_LAB/b/results/final.json" \
  --record "$PRIVATE/capacity.json" --evaluator "$E8_EXE"
```

### Archived fields and current results

Read `ce_to_forge` and `forge_to_ce` independently. The summary preserves the original direction names. The example outcomes below describe the [synthetic regression](test_report.py).

| Evaluator field | Summary field | Interpretation |
| --- | --- | --- |
| `environment.forge.revision`, `environment.driver_revision` | `server_sha`, `benchmark_sha` | The server build and the benchmark checkout have independent commits. An absent historical driver revision stays `null`. |
| `environment.ce.version`, `environment.ce.revision` | `ce_version`, `ce_sha` | The reference must match the pinned CE version and commit. |
| `exchange.<direction>.direct` | `schema_diagnostic` | `passed` requires both four-project restores and the expected failures. GitCrab rejects CE's bigint project IDs before SQLx migration. CE reports SQLSTATE `42P07` on the opposite database. |
| `exchange.<direction>.direct.passed` | `direct_startup.<direction>` | Both starts are `failed` in this case. Each result describes the unconverted database. |
| `exchange.<direction>.converted.passed`, `transfer_modes` | `conversion.<direction>` | `passed` records a successful converted transfer in that direction after a failed direct start. |
| `exchange.round_b`, `rounds.B` | `replay` | `completed` records that round B ran. Inspect `blocked`, `interrupted` or `missing` separately. |
| `rounds.A`, `rounds.B`, `budgets` | `performance.A`, `performance.B` | Compare operation latency, throughput, CI queue time and resource totals. A skipped round or missing metric gives `status: missing`. Unavailable individual measurements remain `null`. |
| `passed`, `transfer_modes` | `evaluator_passed`, `transfer_modes` | The overall evaluator verdict and the selected mode (`direct`, `converted` or `blocked`) for each direction are preserved. |
| `direct_passed`, `transfer_modes`, both direct results | `full_replacement` | Failed direct starts imply `NO-GO`. Even two verified direct transfers leave replacement `not_assessed`. |

## Existing automation and archived runs

Keep archived E8 files intact. The launcher forwards existing `E7_*`, `E8_*` and `FORGE_*` settings. It supplies default executable paths under `$CARGO_TARGET_DIR/debug/examples` or `target/debug/examples` and preserves explicit overrides.

| Earlier invocation or setting | Use from `benchmark/` |
| --- | --- |
| `cargo build --locked --example e7 --example e8 --example e8_ci` | `./run build` |
| `"$E8_EXE" --inventory` | `./run inventory` |
| `bash tools/e8/paired.sh --check-candidate` | `./run schema` |
| `bash tools/e8/paired.sh` | `./run compare`, with the same `--from-checkpoint` option for recovery |
| `bash tools/e7/run.sh` | `./run workload` for the [shared workload](tools/e7/README.md) alone |
| `bash tools/e8/replay.sh` | `./run replay read FILE`, `./run replay start` or `./run replay stop` inside an initialized round B only |
| `python3 tools/e8/capacity.py` | `./run performance` with the same input, record and evaluator arguments |
| `E7_EXE`, `E8_EXE`, `E8_CI_EXE` | Workload, evaluator and artifact helper paths. Set all three to the release binaries for measured runs. |
| `E8_FORGE_SHA`, `E8_DRIVER_SHA` | Default to the linked server and companion commits respectively. Keep the companion checkout unchanged across rounds. |
| `E8_LAB`, `E8_CHECKPOINT`, `E8_DISPOSABLE_CE_ID` | Private run directory, checkpoint location and full disposable container ID. |

## Report a difference

When the same action on isolated GitLab FOSS CE 19.6.2 and GitCrab produces different results, search [GitCrab issues](https://github.com/git-rust/git-crab/issues) for the behavior. Update a match or [file a compatibility issue](https://github.com/git-rust/git-crab/issues/new?template=compatibility.yml) for each distinct server defect. Include both revisions, the benchmark SHA, case and phase, actor role, minimal setup, observed results on both sides and a link to the filtered run. Link the issue from the [compatibility checklist](https://github.com/git-rust/git-crab-compat/issues/73).

Keep harness errors, incomplete measurements and infrastructure failures in [the benchmark tracker](https://github.com/git-rust/git-crab-compat/issues). A source expectation alone still needs a paired run. Follow [private reporting instructions](https://github.com/git-rust/git-crab/blob/main/SECURITY.md) for sensitive findings.

## Vultr checks after publication

When GitCrab's [Docker Hub workflow](https://github.com/git-rust/git-crab/blob/main/.github/workflows/dockerhub.yml) publishes a new GitHub prerelease from protected `main`, it automatically calls the [workflow pinned by `tools/ce`](../.github/workflows/benchmark.yml). Only the publishing attempt can rent a VM. There is no standalone benchmark dispatch or paid retry. `./run vultr` points to the [setup and cleanup guide](tools/vultr/README.md).

The job runs `MODE=compatibility` for CE import, external reviews, CI history and rollback. It skips paired exchange and performance measurements. A pass cannot authorize round A under [ST-037](https://github.com/git-rust/git-crab-compat/issues/73). Budget at least one billable hour and verify removal of both the VM and firewall.

## Source history

The shared workload, exchange scripts and evaluator came from [GitCrab 70f92737](https://github.com/git-rust/git-crab/tree/70f927376ace56df691dcff37d963dc7d5f05890). The [#21](https://github.com/git-rust/git-crab-compat/issues/21) driver and workload profiles came from [3e2b4bb9](https://github.com/git-rust/git-crab/tree/3e2b4bb9bc7f46b4d8f757de4d997bf05c7e30bd/tests/compat/benchmark). Use the actual build and checkout identities for each result.
