# E8 preflight before converted replay

D05 checks whether a candidate can reach checkpoint inspection with the reviewed
E8 drivers. It leaves all six execution records at `not_run`, including direct B
and C, migration diagnostics, both conversions and the converted replay.

## Which revision is checked?

Run from the prepared companion checkout. The candidate commit in
`benchmark/server` must pin this companion HEAD under `tools/ce`. The
preflight checks each reviewed file against its SHA-256,
its companion Git blob under `benchmark/tools/e8/` and its local bytes.
The importer must advertise both `--preflight` and `--preserve-source-ids`.

The [schema gate](../../../tools/e8/reverse/schema.sh) accepts complete
prefixes ending at 284–311 or 315–320. It also checks the exact server
migration trees at 387, 395, 399, 400 and 403–415. Version 388 is rejected.
The historic inventory from
`3e2b4bb9` describes a different migration at 388 and omits 384–387.
Its offline checks cover that inventory only. The synthetic D05 projection
stops before starting PostgreSQL for a candidate that needs the extended
state checks. Those checks require the complete E8 checkpoint.

The 403 baseline has exactly three SQLx rows for `0401_schema.sql`,
`0402_integrity.sql` and `0403_defaults.sql`. The 404 tree also requires
`0404_application_settings.sql`. The 405 tree adds `0405_project_references.sql`,
which links badges, deploy tokens, Pages deployments and snippets to
`projects.id` through numeric keys. The 406 tree adds `0406_project_group_links.sql`.
Its `project_group_links.project_id` is a non-null bigint that references
`projects.id` with cascading deletion. The reverse check still requires an
empty `project_group_links` table. The 407 tree adds
`0407_integration_project_id.sql`. Project integrations now reference
`projects.id` through a nullable bigint with cascading deletion.
Group integrations keep a null `project_id`. Migration
`0408_issue_projects.sql` moves the UUID from `issues.project_id` to
`issues.project_storage_id` and makes `issues.project_id` a bigint.
A composite foreign key requires both values to identify the same project.

D05 checks all file names and SHA-384 digests against the reviewed sources
for each tree. A candidate at 407 requires all seven applied rows. A candidate
at 408 requires all eight, even when the first seven match 407. The 409
profile requires all nine, including `0409_feature_gates.sql`. The 410
profile adds `0410_namespace_settings.sql` and requires all ten rows.
The 411 profile requires eleven rows. Its migration `0411_group_archived.sql`
makes `forge_group_archived` read the archive flags for the group and its
ancestors from `namespace_settings`. D05 checks the migration file and its
applied checksum. The [E8 restore check](../../../tools/e8/application-settings.sql)
also verifies the installed function definition. The 412 profile adds
`0412_namespace_details.sql` and requires all twelve checksums. The 413
profile adds `0413_project_namespaces.sql` and requires all thirteen.
The 414 profile adds `0414_features.sql` and requires all fourteen.
The 415 profile adds `0415_issue_namespaces.sql` and requires all fifteen.

Versions 401 and 402 are incomplete. A mixed history containing older
rows, an unknown migration or a coordinated change to the SQL and its
applied digest fails the check. These trees retain the content checks
from 400, including the refusal of a non-null
`namespaces.default_branch_name`. At 404–415 the native check also requires
an empty `application_settings` table. At 409–415, `feature_gates` must
also be empty. From 414 a single row in `features` blocks replay even when
`feature_gates` is empty. On a fresh GitCrab installation at 403–413,
the presence of `public.features` conflicts with the recorded version.
This earlier-version check does not apply to CE or converted copies.

From 410, GitCrab copies five fields from `namespaces` to `namespace_settings`
on insert and propagates changes to those fields in one direction. D05
checks both tables. Each user or group needs exactly one settings row with
finite timestamps. All other columns except the namespace ID must match
the [E8 defaults](../../../tools/e8/namespace-settings.sql). Any framework,
non-default value or missing or orphaned row blocks the native check.
The full E8 fixture still needs four users and one group. A passing
preflight provides no evidence of CE startup.

From 412 the fresh native check also requires one `namespace_details` row per
namespace. Creation and update times must be finite. Creation and scheduled
deletion times must match `namespaces.created_at` and
`namespaces.deletion_marked_at`. User and group descriptions must be null.
A creator, cached HTML, a Markdown version or nonempty state metadata blocks replay.

From 413 each project needs its own namespace, a matching details row and
no settings row. Its namespace must retain default settings and have no
scheduled deletion. The parent must be the user or group identified by
`projects.namespace_id` and `owner`. The route, path, traversal, title and
visibility must agree with the project. Its description must match both
namespace rows, preserving the difference between null and empty text.
At 415 each project issue must reference the same project by numeric ID
and storage UUID. Its `namespace_id` must match that project's
`project_namespace_id`. A fresh 403–414 installation must not have
`issues.namespace_id`. This check does not cover group issues.

All these baseline trees store the numeric project ID in `projects.id`,
the slug in `path`, the optional title in `name` and the repository UUID
in `storage_id`. Through 407, `issues.project_id` stores the UUID directly.
On 408–415, `forge_issues.project_id` exposes the UUID for existing import receipts.
`issues.author_id` is a bigint. A different 403 tree with UUID project IDs
fails the source check even if its applied checksums match its own files.

## Local check

Follow the [D02 setup](schema.md) and keep its private report directory. Use
the same full candidate revision, independently approved executable and SHA-256.
The diagnostic compares both migration inventories with fresh Git reads and
recomputes the SQLx results from the applied rows. Only pass trusted build
outputs. Checking a digest cannot establish which source produced a binary.

```sh
python3 -B driver.py run compat.benchmark.test_conversion --timeout 90
python3 -B tests/compat/benchmark/conversion.py \
  --candidate "$CANDIDATE_SHA" --ce-source "$CE_CHECKOUT" \
  --binary "$FORGE_BIN" --binary-sha256 "$APPROVED_BINARY_SHA256" \
  --d02 "$D02_DIRECTORY" --native
```

The check needs local Git objects, Python 3.12, Bash and awk. It reads no
deployment settings. Without `--native` the only command it runs from the
candidate executable is `import-ci-history --help`. The optional native probe
requires the [snapshot prerequisites](snapshot.md), including a short private
scratch directory with at least 900 MiB free. It owns a new Unix-socket-only
PostgreSQL cluster, runs `create-user` with a synthetic identity, discards the
generated credential, inspects the catalog in read-only sessions and tears
down the cluster. There is no DSN option.

The command prints JSON. Exit 1 means a known prerequisite failed. Exit 2
indicates invalid inputs, an unreviewed E8 driver or a lab error. Exit 0
still requires the populated checkpoint, proof of its provenance and the
complete converter checks. No exit code establishes compatibility.

## Historical controls through 383

At GitCrab `081422cca658d93bf91da1ad61c395ce94e3cf08` and FOSS 19.6.2
`1d622aeef067af01274e9569ac3760c8c15c7e1d` the expected controls are

- The [reverse gate](../../../tools/e8/reverse/schema.sh) accepts complete
  source prefixes ending at 311, 315 and 320. Versions 312–314 have no SQL
  files. Migration 321 creates `project_daily_fetches` beyond this gate.
  The candidate ends at 383. An empty table cannot expand driver support.
  The boundary probes only enumerate source versions. They never alter
  files or applied records.
- The fresh native control checks the complete applied history against
  SQLx file digests, including failed and unexpected rows. It checks the
  reviewed empty-data predicates through 320, counts the table introduced
  at 321 and checks four necessary counts from the fixture profile. A fresh
  synthetic user cannot provide the four-project round A or its wiki identity.
- The [forward driver](../../../tools/e8/forward.sh) requires the maximum
  installed Rails version to be `20261112221109` in a read-only CE checkpoint.
  A matching source marker and an available CI importer only cover static
  prerequisites. Installed migrations, access, four fixture projects,
  storage and manifest identity remain unverified.
- The [paired runner](../../../tools/e8/paired.sh) currently expects two
  particular direct startup failures. This preflight does not consult direct
  outcomes. It invokes only the reviewed reverse schema functions and checks
  the importer independently, even after a reverse refusal.

A new E8 driver requires reviewing the source guards, table predicates and
boundary tests before updating their digests. Standalone forward conversion
can require separate investigation even when the paired gate refuses the
candidate. Data reconciliation and converted replay need verified clones
and distinct evidence for each direction.

Use the [reverse inventory](reverse_inventory.md) to trace the reviewed historical migrations after 320 to their native D02 catalog keys.

[Reconcile both directions](conversion_readiness.md) offline with the retained
native preflight, synthetic controls and D02 receipts before preparing a clone.

## Check the target of each converted replay

Use the [stage report](conversion_stages.md) with the resumed E8
`results/final.json`. A converter may assign new global IDs. Compare the
IDs on each destination immediately before inherited writes with that
destination's round B state. The [resume driver](../../../tools/e8/resume.sh)
records the target reads in `exchange.<direction>.proof`.

The four project IDs must stay distinct and stable. The personal namespace
and group pending deletion must also retain their two distinct IDs.
Check that the observed marker still belongs to the UI project and keeps
its target ID and IID. The work item IID, marker IID and reserved deleted
IID come from round A. Preserve all three across the transfer.

A matching origin alone cannot confirm this binding. Missing, malformed
or changed IDs yield `converted_round_b.status=unconfirmed_target` and
stage exit 1. Migration and converter diagnostics remain available.
The joined report rejects a claimed recovery interval for this replay.
These checks establish consistency between retained observations. They
cannot authenticate the capture or establish CE compatibility.

```sh
python3 -B driver.py run compat.benchmark.test_conversion_stages --timeout 90
python3 -B driver.py run compat.benchmark.test_joined_conversion --timeout 120
```

## Check imported CI history against the original round

After a fresh forward import on a [verified private copy](conversion_stages.md#check-a-private-round-a-clone-before-conversion),
retain the original round A receipt and the separate working directory
from [the forward driver](../../../tools/e8/forward.sh). Keep these outside
the checkout. No credentials, trace text or raw SQL rows belong in a PR.

Capture the following digest independently while the output is quiescent.
The existing CI checksum list omits the preflight, first import, retry and
latest target SQL readback. The order and basenames here matter.

```bash
set -euo pipefail
CI_SHA256=$(
  cd "$E8_OUTPUT/ci" || exit 1
  sha256sum SHA256SUMS preflight first retry target | sha256sum | cut -d' ' -f1
)
```

With the retained digest, use the same source, binary, driver and attempt
pins as for the original copy. Point `--forward` at its separate output root.

```bash
python3 -B tests/compat/benchmark/conversion_ci_links.py \
  --source "$SOURCE_SHA" --binary "$BINARY_SHA256" --driver "$DRIVER_SHA" \
  --attempt "$ATTEMPT_ID" --e8 "$ROUND_A_INPUT" "$ROUND_A_SHA256" \
  --checkpoint "$CHECKPOINT_COPY" --forward "$E8_OUTPUT" --ci-sha256 "$CI_SHA256"
python3 -B driver.py run compat.benchmark.test_conversion_ci_links --timeout 90
```

The reader rechecks the copy and matches its SQL dump digest, project,
owner, marker and [CI pipeline export](https://github.com/git-rust/git-crab/blob/70f927376ace56df691dcff37d963dc7d5f05890/scripts/export-project-ci-history.sql)
to the input used by [the CI driver](../../../tools/e8/forward-ci.sh).
It reconstructs the [staged rows](../../../examples/e8_ci.rs). Each live
trace must match its project, partition, pipeline, job, size and API digest.
For the [Sidekiq snapshot](../../../tools/e8/forward-queues.sh), keep all
six files in `ci/queues` and the original `ci/queue.json`. Each file must fit
within 512 KiB. The reader compares the retry and schedule streams with
the raw Redis records, including their order, due times and
[fence digests](../../../tools/e8/fence.sh). The fence records a count for
ready jobs. Their payloads depend on the separate CI receipt. Only idle
authorization pollers can be ready. Mail retries must remain held. A worker
ID cannot recur across these queues.

Each pending trace must have exactly one archive worker. Grant refreshes
must name an exported user. Pipeline previews must match the same project,
actor, commit and ref in the [round A inputs](../../../tools/e8/ci-preview.jq).
Report and job authorization workers must reference exported pipelines
and projects. The reader recomputes the counts by disposition and rejects
unrecognized workers. The `ci_queues` result contains counts and
`execution_verified=false`. No worker runs during verification. A recognized
cleanup or maintenance class does not prove its effect on the target.

The first import must create 22 pipelines. Its retry must match each
original pair of job IDs under the same pipeline. The SQL result in
`ci/target` must reproduce all 44 job links, pipeline IIDs, commit IDs,
trace digests and 22 archive digests. Check the original ZIPs, trace files,
applicable retention codes and all 22 skipped Workhorse indexes retained in
`ci/metadata`. Swapping two pipelines' job maps fails even if the counts,
individual IDs and recomputed receipt digests agree.

Exit 0 confirms these retained observations. Exit 2 rejects incomplete or
inconsistent evidence. The reader does not access a database, run the
importer, verify a live API or prove the origin of a capture. It gives no
credit for either conversion, direct startup, queue execution or CE parity.
