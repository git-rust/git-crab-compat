#!/usr/bin/env bash
# No cloud token or repository credentials are passed to this step or the VM.
set -euo pipefail
umask 077
[[ $GITHUB_REF == refs/heads/main && $GITHUB_EVENT_NAME == workflow_dispatch ]] || exit 1
[[ $SERVER_SHA =~ ^[a-f0-9]{40}$ && $CANDIDATE_SHA =~ ^[a-f0-9]{40}$ ]] || exit 1
driver_sha=$GITHUB_SHA
if [[ ${GITHUB_REPOSITORY:-} == git-rust/git-crab ]]; then
    [[ $SERVER_SHA == "$GITHUB_SHA" && $CANDIDATE_SHA == "$GITHUB_SHA" ]] || exit 1
    driver_sha=${DRIVER_SHA:-}
fi
[[ $driver_sha =~ ^[a-f0-9]{40}$ && $driver_sha == "$(git rev-parse HEAD)" ]] || exit 1
case $MODE in preflight|smoke|compatibility|performance|full) ;; *) exit 2 ;; esac
base=${RUNNER_TEMP:?}/vultr
[[ -s $base/ip && -s $base/client && -s $base/known_hosts ]] || { echo 'Missing Vultr SSH configuration' >&2; exit 1; }
digest=none
if [[ $MODE == preflight ]]; then
    binary=target/release/forge-server
    [[ $SERVER_SHA == "$CANDIDATE_SHA" && -f $binary && -x $binary && ! -L $binary ]] || exit 1
    manifest=$(<"$RUNNER_TEMP/candidate.sha256")
    [[ $manifest =~ ^([a-f0-9]{64})[[:blank:]]{2}target/release/forge-server$ ]] || exit 1
    digest=${BASH_REMATCH[1]}
    printf '%s  %s\n' "$digest" "$binary" | sha256sum -c - >/dev/null
fi
ip=$(<"$base/ip")
[[ $ip =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]
remote() {
    ssh -F /dev/null -i "$base/client" -o BatchMode=yes -o IdentitiesOnly=yes \
        -o StrictHostKeyChecking=yes -o GlobalKnownHostsFile=/dev/null -o UserKnownHostsFile="$base/known_hosts" \
        -o HostKeyAlgorithms=ssh-ed25519 -o ConnectTimeout=8 -o ServerAliveInterval=30 \
        -o ServerAliveCountMax=5 "root@$ip" "$@" 2>> "$base/ssh.log"
}
ready=0
for _ in {1..36}; do
    if remote 'true' </dev/null; then ready=1; break; fi
    sleep 5
done
[[ $ready == 1 ]] || { echo 'SSH host verification or connection failed'; exit 1; }
remote 'timeout 180 cloud-init status --wait' </dev/null > "$base/cloud.log"
echo 'Installing system packages'
remote "cat > /root/install.sh && bash /root/install.sh $MODE" < tools/vultr/install.sh > "$base/packages.log"
echo 'Preparing the pinned checkout and shared cgroup'
remote "cat > /root/host.sh && bash /root/host.sh $driver_sha $SERVER_SHA $CANDIDATE_SHA" < tools/vultr/host.sh > "$base/host.log"
if [[ $MODE == preflight ]]; then
    tar -C target/release -cf - forge-server |
        remote 'runuser -u bench -- tar -C /var/tmp/gc-run -xf -'
elif [[ $MODE == performance || $MODE == full ]]; then
    sha256sum --check "$RUNNER_TEMP/candidate.sha256"
    digest=$(cut -d' ' -f1 "$RUNNER_TEMP/candidate.sha256")
    [[ $digest =~ ^[a-f0-9]{64}$ ]]
    tar -C target/release -cf - forge-server examples/e7 examples/e8 examples/e8_ci |
        remote 'runuser -u bench -- tar -C /var/tmp/gc-run -xf -'
fi
echo "Running $MODE"
status=0
remote "systemd-run --quiet --wait --collect --pipe --slice=gitcrab.slice \
  --property=BindReadOnlyPaths=/sys/fs/cgroup/gitcrab.slice:/sys/fs/cgroup \
  --working-directory=/opt/git-crab-compat/benchmark --uid=bench --gid=bench --property=CPUWeight=100 --property=SupplementaryGroups=docker \
  --setenv=HOME=/home/bench --setenv=MODE=$MODE --setenv=GITHUB_SHA=$driver_sha \
  --setenv=GITHUB_REF=$GITHUB_REF --setenv=GITHUB_EVENT_NAME=$GITHUB_EVENT_NAME \
  --setenv=SERVER_SHA=$SERVER_SHA --setenv=CANDIDATE_SHA=$CANDIDATE_SHA --setenv=APPROVED_BINARY_SHA256=$digest /bin/bash tools/vultr/run.sh \
  > /var/tmp/gc-run/workload.log 2>&1" </dev/null || status=$?
if ! remote 'head -c 1024 /var/tmp/gc-run/stages' > "$base/stages" || [[ ! -s $base/stages ]]; then
    echo 'Workload stages unavailable.' >&2
    : > "$base/stages"
    (( status != 0 )) || status=1
fi
if [[ $MODE == preflight ]]; then
    if ! remote 'path=/var/tmp/gc-run/preflight.json
        test -f "$path" && test ! -L "$path" && test -s "$path" &&
        test "$(wc -c < "$path")" -le 65536 && head -c 65536 /var/tmp/gc-run/preflight.json' \
        </dev/null > "$base/results" || [[ ! -s $base/results ]]; then
        echo 'Preflight evidence unavailable.' >&2
        : > "$base/results"
        (( status != 0 )) || status=1
    fi
    if (( status != 0 )); then
        if preflight_stage=$(remote 'head -c 64 /var/tmp/gc-run/preflight-stage' </dev/null | python3 -B -c '
import sys

sys.path.insert(0, "tools/vultr")
from preflight import RUNTIME_CODES, STAGES

record = sys.stdin.buffer.read(65).removesuffix(b"\n")
if record.isascii():
    text = record.decode("ascii")
    stage, delimiter, reason = text.partition(":")
    if stage in STAGES and (not delimiter or reason in RUNTIME_CODES):
        print(text)
') && [[ -n $preflight_stage ]]; then
            printf 'Preflight stopped at %s.\n' "$preflight_stage" >&2
        fi
    fi
elif grep -Fxq paired "$base/stages"; then
    remote 'cd /var/tmp/gc-run/paired && for f in b/results/report.json a/results/report.json; do
        if test -s "$f"; then head -c 8388608 "$f"; break; fi
    done' > "$base/results" || { (( status != 0 )) || status=1; }
    if ! remote 'cd /opt/git-crab-compat/benchmark && runuser -u bench -- python3 -B tools/e8/capacity_sample.py \
        --collect /var/tmp/gc-run/paired' > "$base/windows"; then
        echo 'No complete set of four matched capacity windows.'
        (( status != 0 )) || status=1
    fi
fi
report_status=0
python3 -B tools/vultr/report.py "$status" "$digest" || report_status=$?
if [[ $MODE != preflight || $status == 0 ]] && (( report_status != 0 )); then exit "$report_status"; fi
exit "$status"
