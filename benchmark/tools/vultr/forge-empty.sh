#!/bin/bash
set -euo pipefail
umask 077

forge_empty() {
    local inputs=$1 lab=$2 dir=$2/forge binary=$1/forge-server digest
    [[ $# == 2 || ( $# == 3 && $3 == --restartable ) ]] || return 1
    [[ $(id -u) == 65534 && $(id -g) == 65534 ]] || return 1
    [[ -d $lab && -O $lab && ! -L $lab && -x $binary && -f $binary && ! -L $binary ]] || return 1
    [[ ${APPROVED_BINARY_SHA256:-} =~ ^[0-9a-f]{64}$ ]] || return 1
    digest=$(sha256sum "$binary")
    [[ $digest == "$APPROVED_BINARY_SHA256 "* ]] || return 1

    cd "$lab"
    export HOME=$lab TMPDIR=$lab E7_RUN=$lab
    E7_REGISTRY_BIN=$(command -v registry)
    # shellcheck source=tools/e7/registry-service.sh
    source "$inputs/registry-service.sh"
    registry_check_binary
    mkdir -m 700 "$dir" "$dir/repos"
    openssl rand -hex 24 > "$dir/password"
    initdb --no-locale -E UTF8 -D "$dir/db" -U bench --auth-host=scram-sha-256 \
        --auth-local=peer --pwfile="$dir/password" > "$dir/init.log" 2>&1
    pg_ctl -D "$dir/db" -l "$dir/pg.log" -o "-h 127.0.0.1 -k $dir -p 18452" -w start > "$dir/start.log" 2>&1
    head -1 "$dir/db/postmaster.pid" > "$dir/postgres.pid"

    export FORGE_LISTEN=127.0.0.1:18450 FORGE_SSH_LISTEN=127.0.0.1:18451
    export FORGE_PUBLIC_URL=http://$FORGE_LISTEN FORGE_SSH_PUBLIC_PORT=18451
    export FORGE_REGISTRY_ISSUER=forge-e7
    registry_configure forge 18454 "$FORGE_PUBLIC_URL" "$FORGE_REGISTRY_ISSUER"
    mkdir -m 700 "$dir/registry/blobs"
    registry_serve forge 18454 "$FORGE_PUBLIC_URL"
    export FORGE_REGISTRY_KEY_FILE=$dir/registry/issuer.key FORGE_REGISTRY_CERT_FILE=$dir/registry/issuer.crt
    export FORGE_REGISTRY_API_URL=http://127.0.0.1:18454 FORGE_REGISTRY_PUBLIC_URL=http://127.0.0.1:18454
    export FORGE_REPOS=$dir/repos FORGE_GRAVATAR_ENABLED=false FORGE_SENDMAIL=/bin/false
    export FORGE_WEBHOOK_LOCAL_ORIGINS=http://127.0.0.1:18770
    DATABASE_URL="postgres://bench:$(<"$dir/password")@127.0.0.1:18452/postgres?sslmode=disable"
    export DATABASE_URL
    if [[ $# == 3 ]]; then
        local child restart=0 status=0
        trap 'restart=1' USR1
        "$binary" serve > "$dir/first.log" 2>&1 &
        child=$!
        echo "$child" > "$dir/server.pid"
        wait "$child" || :
        trap - USR1
        [[ $restart == 1 ]] || return 1
        kill -TERM "$child"
        wait "$child" || status=$?
        [[ $status == 0 || $status == 143 ]] || return 1
    fi
    exec "$binary" serve > "$dir/server.log" 2>&1
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    export PATH=/opt/gitlab/embedded/bin:/usr/bin:/bin
    forge_empty /inputs /lab "$@"
fi
