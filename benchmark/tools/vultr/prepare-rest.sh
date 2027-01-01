#!/usr/bin/env bash
# Prepare the blocked F01 scope for the isolated T02 diagnostic.
set -euo pipefail
umask 077
stage=inputs
exec 3>&2
trap 'if (( $? != 0 )); then printf "REST preparation failed (%s).\n" "$stage" >&3; fi' EXIT

pin=1d622aeef067af01274e9569ac3760c8c15c7e1d
review_sha=9e1f9dc5247652074b6810e6c0c05842fa67ef18b11bc8f648923e9cfc10d8e3
suite=tests/compat/benchmark

fetch_source() (
    unset GIT_NO_LAZY_FETCH
    export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 GIT_TERMINAL_PROMPT=0
    git init --quiet --template= "$ce"
    cd "$ce"
    git remote add origin https://gitlab.com/gitlab-org/gitlab-foss.git
    git config remote.origin.promisor true
    git config remote.origin.partialclonefilter blob:none
    git fetch --no-tags --depth=1 --filter=blob:none origin "$pin"
    git sparse-checkout set --no-cone --stdin <<'PATHS'
/VERSION
/app/
/lib/
/bin/
/db/migrate/
/db/post_migrate/
/db/gitlab_schemas/
/db/*structure.sql
/config/feature_flags/
/config/routes*
/config/authz/
/config/gitlab.yml.example
/doc/api/
/public/-/graphql/introspection_result.json
/spec/
/qa/qa/specs/
PATHS
    git checkout --detach "$pin"
)

compile_scope() {
    local out=$1 status=0
    shift
    python3 -B "$suite/inventory.py" --ce-source "$ce" --e8 "$work/plan.tsv" --out "$out" "$@" \
        > "$work/lock" || status=$?
    # Exit 1 is expected only for a complete, explicitly blocked inventory.
    case $status in
        1) ;;
        0) return 2 ;;
        *) return "$status" ;;
    esac
    cmp "$work/lock" "$out/scope.lock.json"
    python3 -B - "$out" "$server_sha" "$driver_sha" "$pin" <<'PY'
from pathlib import Path
import sys
sys.path.insert(0, "tests/compat/benchmark")
import inventory
import ledger
import rest_requests

directory = Path(sys.argv[1])
lock = ledger.check_inventory(directory, rest_requests.profile())
if (lock["format_version"] != inventory.VERSION or lock["ce_version"] != "19.6.2"
        or lock["approved"] is not False or type(lock["behavioral_passes"]) is not int
        or lock["behavioral_passes"] != 0 or not isinstance(lock["blockers"], dict)
        or not lock["blockers"] or not all(type(v) is int and v > 0 for v in lock["blockers"].values())
        or [lock["gitcrab_sha"], lock["driver_sha"], lock["ce_sha"]] != sys.argv[2:]
        or lock["inputs"]["e8-plan.tsv"] != inventory.PLAN):
    raise ValueError("invalid blocked scope")
PY
}

prepare() {
    [[ $# == 2 || $# == 3 ]] || exit 2
    export GIT_NO_LAZY_FETCH=1 GIT_NO_REPLACE_OBJECTS=1
    python3 -B - "$@" <<'PY' || exit 2
import os
from pathlib import Path
import stat
import sys

lab, server, *source = map(Path, sys.argv[1:])
binary = lab / "forge-server"
if (not all(p.is_absolute() and p.is_dir() for p in (lab, server, *source))
        or lab.is_symlink() or lab.stat().st_uid != os.getuid() or stat.S_IMODE(lab.stat().st_mode) != 0o700
        or binary.is_symlink() or not binary.is_file() or not os.access(binary, os.X_OK)
        or any(os.path.lexists(lab / name) for name in ("register", "baseline", "reviewed"))
        or any(lab.resolve().is_relative_to(root.resolve()) for root in (Path(".."), server, *source))):
    raise ValueError("expected private external lab and absolute checkout paths")
PY
    lab=$1
    server=$2
    if [[ $# == 3 ]]; then
        [[ $(git --no-lazy-fetch -C "$3" rev-parse HEAD) == "$pin" ]] || exit 2
    fi
    server_sha=$(git --no-lazy-fetch -C "$server" rev-parse HEAD)
    driver_sha=$(git --no-lazy-fetch rev-parse HEAD)
    work=$(mktemp -d "$lab/preparation.XXXXXXXX")
    ce=${3:-"$work/ce"}
    stage=source
    if [[ $# == 2 ]]; then fetch_source; fi
    [[ $(git --no-lazy-fetch -C "$ce" rev-parse HEAD) == "$pin" ]]
    git --no-lazy-fetch -C "$ce" cat-file -e HEAD:doc/api/openapi/openapi_v3.yaml

    stage=build
    export CARGO_TARGET_DIR="$work/target"
    unset E8_EXE E8_DRIVER_SHA E8_FORGE_SHA
    ./run prepare "$server"
    ./run build
    ./run inventory > "$work/e8.json"
    python3 -B tools/e8/contract-report.py --inventory "$work/e8.json" > "$work/plan.tsv"

    stage=inventory
    compile_scope "$work/first"
    compile_scope "$work/second" --previous "$work/first"
    cmp "$work/first/scope.lock.json" "$work/second/scope.lock.json"
    cmp "$work/first/inventory.jsonl" "$work/second/inventory.jsonl"
    jq -e '. == {"added":[],"removed":[],"remapped":[],"excluded":[]}' "$work/second/diff.json"

    stage=register
    python3 -B "$suite/rest.py" --scope "$work/second" --ce-source "$ce" --e8 "$work/plan.tsv" \
        --out "$lab/register"
    review="$lab/register/review.jsonl"
    [[ $(wc -l < "$review") -eq 10 ]]
    [[ $(sha256sum < "$review") == "$review_sha  -" ]]
    jq -e '.routes == 1544 and .scope_approved == false and .behavioral_passes == 0' "$lab/register/status.json"

    stage=review
    compile_scope "$work/reviewed" --reviews "$review"
    jq -e --arg sha "$review_sha" '.inputs["reviews.jsonl"] == $sha' "$work/reviewed/scope.lock.json"

    stage=publish
    mkdir "$lab/baseline" "$lab/reviewed"
    mv -n "$work/first/"{inventory.jsonl,scope.lock.json} "$lab/baseline/"
    mv -n "$work/reviewed/"{inventory.jsonl,scope.lock.json} "$lab/reviewed/"
    # A skipped move can return success when a destination file already exists.
    rmdir "$work/first" "$work/reviewed"
}

prepare "$@" >/dev/null 2>&1
printf '%s\n' 'Prepared 10 T02 bindings. F01 remains blocked. Behavioral passes = 0.'
