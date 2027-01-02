# Physical catalog comparison before replay

This D02 diagnostic has three independent sources of evidence.

| Source | Measurement | Boundary |
| --- | --- | --- |
| Local Git objects | Pinned FOSS release, DDL digest, Rails file hashes and version markers, SQLx sources | Static history |
| Disposable PostgreSQL | Two separate databases, one loaded from CE DDL and one initialized by the candidate binary | Catalogs and actual SQLx history |
| Read-only checks | Selected query shapes, project sequence and issue relationships | No application replay or parity score |

## Reproduce

Use the [snapshot prerequisites](snapshot.md), including a short private `TMPDIR` outside
both checkouts. PostgreSQL needs the `btree_gist` and `pg_trgm` extensions. Supply an
approved local GitCrab binary built from the candidate revision. Keep its independent
build log and SHA-256. No Git objects or packages are fetched by the diagnostic.
The CE repository needs the blobs for `VERSION`, `db/structure.sql`, `db/migrate`,
`db/post_migrate`, `db/schema_migrations` and both Ruby models
`lib/gitlab/database/background_migration/{batched_migration,batched_job}.rb` at
`1d622aeef067af01274e9569ac3760c8c15c7e1d` (FOSS 19.6.2).
The local GitCrab object database must contain the selected migration tree.

```sh
python3 -B driver.py run compat.benchmark.test_schema --timeout 90
GITCRAB_SCHEMA_TEST=1 python3 -B tests/compat/benchmark/test_schema_pg.py -v
umask 077
out="$(mktemp -d "$TMPDIR/d02-XXXXXX")/report"
python3 -B tests/compat/benchmark/schema.py \
  --ce-source "$CE_CHECKOUT" --candidate "$CANDIDATE_SHA" \
  --binary "$FORGE_BIN" --binary-sha256 "$APPROVED_BINARY_SHA256" --out "$out"
```

The opt-in PostgreSQL tests introduce a missing column, enum and default drift, an orphan,
a repeated IID within one project, legitimate IID reuse across projects, a sequence reset and
a modified synthetic SQLx checksum. No service is contacted by the offline suite.

To check project ID allocation on local PostgreSQL 17, run just these controls
with room for the disposable database copies.

```sh
GITCRAB_SCHEMA_TEST=1 python3 -B tests/compat/benchmark/test_schema_pg.py -v \
  PostgreSQL.test_project_sequence_bounds_on_disposable_copies \
  PostgreSQL.test_serial_ownership_does_not_prove_the_default_or_occupancy \
  PostgreSQL.test_duplicate_and_null_api_ids_preserve_join_counts_and_high_water_mark \
  PostgreSQL.test_numeric_project_allocator_uuid_parent_and_independent_view
```

The allocation tests use synthetic tables with a bigint serial project ID or
a UUID primary key and bigint identity API ID. Each case takes two read-only
observations and issues one real default insert on a separate database
created from the frozen template. Compare the returned ID or SQLSTATE and
recheck the template's stored value, called flag and row count. Sequence
changes survive transaction rollback, so the insert runs only on the copy.

At the upper bound, an uncalled value can still be allocated. A free last
ID succeeds and an occupied one raises `23505`. Once consumed, the same
maximum raises `2200H`. The serial controls also replace, remove and redirect
the default while retaining ownership. A separate control damages two
API IDs without changing project counts, the maximum or UUID joins.

The baselines starting at 401 separate the numeric project ID allocator
from the repository UUID. A restricted role exercises the `forge_projects`
view before and after receiving table grants. The test rolls back a write with distinct
slug and title values. It then removes physical columns while keeping
the view, and finally removes the view to isolate each query dependency.

D02 and the D03 receiver select these histories by exact SQLx paths and
SHA-384 checksums. Migration 404 requires a persistent `public.application_settings`
table. Earlier histories reject that relation. The column fingerprint is the
SHA-256 of compact JSON containing the 607 `[name, type, nullable]` triples
from the pinned CE declaration, sorted by name. PostgreSQL supplies each
type through `format_type`. Defaults, constraints and indexes have separate
inventory entries. The check makes no claim about stored values or which
settings the application uses.

Migration 405 moves `project_id` in `badges`, `deploy_tokens`,
`pages_deployments` and `snippets` from UUID `projects.storage_id` to bigint
`projects.id`. Migration 406 makes the same change for `project_group_links`
and 407 for `integrations`.
D02 and D03 check the type, nullability and validated foreign key with
cascading deletion. Of these six tables, only `pages_deployments` and
`project_group_links` require a project. The PostgreSQL test checks that
405 changes exactly four column types and four foreign key definitions.
For 406 it checks the column position and type, the foreign key, the
`project_grants` view and the membership expiry and unshare functions.
For 407 it checks the column
type, the foreign key and the definitions of the four functions that select
integration settings or clear related deliveries, hook logs and command accounts.

Migration 408 requires both `issues.project_id` (bigint) and
`issues.project_storage_id` (UUID). D02 and D03 check the two individual
foreign keys and the composite reference to `projects(id, storage_id)`.
Each must be validated and cascade on deletion. Both tables must have a
primary key on `id`. A unique constraint alone fails the check.
Earlier baselines require the UUID in `issues.project_id` and reject
the extra storage column.
The PostgreSQL control pairs a valid ID with another project's UUID.
The integrity check must count one orphan even though both projects exist.
Reusing an issue IID across different projects remains valid.

The 409 profile requires the full history from 401 through 409.
`migrations/0409_feature_gates.sql` creates an empty `public.feature_gates`
table with a bigint primary key and a unique index on
`(feature_key, key, value)`. Schema checks do not establish that populated
gates transfer correctly or that GitLab CE can start on this database.

The 410 profile requires all ten migrations from 401 through 410, including
`0410_namespace_settings.sql`. D02 and D03 retain the 409 checks and verify
`pg_trgm` in `public` and the catalogs of `namespace_settings` and
`compliance_management_frameworks`. Creating an account can populate settings.

The 411 profile adds `0411_group_archived.sql` to the full 401–410 history.
D02 and D03 keep the 410 checks and verify the SHA-256 of PostgreSQL's
definition of `public.forge_group_archived(group_id bigint)` for each of
410 and 411. The only inventory change at 411 is this function, which now
reads ancestor archive flags from `namespace_settings`.

The 412 profile adds `0412_namespace_details.sql` and keeps the 411 archive
function. D02 and D03 require the CE 19.6.2 catalog for the physical
`public.namespace_details` table, including its nine columns, JSON object
check, primary key, cascading namespace foreign key and four indexes.
Earlier 401-based histories reject this table. The PostgreSQL test checks
the backfill for an existing account. This leaves preservation of edited
descriptions and metadata during exchange unverified.

The 413 profile adds `0413_project_namespaces.sql`. D02 and D03 verify the
16 changed catalog entries. These include the bigint `projects.project_namespace_id`
column, validated non-null check, unique index, cascading foreign key to
`namespaces.id` and updated triggers. Earlier profiles reject the new column.

D02 checks the native database for one namespace per project with the expected
parent, path, ancestry, name, visibility, description and route. Every namespace
must have details. Only users and groups must have settings. A fresh bootstrap
can have no projects, so the PostgreSQL test also upgrades a personal project
and a nested group project with the same slug. These controls do not establish
whether populated CE data survives an exchange.

The 414 profile adds `0414_features.sql` to the complete 401–413 history.
D02 and D03 verify all nine catalog entries for `public.features`. These
cover the table, four columns, the sequence owned by `features.id`, the
primary key constraint, its index and the unique index on `key`. Earlier
401-based profiles reject the table. D02 requires an empty table on both
fresh databases. Transfer of populated features remains unverified.

E8 refuses conversion if a CE project namespace has a settings row. The
transfer would drop it. E8 also rejects unsupported group settings. During
[group creation](https://gitlab.com/gitlab-org/gitlab-foss/-/blob/1d622aeef067af01274e9569ac3760c8c15c7e1d/app/services/groups/create_service.rb#L58-65),
CE can [set values](https://gitlab.com/gitlab-org/gitlab-foss/-/blob/1d622aeef067af01274e9569ac3760c8c15c7e1d/app/services/groups/create_service.rb#L184-199)
that differ from SQL defaults, including `jwt_ci_cd_job_token_enabled=true`
and `require_sha_for_merge=false`. A catalog match cannot establish that
these values survive transfer.

The background migration test uses small local tables by default. To run the same
control on the complete pinned CE DDL, with real Rails source markers and synthetic
rows, supply the local CE checkout. This requires space for an extra CE catalog.

```sh
GITCRAB_SCHEMA_TEST=1 GITCRAB_SCHEMA_CE_SOURCE="$CE_CHECKOUT" \
  python3 -B tests/compat/benchmark/test_schema_pg.py -v \
    PostgreSQL.test_background_jobs_and_rails_markers_on_a_frozen_copy
```

The fixture covers all six migration and four job states, two unknown status codes,
a missing ledger entry and unsuccessful jobs attached to terminal migrations.
It rejects a writable database, then reads the same frozen copy twice. Offline
controls also move a running job between parents while keeping both status
histograms fixed and test an orphan independently of the CE foreign key.

The driver verifies the exact CE DDL digest before loading it. A private Unix socket serves
one new cluster. The CE database loads `structure.sql` with deferred function body checks.
The candidate runs `create-user` with one synthetic identity in its own empty database.
The generated credential is discarded. After checkpointing the local bootstrap writes,
new sessions in both databases default to read-only. Catalog extraction and query preparation
use explicit read-only transactions. Teardown happens before any report is written.

## Interpret the private artifacts

* `ce.jsonl` and `rust.jsonl` contain rows keyed by kind, schema, relation and object.
  Compare columns, typmods, array dimensions, enum labels, domains, NULLs, defaults,
  identity, generated columns, indexes, constraints, FKs, partitions, sequence definitions,
  noninternal triggers, views, function signatures and definition hashes, extensions in
  user schemas, encoding and collations. Built-in namespaces and extension-owned relations
  and functions are excluded. Object order and ordinal column positions are distinct.
* `migrations.json` contains SQLx SHA-384 values from Git and the installed ledger.
  The Rails marker follows [the upstream version hash](https://gitlab.com/gitlab-org/gitlab-foss/-/blob/1d622aeef067af01274e9569ac3760c8c15c7e1d/lib/gitlab/database/schema_migrations/migrations.rb#L28).
  The corresponding Ruby source SHA-256 is separate. Empty Rails and background migration
  tables in a DDL-only database leave actual deployed migration state unknown.
* `background_models` in the same file binds the two reviewed state maps to their
  model hashes. In `ce_ddl_background`, `unfinished` follows
  [BatchedMigration.unfinished](https://gitlab.com/gitlab-org/gitlab-foss/-/blob/1d622aeef067af01274e9569ac3760c8c15c7e1d/lib/gitlab/database/background_migration/batched_migration.rb#L38).
  Only finished (3) and finalized (6) are excluded. Paused, active (including holds),
  failed, finalizing and unknown codes all count. A failed
  [job](https://gitlab.com/gitlab-org/gitlab-foss/-/blob/1d622aeef067af01274e9569ac3760c8c15c7e1d/lib/gitlab/database/background_migration/batched_job.rb#L46)
  has code 2, which is unknown for the parent. Inspect `terminal_unsettled_jobs`
  and `orphan_jobs` even if `unfinished` is zero. The diagnostic flags every
  nonsucceeded job under either terminal state for review.
* The read-only query checks ledger versions and `queued_migration_version`
  against the static version markers in one snapshot. A known queue version missing
  from the ledger raises a risk. Unspecified and out-of-source versions remain
  separate unresolved counts because old versions can be absent from this checkout.
  Matching markers establish version membership only. The report retains aggregate
  counts without job arguments, metrics, class names or row IDs.
* `comparison.json` lists object paths and changed fields. A matching table projection
  covers table metadata only. Columns, indexes, triggers and constraints have independent
  entries. Each mapping uses physical `column` rows for type and nullability.
  Missing columns have null type and nullability. A nullable column has a
  concrete type and `nullable=true`. View aliases have their own `view_column`
  rows. View facts include `security_invoker` and PostgreSQL's write mask
  without triggers (28 for insert, update and delete). Even identical field
  mappings remain unverified until tested with populated copies.
* `read_only_prepare` records SQLSTATE or successful PostgreSQL preparation for each
  statement in `sql_shapes`. B checks candidate assumptions on CE, C checks CE assumptions
  on GitCrab. Shared probes serve as controls. No prepared statement is executed.
  Pinned SQLx histories through 400 use `projects.id` for internal UUIDs,
  `projects.api_id` for allocation and `projects.name` for the slug. For
  complete histories starting at 401 and ending at 403–414, B probes
  the internal aliases in `forge_projects`. The physical `projects.id`
  allocates bigint IDs. C reads `projects.id`, `projects.path` and
  `issues.author_id` directly. A prepared query leaves the correctness of
  stored paths, display names and author pairs unverified.
* `integrity` distinguishes project-local IID collisions from valid reuse across projects.
  `null_ids` counts rows missing the inspected project key. `duplicate_ids` counts
  distinct repeated non-null keys. The preflight requires read-only sessions on
  frozen stores. It checks the identity dependency or the direct serial default
  without calling `nextval`. It supports bigint keys with unit increments,
  cache size one and no cycling. Missing ownership, a different default,
  unsupported policy or exhaustion leaves `next` and `occupied` null and raises
  a risk. A predicted ID at or below the maximum always flags lag. `occupied`
  distinguishes a collision from an available gap. This estimate covers the
  allocator only. Other constraints or triggers may still reject an insert.
  Empty tables supply no evidence of preserved data.

Exit 0 indicates successful collection without detected SQLx, background or data-integrity errors.
Structural differences and query preparation failures remain in the report. An incomplete
command fails. The diagnostic has no API, UI, DB Swap or performance verdict. Rails execution,
real background migration state, populated native copies, validated translators and application
readback remain separate tasks.

Use the [D02 impact controls](schema_impact.md) to reproduce six classes of mismatch
on a disposable schema and replay the evidence without PostgreSQL.
