# Nine opt-in timing programs

[GitCrab’s registry at 19d3158](https://github.com/git-rust/git-crab/blob/19d3158e10b654b193d9730620d992fafbebbfe1/tests/scenarios.tsv)
lists each of these programs once as `manual`, `external`, expected count 1.
Keep the server ID as the proposed companion ID for [#90](https://github.com/git-rust/git-crab-compat/issues/90).
There is no new registration or performance result here.

From a prepared `benchmark/` checkout, run `python3 -B -m unittest test_manual_timing`.
It reads the linked server registry, checks all nine help screens and exercises the
report with synthetic schema inputs. It starts no services or measurements.

## Commands and dependencies

The server command is `python3 -B tests/<ID>.py` followed by the registered arguments.
Replace the dot in a qualified ID with a slash. For example, the help command for
`compat.source_load` is `python3 -B tests/compat/source_load.py --help`.
The last column lists direct imports from the server. Remaining imports are Python
standard library modules. Numeric option values show defaults.

| Server ID | Registered arguments | Additional options | Server imports |
| --- | --- | --- | --- |
| `ci_performance` | `--base <base> --label <label> --output <output>` | `--samples 40 --warmup 8` | `performance smoke` |
| `compat.ce_web_performance` | `--binary <binary> --ce <ce> --fixture <fixture> --assets <assets> --asset <asset> --output <output>` | `--samples 40 --profile <dev/release>` | `ce_web_gateway` |
| `compat.source_load` | `--upstream <upstream>` | `--base <base> --label <label> --fixture-only --clones 20` | `run` |
| `git_load` | `--base <base> --label <label> --round <round>` | `--mib 32 --refs 96 --clones 24 --pushes 32 --push-kib 64 --project-id <id>` | `smoke` |
| `mr_performance` | `--base <base> --label <label> --output <output>` | `--samples 12 --warmup 2 --poll-ms 75` | `performance smoke` |
| `package_performance` | `--base <base> --label <label> --output <output>` | `--bytes 262144 --samples 24 --workers 1 4` | `performance` |
| `performance` | `--label <label>` | `--samples 80 --warmup 12 --clones 12 --base <base>` | `smoke` |
| `pipeline_performance` | `--base <base> --label <label> --output <output>` | `--warmup 2 --samples 7 --poll-ms 200` | `performance smoke` |
| `wiki_performance` | `--base <base> --label <label> --output <output>` | `--samples 12 --warmup 2` | `performance smoke` |

Only disposable environments with synthetic data are suitable for actual workloads.
Remote runs using `--base` require `BENCH_USER` and `BENCH_TOKEN` except for the
package case, which uses only `BENCH_TOKEN`. Git operations need Git. The pipeline
also needs the Runner executable in `GITLAB_RUNNER`. The source fixture requires
local Git objects for CE `1d622aeef067af01274e9569ac3760c8c15c7e1d`.

## Reading the JSON

The snippets below are invented, partial JSON examples for field names and units.
Zeroes are placeholders. A distribution includes `n`, `p50_ms` and `p95_ms`
unless other fields are specified. The five importers of `performance` share its
API client and distribution helpers.

### ci_performance

The output file records four branches, four pipelines and 64 pending jobs.
`results` has `jobs_50`, `latest` and `job` at both `_c1` and `_c4`.
Each distribution adds request rate and the full `samples_ms` array.

`{"results":{"jobs_50_c1":{"n":1,"p50_ms":0,"p95_ms":0,"requests_per_sec":0,"samples_ms":[0]}}}`

### compat.ce_web_performance

The gateway binary, loopback CE configuration, paired fixture, assets directory and
fingerprinted CSS path are separate inputs. The output file stores body digests,
raw samples and summaries for `commits-json` and `compiled-css` on `ce` and `gateway`.
Each side has four warmups. Summaries on stdout give p50 and p95 for `headers_ms`,
`body_ms` (start through body completion) and `wire_body_bytes`.

`{"benchmarks":{"compiled-css":{"summary":{"gateway":{"wire_body_bytes":{"p50":0,"p95":0}}}}}}`

### compat.source_load

`tests/compat/run.py` supplies `PIN` and `smoke`. With `--fixture-only`, stdout
contains fixture metadata for 8,193 commits and 64 heads. Otherwise both `--base`
(loopback) and `--label` are required. Stdout adds atomic push seconds and
`clone_c1` sample latencies, percentiles, pack sizes and one warmup. The first clone
undergoes a strict integrity check.

`{"atomic_initial_push_s":0,"clone_c1":{"warmup":1,"samples_ms":[0],"p50_ms":0,"p95_ms":0,"pack_bytes":[0]}}`

### git_load

Use a positive round and a push count divisible by four. A project ID reuses a
seeded project. Stdout reports `clone_c1`, `clone_c4`, `push_c1` and `push_c4`.
Each includes attempts, completions, errors, p50/p95 milliseconds, wall seconds
and operations per second. Clone rows include `error_types` and pushes verify final refs.

`{"measurements":{"push_c4":{"attempted":4,"completed":4,"errors":0,"p50_ms":0,"p95_ms":0,"wall_s":0,"operations_s":0,"verified_final_refs":4}}}`

### mr_performance

The output file stores samples and distributions for `push_ms`, `push_to_visible_ms`,
`merge_to_visible_ms` and `round_trip_ms`. The last ends when the merge becomes
visible. Git verifies the final target ref. Stdout prints the distributions.

`{"distribution":{"merge_to_visible_ms":{"n":1,"p50_ms":0,"p95_ms":0}}}`

### package_performance

The output file groups PUT and GET by worker count. Each distribution adds
`samples_ms`, `elapsed_s` and `mib_per_second`. The file inventory, checksum and
returned bytes are verified. Warmups count towards the 100-file limit.

`{"results":{"4":{"GET":{"n":1,"p50_ms":0,"p95_ms":0,"samples_ms":[0],"elapsed_s":0,"mib_per_second":0}}}}`

### performance

Without `--base` this uses a local candidate binary and PostgreSQL tools. Stdout
includes `build`, workload, Git and host metadata, `server_binary_sha256` (null with
`--base`) and nine distributions. HTTP keys are `branch_c1`, `branch_c4`,
`branches_c1`, `branches_c4`, `commit_c1`, `commit_c4`, `history_c1` and `history_c4`.
These include `requests_per_sec`. The ninth, `clone_c1`, measures serial Git clones.

`{"build":"forge","measurements":{"branch_c1":{"n":80,"p50_ms":0,"p95_ms":0,"requests_per_sec":0},"clone_c1":{"n":12,"p50_ms":0,"p95_ms":0}}}`

### pipeline_performance

The output file contains raw `samples` and `summary` distributions for `submit_ms`
and `submit_to_success_ms`. Job commit identities, artifact bytes and the consumer
trace are checked outside the success interval.

`{"summary":{"submit_to_success_ms":{"n":1,"p50_ms":0,"p95_ms":0}}}`

### wiki_performance

The output file records samples and distributions for `api_edit_ms`, `git_fetch_ms`,
`edit_and_fetch_ms` and `immutable_read_ms`. Git content and the versioned API read
must match the edit. Stdout prints the distributions.

`{"distribution":{"immutable_read_ms":{"n":1,"p50_ms":0,"p95_ms":0}}}`

## Replacement report

[The server report](https://github.com/git-rust/git-crab/blob/19d3158e10b654b193d9730620d992fafbebbfe1/tests/compat/replacement_report.py#L154-L168)
records criterion `E07.02.02-01` as `skipped` with null evidence separately for
`ce` and `forge` by default. No performance file is created. With `--performance`
the report calls `tests/performance.py` and expects the matching build label,
all nine keys, 80 samples per HTTP key, 12 for clones, nonnegative numeric
p50 and p95, and the candidate binary digest for Forge. A missing result in
that mode fails the check. Keep that consumer coordinated with any future move.
