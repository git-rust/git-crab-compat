#!/usr/bin/env bash
# Run the real driver only as far as the first lab prerequisite.
set -euo pipefail
umask 077
driver=$PWD/tools/e8
root=$(mktemp -d /tmp/e8-paired-schema.XXXXXXXX)
trap 'rm -rf -- "$root"' EXIT
export E8_LAB=$root/lab
mkdir -p "$root/driver/benchmark" "$E8_LAB/a/results" "$E8_LAB/checkpoint"
cd "$root/driver/benchmark"
mkdir -p tools/e8/reverse "$root/candidate/migrations"
ln -s "$root/candidate" server
ln -s server/migrations migrations
cp "$driver"/reverse/{schema,early-state,late-state}.sh tools/e8/reverse/
cp "$driver/exchange.sh" tools/e8/
echo 'exit 42' > tools/e8/require-ce.sh

# 312 through 314 have no SQLx files. The next unsupported migration adds daily fetch counts.
source tools/e8/reverse/schema.sh
for version in 312 313 314 321 {383..386} {388..394} {396..398} 401 402 416; do
    if check_schema_version "$version" 2>error; then exit 1; fi
    grep -Fxq "Unsupported SQLx migration $version" error
    grep -Fq '284-311 or 315-320' error
done
# The driver and the restored ledger can lose the same file. Check the
# known migration sequence separately from the supported replay boundary.
printf '%s\n' "$driver"/../../migrations/*.sql | awk -F/ '{print $NF+0}' >versions
latest=$(tail -n1 versions)
# Model a restored ledger that agrees with the checkout even after a substitution.
check_pinned_history() (
    local version=$1 count=$2 file=$3
    local rows
    source_sql() { cat <<<"$rows"; }
    rows=$(LC_ALL=C sha384sum migrations/*.sql | awk -F '[ /]+' '{print $3+0, $1}')
    [[ $(check_sqlx_history migrations "$version") -eq $count ]]
    if [[ $version == 40[3-9] || $version == 41[0-5] ]]; then
        local good=$rows change
        for change in '1s/^401 /400 /' '2d' '2s/ .*/ /' '2s/ .*/ wrong/' '3p'; do
            rows=$(sed "$change" <<<"$good")
            if check_sqlx_history migrations "$version" 2>error; then exit 1; fi
            grep -Fq 'history does not match' error
        done
        rows=$good
        [[ $(check_sqlx_history migrations "$version") -eq $count ]]
    fi
    printf '\n' >>"$file"
    rows=$(LC_ALL=C sha384sum migrations/*.sql | awk -F '[ /]+' '{print $3+0, $1}')
    if check_sqlx_history migrations "$version" 2>error; then exit 1; fi
    grep -Fxq "Unexpected SQLx $version checksums" error
)

# Use tree IDs for candidate histories and a separate commit for the driver.
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_OBJECT_DIRECTORY GIT_ALTERNATE_OBJECT_DIRECTORIES GIT_COMMON_DIR
git -C server init -q --object-format=sha1
if [[ $latest == 40[3-9] || $latest == 41[0-5] ]]; then
    check_sqlx_prefix "$latest" <versions
    reject_prefixes() {
        local version=$1 expected=$2 sequence
        shift 2
        for sequence in "$@"; do
            if check_sqlx_prefix "$version" < <(tr ' ' '\n' <<<"$sequence") 2>error; then
                echo "Accepted invalid baseline sequence $sequence" >&2
                exit 1
            fi
            grep -Fxq "Expected SQLx migrations $expected." error
        done
    }
    reject_prefixes 403 '401, 402, 403' \
        '400' '401 402' '401 403' '402 401 403' '401 401 403' '400 401 402 403' '401 402 403 404'
    reject_prefixes 404 '401, 402, 403, 404' \
        '401 402 403' '401 402 404' '401 402 404 403' '401 402 403 404 404'
    reject_prefixes 405 '401, 402, 403, 404, 405' \
        '401 402 403 404' '401 402 403 405' '401 402 403 405 404' '401 402 403 404 405 405'
    reject_prefixes 406 '401, 402, 403, 404, 405, 406' \
        '401 402 403 404 405' '401 402 403 404 406' '401 402 403 404 406 405' '401 402 403 404 405 406 406'
    reject_prefixes 407 '401, 402, 403, 404, 405, 406, 407' \
        '401 402 403 404 405 406' '401 402 403 404 405 407' '401 402 403 404 405 407 406' '401 402 403 404 405 406 407 407'
    reject_prefixes 408 '401, 402, 403, 404, 405, 406, 407, 408' \
        '401 402 403 404 405 406 407' '401 402 403 404 405 406 408' \
        '401 402 403 404 405 406 408 407' '401 402 403 404 405 406 407 408 408'
    reject_prefixes 409 '401, 402, 403, 404, 405, 406, 407, 408, 409' \
        '401 402 403 404 405 406 407 408' '401 402 403 404 405 406 407 409' \
        '401 402 403 404 405 406 407 409 408' '401 402 403 404 405 406 407 408 409 409'
    reject_prefixes 410 '401, 402, 403, 404, 405, 406, 407, 408, 409, 410' \
        '401 402 403 404 405 406 407 408 409' '401 402 403 404 405 406 407 408 410' \
        '401 402 403 404 405 406 407 408 410 409' '401 402 403 404 405 406 407 408 409 410 410'
    reject_prefixes 411 '401, 402, 403, 404, 405, 406, 407, 408, 409, 410, 411' \
        '401 402 403 404 405 406 407 408 409 410' '401 402 403 404 405 406 407 408 409 411' \
        '401 402 403 404 405 406 407 408 409 411 410' '401 402 403 404 405 406 407 408 409 410 411 411'
    reject_prefixes 415 '401, 402, 403, 404, 405, 406, 407, 408, 409, 410, 411, 412, 413, 414, 415' \
        '401 402 403 404 405 406 407 408 409 410 411 412 413 414' '401 402 403 404 405 406 407 408 409 410 411 412 413 415' \
        '401 402 403 404 405 406 407 408 409 410 411 412 413 415 414' '401 402 403 404 405 406 407 408 409 410 411 412 413 414 415 415'
    reject_prefixes 414 '401, 402, 403, 404, 405, 406, 407, 408, 409, 410, 411, 412, 413, 414' \
        '401 402 403 404 405 406 407 408 409 410 411 412 413' '401 402 403 404 405 406 407 408 409 410 411 412 414' \
        '401 402 403 404 405 406 407 408 409 410 411 412 414 413' '401 402 403 404 405 406 407 408 409 410 411 412 413 414 414'
    reject_prefixes 413 '401, 402, 403, 404, 405, 406, 407, 408, 409, 410, 411, 412, 413' \
        '401 402 403 404 405 406 407 408 409 410 411 412' '401 402 403 404 405 406 407 408 409 410 411 413' \
        '401 402 403 404 405 406 407 408 409 410 411 413 412' '401 402 403 404 405 406 407 408 409 410 411 412 413 413'
    reject_prefixes 412 '401, 402, 403, 404, 405, 406, 407, 408, 409, 410, 411, 412' \
        '401 402 403 404 405 406 407 408 409 410 411' '401 402 403 404 405 406 407 408 409 410 412' \
        '401 402 403 404 405 406 407 408 409 410 412 411' '401 402 403 404 405 406 407 408 409 410 411 412 412'
    cp "$driver"/../../migrations/*.sql migrations/
    git -C server add migrations
    pinned=$(git -C server write-tree)
    check_candidate_schema "$pinned" --require-local
    # Exercise build/receipt mismatches with two revisions of the same schema.
    touch server/README
    git -C server add README
    older=$(git -C server write-tree)
    current=$pinned
    supported=("$pinned" "$older")
    case $latest in
        403) check_pinned_history 403 3 migrations/0402_integrity.sql ;;
        404) check_pinned_history 404 4 migrations/0404_application_settings.sql ;;
        405) check_pinned_history 405 5 migrations/0405_project_references.sql ;;
        406) check_pinned_history 406 6 migrations/0406_project_group_links.sql ;;
        407) check_pinned_history 407 7 migrations/0407_integration_project_id.sql ;;
        408) check_pinned_history 408 8 migrations/0408_issue_projects.sql ;;
        409) check_pinned_history 409 9 migrations/0409_feature_gates.sql ;;
        410) check_pinned_history 410 10 migrations/0410_namespace_settings.sql ;;
        411) check_pinned_history 411 11 migrations/0411_group_archived.sql ;;
        415) check_pinned_history 415 15 migrations/0415_issue_namespaces.sql ;;
        414) check_pinned_history 414 14 migrations/0414_features.sql ;;
        413) check_pinned_history 413 13 migrations/0413_project_namespaces.sql ;;
        412) check_pinned_history 412 12 migrations/0412_namespace_details.sql ;;
    esac
    git -C server add migrations
    altered=$(git -C server write-tree)
    git -C server restore --source="$pinned" --staged --worktree -- migrations
    mv migrations/0402_integrity.sql migrations/0402_other.sql
    git -C server add migrations
    renamed=$(git -C server write-tree)
    git -C server restore --source="$pinned" --staged --worktree -- migrations
    touch migrations/0400_group_default_branch.sql
    git -C server add migrations
    mixed=$(git -C server write-tree)
    git -C server restore --source="$pinned" --staged --worktree -- migrations
    touch migrations/0416_future.sql
    git -C server add migrations
    future=$(git -C server write-tree)
    git -C server restore --source="$pinned" --staged --worktree -- migrations
    invalid=("$altered" "$renamed" "$mixed" "$future")
    bad_tree="Unexpected SQLx $latest migration tree"
    reasons=("$bad_tree" "$bad_tree" "$bad_tree" 'Unsupported SQLx migration 416')
else
[[ $latest == 399 || $latest == 400 ]]
sed '${ /^400$/d; }' versions >complete
[[ $(wc -l <complete) -eq 347 ]]
check_sqlx_prefix 399 <complete
for change in '/^321$/d' '/^363$/d' 's/^328$/329/' 's/^374$/375/' 's/^386$/385/' '/^387$/d' \
    '/^388$/d' '/^392$/d' 's/^394$/393/' '/^394$/d' '/^395$/d' '/^396$/d' '/^397$/d' '/^398$/d' '/^399$/d'; do
    sed "$change" complete >incomplete
    if check_sqlx_prefix 399 <incomplete 2>error; then
        echo "Accepted an incomplete or substituted SQLx history ($change)" >&2
        exit 1
    fi
done
if [[ $latest == 400 ]]; then
    [[ $(wc -l <versions) -eq 348 ]]
    check_sqlx_prefix 400 <versions
    awk '$1==399 {next} {print} $1==400 {print 399}' versions >reordered
    if check_sqlx_prefix 400 <reordered 2>error; then exit 1; fi
    grep -Fxq 'Expected SQLx migration 399, found 400.' error
    if check_sqlx_prefix 400 <complete 2>error; then exit 1; fi
    if check_sqlx_prefix 399 <versions 2>error; then exit 1; fi
fi
# Keep every migration and both subsequences in order but move 315 before 311.
awk '$1==311 {next} {print} $1==315 {print 311}' complete >reordered
if check_sqlx_prefix "$(tail -n1 complete)" <reordered 2>error; then
    echo 'Accepted SQLx migration 315 before 311' >&2
    exit 1
fi
grep -Fxq 'Expected 285 migrations through 311, found 284.' error
if check_schema_version '' 2>error; then exit 1; fi
grep -Fxq 'No valid SQLx migration version found.' error

for file in "$driver"/../../migrations/*.sql; do
    name=${file##*/}
    if (( 10#${name%%_*} <= 387 )); then cp "$file" migrations/; fi
done
git -C server add migrations
pinned=$(git -C server write-tree)
check_candidate_schema "$pinned" --require-local
check_pinned_history 387 336 migrations/0387_project_shared_runners.sql
git -C server add migrations
if check_candidate_schema "$(git -C server write-tree)" --require-local 2>error; then exit 1; fi
grep -Fxq 'Unexpected SQLx 387 migration tree' error
touch migrations/0388_future.sql
git -C server add migrations
if check_candidate_schema "$(git -C server write-tree)" --require-local 2>error; then exit 1; fi
grep -Fxq 'Unsupported SQLx migration 388' error
git -C server rm -q -rf -- migrations
mkdir server/migrations
# Mirror the real filenames up to 320, initially omitting just 315.
for file in "$driver"/../../migrations/[0-9][0-9][0-9][0-9]_*.sql; do
    name=${file##*/}
    if (( 10#${name%%_*} <= 320 )) && [[ $name != 0315_* ]]; then
        : > "migrations/$name"
    fi
done
# The original 320 tree also lacked 311 and 316-319.
git -C server add migrations ':!migrations/031[1-9]_*'
legacy=$(git -C server write-tree)
if check_candidate_schema "$legacy" --require-local 2>error; then exit 1; fi
grep -Fxq 'Expected 285 migrations through 311, found 284.' error
grep -Fxq 'Expected SQLx migration 315, found 320.' error
git -C server add migrations
sparse=$(git -C server write-tree)
touch migrations/0315_pipeline_names.sql
git -C server add migrations
older=$(git -C server write-tree)
# The count and highest version can match despite a missing migration.
mv migrations/0094_*.sql migrations/0095_unexpected.sql
git -C server add migrations
substituted=$(git -C server write-tree)
if check_candidate_schema "$substituted" --require-local 2>error; then
    echo 'Accepted a tree with migration 95 in place of 94' >&2
    exit 1
fi
grep -Fxq 'Expected SQLx migration 94, found 95.' error
git -C server restore --source="$older" --staged --worktree -- migrations
touch migrations/0321_later.sql
git -C server add migrations
newer=$(git -C server write-tree)
# Exercise the current full prefix, including the gap at 393, in both modes.
git -C server restore --source="$pinned" --staged --worktree -- migrations
cp "$driver"/../../migrations/{038[89],039[01245]}_*.sql migrations/
git -C server add migrations
prior=$(git -C server write-tree)
check_candidate_schema "$prior" --require-local
check_pinned_history 395 343 migrations/0395_ci_job_retry_remaining.sql
git -C server add migrations
if check_candidate_schema "$(git -C server write-tree)" --require-local 2>error; then exit 1; fi
grep -Fxq 'Unexpected SQLx 395 migration tree' error
git -C server restore --source="$prior" --staged --worktree -- migrations
cp "$driver"/../../migrations/039[6789]_*.sql migrations/
git -C server add migrations
current=$(git -C server write-tree)
check_candidate_schema "$current" --require-local
check_pinned_history 399 347 migrations/0399_wiki_activity.sql
git -C server add migrations
altered=$(git -C server write-tree)
if check_candidate_schema "$altered" --require-local 2>error; then exit 1; fi
grep -Fxq 'Unexpected SQLx 399 migration tree' error
git -C server restore --source="$current" --staged --worktree -- migrations
supported=("$older" "$pinned" "$prior" "$current")
latest_tree=$current
if [[ $latest == 400 ]]; then
    cp "$driver"/../../migrations/0400_group_default_branch.sql migrations/
    git -C server add migrations
    latest_tree=$(git -C server write-tree)
    supported+=("$latest_tree")
    check_candidate_schema "$latest_tree" --require-local
    check_pinned_history 400 348 migrations/0400_group_default_branch.sql
else
    touch migrations/0400_future.sql
fi
git -C server add migrations
altered400=$(git -C server write-tree)
if check_candidate_schema "$altered400" --require-local 2>error; then exit 1; fi
grep -Fxq 'Unexpected SQLx 400 migration tree' error
git -C server restore --source="$latest_tree" --staged --worktree -- migrations
touch migrations/0401_future.sql
git -C server add migrations
future=$(git -C server write-tree)
if check_candidate_schema "$future" --require-local 2>error; then exit 1; fi
grep -Fxq 'Unsupported SQLx migration 401' error
git -C server restore --source="$latest_tree" --staged --worktree -- migrations
invalid=("$sparse" "$newer" "$altered" "$altered400" "$future")
reasons=('Expected SQLx migration 315, found 316.' 'Unsupported SQLx migration 321'
         'Unexpected SQLx 399 migration tree' 'Unexpected SQLx 400 migration tree' 'Unsupported SQLx migration 401')
fi
git init -q --object-format=sha1 ..
git -c user.name=Fixture -c user.email=fixture@example.invalid -c commit.gpgsign=false commit --allow-empty -qm driver
saved=$E8_LAB/a/results/input.json

# A fresh lab requires a known build and a CI importer with read-only preflight.
unset APPROVED_REVISION APPROVED_BINARY_SHA256 E8_CAPACITY
export FORGE_BIN=$root/server
cat >"$FORGE_BIN" <<'SH'
#!/usr/bin/env bash
[[ $# == 2 && $1 == import-ci-history && $2 == --help ]] || exit 2
echo probe > invoked
echo "  ${FLAG:---preflight}"
echo "  ${PRESERVE:---preserve-source-ids}"
if [[ ${REBUILD:-} == 1 ]]; then echo '# rebuilt' >> "$0"; fi
exit "${HELP_STATUS:-0}"
SH
chmod 700 "$FORGE_BIN"
digest=$(sha256sum < "$FORGE_BIN" | cut -d' ' -f1)
record_server() {
    jq -n --arg driver "$(git rev-parse HEAD)" --arg revision "$1" --arg digest "$2" \
        '{environment:{driver_revision:$driver,forge:{revision:$revision,sha256:$digest}}}' > "$saved"
}
for mode in '' --from-checkpoint; do
    args=()
    if [[ -n $mode ]]; then args+=("$mode"); fi
    for revision in "${supported[@]}"; do
        record_server "$revision" "$digest"
        status=0
        E8_FORGE_SHA=$revision bash "$driver/paired.sh" "${args[@]}" || status=$?
        [[ $status == 42 ]]
    done
    for i in "${!invalid[@]}"; do
        status=0
        E8_FORGE_SHA=${invalid[i]} bash "$driver/paired.sh" "${args[@]}" 2>error || status=$?
        [[ $status == 1 ]]
        grep -Fxq "${reasons[i]}" error
        if [[ $latest != 40[3-9] && $latest != 41[0-5] && $i == 0 ]]; then
            grep -Fq 'SQLx migration history does not match the supported GitCrab schema through 320' error
        fi
    done
done
status=0
E8_FORGE_SHA=0000000000000000000000000000000000000000 bash "$driver/paired.sh" 2>error || status=$?
if [[ $latest == 40[3-9] || $latest == 41[0-5] ]]; then
    [[ $status == 1 ]]
    grep -Fq 'Candidate migrations unavailable locally' error
else
    [[ $status == 42 ]]
    grep -q 'Schema check deferred' error
fi

for revision in "${supported[@]}"; do
    E8_FORGE_SHA=$revision bash "$driver/paired.sh" --check-candidate
done
export E8_FORGE_SHA=$older
record_server "$older" "$digest"
cat > tools/e8/capacity_sample.py <<'PYTHON'
import sys
assert sys.argv[1:] == ['--check-host']
sys.exit(43)
PYTHON
for mode in --check-candidate fresh --from-checkpoint; do
    args=()
    if [[ $mode != fresh ]]; then args+=("$mode"); fi
    status=0
    if [[ $mode == fresh ]]; then
        APPROVED_REVISION=$older APPROVED_BINARY_SHA256=$digest E8_CAPACITY=1 bash "$driver/paired.sh" || status=$?
    else
        E8_CAPACITY=1 bash "$driver/paired.sh" "${args[@]}" || status=$?
    fi
    [[ $status == 43 ]]
done
reject_before_cli() {
    local status=0
    : > invoked
    bash "$driver/paired.sh" "$@" 2>error || status=$?
    [[ $status == 1 && ! -s invoked ]]
    grep -Fq 'server build' error
}
E8_CAPACITY=1 reject_before_cli
APPROVED_REVISION=$older reject_before_cli --check-candidate
APPROVED_BINARY_SHA256=$digest reject_before_cli
APPROVED_REVISION=$pinned APPROVED_BINARY_SHA256=$digest reject_before_cli --check-candidate
APPROVED_REVISION=$older APPROVED_BINARY_SHA256='' reject_before_cli --from-checkpoint
E8_FORGE_SHA=$pinned reject_before_cli --from-checkpoint
cp "$FORGE_BIN" original-server
echo '# replaced' >> "$FORGE_BIN"
APPROVED_REVISION=$older APPROVED_BINARY_SHA256=$digest reject_before_cli --check-candidate
APPROVED_REVISION=$older APPROVED_BINARY_SHA256=$digest reject_before_cli
reject_before_cli --from-checkpoint
cp original-server "$FORGE_BIN"
reject_candidate() {
    local status=0
    bash "$driver/paired.sh" --check-candidate 2>error || status=$?
    [[ $status == 1 ]]
}
FLAG=--preflight-other reject_candidate
FLAG=--dry-run reject_candidate
PRESERVE=--preserve-source-ids-other reject_candidate
HELP_STATUS=1 reject_candidate
REBUILD=1 reject_candidate
grep -Fq 'server build' error
cp original-server "$FORGE_BIN"
for i in "${!invalid[@]}"; do
    E8_FORGE_SHA=${invalid[i]} reject_candidate
    grep -Fxq "${reasons[i]}" error
done
E8_FORGE_SHA=0000000000000000000000000000000000000000 reject_candidate
grep -Fq 'Candidate migrations unavailable locally. Fetch the server revision' error

# A valid server revision cannot substitute for the driver that ran A.
cp "$saved" original
: > tools/e8/bridge.sh
echo 'e8_check_ui_clients() { exit 42; }' > tools/e8/replay.sh
for input in "{\"environment\":{\"driver_revision\":\"$older\"}}" '{}' "$(cat original original)"; do
    printf '%s\n' "$input" > "$saved"
    status=0
    bash "$driver/paired.sh" --from-checkpoint 2>error || status=$?
    if [[ $status != 1 ]] || ! grep -Fq 'driver revision' error; then
        echo "Expected a driver mismatch to stop before lab setup (status $status)" >&2
        exit 1
    fi

    # A direct restart must also reject the driver before checking clients.
    status=0
    E7_RUN=$E8_LAB/b E8_A=$saved E8_OUTPUT=$E8_LAB/converted FBASE=$E8_LAB/reverse \
        bash "$driver/resume.sh" 2>error || status=$?
    if [[ $status != 1 || -e $E8_LAB/b ]] || ! grep -Fq 'driver revision' error; then
        echo "Expected a driver mismatch to stop round B before client checks (status $status)" >&2
        exit 1
    fi
done
mv original "$saved"

# A direct resume must reject a different build before even checking clients.
# The matching build reaches the UI client stub and stops there.
check_resume_build() {
    local expected=$1 status=0
    E7_RUN=$E8_LAB/b E8_A=$saved E8_OUTPUT=$E8_LAB/converted FBASE=$E8_LAB/reverse \
        bash "$driver/resume.sh" 2>error || status=$?
    [[ $status == "$expected" && ! -e $E8_LAB/b ]]
    if [[ $expected == 1 ]]; then grep -Fq 'server build' error; fi
}
check_resume_build 42
E8_FORGE_SHA=$current check_resume_build 1
echo '# replaced before resume' >> "$FORGE_BIN"
check_resume_build 1
cp original-server "$FORGE_BIN"

# A stale receipt must stop the run before round A or a checkpoint conversion.
cp "$driver/reverse/slot.sh" tools/e8/reverse/
: > tools/e8/require-ce.sh
(
    export E7_CE_CONTAINER=model E8_DISPOSABLE_CE_ID
    E8_DISPOSABLE_CE_ID=$(printf '%064d' 1)
    export E7_CE_CREDS=model E8_CI_EXE=$FORGE_BIN E8_EXE=$FORGE_BIN E7_EXE=$FORGE_BIN
    export E8_FORGE_SHA=$pinned PGOPTIONS=unexpected
    record_server "$pinned" "$digest"
    unset E8_CHECKPOINT E8_LAB_SLOT
    export PATH=$root:$PATH
    cat > "$root/docker" <<'STUB'
#!/usr/bin/env bash
case "$*" in
    'inspect -f {{.Id}} model') echo "$E8_DISPOSABLE_CE_ID" ;;
    "port $E8_DISPOSABLE_CE_ID 8080/tcp") echo 127.0.0.1:3457 ;;
    *' cat /var/opt/gitlab/'*'/db.oid') printf 'gitlabhq_production|1\nregistry|2\n' ;;
    *' test -f /var/opt/gitlab/'*'/db.oid') exit 0 ;;
    *'SELECT count(*) FROM projects') echo 0 ;;
    *' FROM pg_database'*)
        [[ ! -v PGOPTIONS ]] || exit 1
        printf 'gitlabhq_production|1\nregistry|%s\n' "${PARKED:-3}" ;;
    *) exit 2 ;;
esac
STUB
    chmod 700 "$root/docker"
    if E8_LAB=$root/fresh E8_LAB_SLOT=e712345678 bash "$driver/paired.sh" 2>error; then exit 1; fi
    [[ ! -e $root/fresh ]]
    grep -Fxq 'Missing or mismatched parked CE databases.' error
    if bash "$driver/paired.sh" --from-checkpoint 2>error; then exit 1; fi
    grep -Fxq 'Missing or mismatched parked CE databases.' error
    [[ ! -e $E8_LAB/reverse ]]
    if E8_LAB=$root/fresh E8_LAB_SLOT=e712345678 PARKED=2 REBUILD=1 \
        APPROVED_REVISION=$pinned APPROVED_BINARY_SHA256=$digest bash "$driver/paired.sh" 2>error; then exit 1; fi
    grep -Fq 'server build' error
    [[ ! -e $root/fresh ]]
)

# An in-place rebuild can replace the checked executable before launch.
# Both entry points must refuse a server without CI preflight before lab setup.
printf '%s\n' '#!/usr/bin/env bash' 'echo "  --dry-run"' > "$FORGE_BIN"
record_server "$older" "$(sha256sum < "$FORGE_BIN" | cut -d' ' -f1)"
for mode in '' --from-checkpoint; do
    args=()
    if [[ -n $mode ]]; then args+=("$mode"); fi
    status=0
    bash "$driver/paired.sh" "${args[@]}" 2>error || status=$?
    if [[ $status != 1 ]] || ! grep -Fq 'import-ci-history --preflight' error; then
        echo "Expected the changed server to stop before lab setup (status $status)" >&2
        exit 1
    fi
done

# A query can print the expected value before psql reports an error.
# Stop the real reverse scripts at the next read, before any target work.
cp "$driver"/reverse/{checkpoint,activity}.sh tools/e8/reverse/
mkdir -p checkpoint/direct
touch checkpoint/forge.tar checkpoint/direct/forge.sql
(cd checkpoint && sha256sum forge.tar > SHA256SUMS && cd direct && sha256sum forge.sql > SHA256SUMS)
sha256sum "$PWD/checkpoint/direct/forge.sql" "$PWD/checkpoint/forge.tar" > source.sha
cat > tools/e8/reverse/env.sh <<'STUB'
set -euo pipefail
FBASE=$PWD CHECKPOINT=$PWD/checkpoint E7_LABEL=e712345678
PGHOST=$PWD PGPORT=18559 PGUSER=bench PGDATABASE=postgres
source tools/e8/reverse/schema.sh
source_sql() {
    case $2 in
        'SHOW data_directory') check=directory; echo "$FBASE/db" ;;
        'SELECT max(version) FROM _sqlx_migrations WHERE success') check=schema; echo 311 ;;
        'SELECT count(*) FROM _sqlx_migrations WHERE NOT success') check=failed; echo 0 ;;
        *'FROM push_events e') check=pushes; echo '[]' ;;
        name=e712345678-git|*'FROM navigation_namespace_visits v') return 42 ;;
        *) return 2 ;;
    esac
    if [[ $FAIL_QUERY == "$check" ]]; then return 3; fi
}
STUB
errors=0
for test in checkpoint:none checkpoint:directory checkpoint:failed activity:none activity:schema; do
    status=0
    FAIL_QUERY=${test#*:} bash "tools/e8/reverse/${test%:*}.sh" || status=$?
    expected=3
    if [[ $test == *:none ]]; then expected=42; fi
    if [[ $status != "$expected" ]]; then
        echo "Unexpected status $status for $test (expected $expected)" >&2
        errors=1
    fi
done
exit "$errors"
