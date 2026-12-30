#!/usr/bin/env bash
# Run once as root on the newly provisioned VM.
set -euo pipefail
[[ $EUID == 0 && $# == 3 && $1 =~ ^[0-9a-f]{40}$ && $2 =~ ^[0-9a-f]{40}$ && $3 =~ ^[0-9a-f]{40}$ ]]
[[ $(stat -fc %T /sys/fs/cgroup) == cgroup2fs && $(nproc) == 8 ]]
driver=/opt/git-crab-compat
server=/opt/gitcrab-server
[[ ! -e $driver && ! -e $server ]]
useradd --create-home --shell /bin/bash --groups docker bench
install -d -o bench -g bench -m 700 /var/tmp/gc-run "$driver" "$server"
checkout() {
    local path=$1 url=$2 revision=$3
    runuser -u bench -- git init -q "$path"
    runuser -u bench -- git -C "$path" fetch -q --no-tags --depth=1 "$url" "$revision"
    runuser -u bench -- git -C "$path" checkout -q --detach "$revision"
    [[ $(runuser -u bench -- git -C "$path" rev-parse HEAD) == "$revision" ]]
}
checkout "$driver" https://github.com/git-rust/git-crab-compat.git "$1"
checkout "$server" https://github.com/git-rust/git-crab.git "$2"
cd "$server"
if [[ $2 != "$3" ]]; then
    runuser -u bench -- git fetch -q --no-tags --depth=1 https://github.com/git-rust/git-crab.git "$3"
fi
runuser -u bench -- git submodule update --init --depth 1 -- tools/ce
helper=$(runuser -u bench -- git rev-parse HEAD:tools/ce)
[[ $helper =~ ^[0-9a-f]{40}$ && $helper == "$(runuser -u bench -- git -C tools/ce rev-parse HEAD)" ]] || exit 1

# The root cgroup lacks cpu.max and memory.max. Observe the shared parent
# of the service and its Docker containers, with no per-side limits.
cat > /etc/systemd/system/gitcrab.slice <<'EOF'
[Slice]
CPUAccounting=yes
CPUWeight=100
MemoryAccounting=yes
IOAccounting=yes
AllowedCPUs=0-7
EOF
systemctl daemon-reload
systemctl start gitcrab.slice
install -d /etc/docker
[[ ! -e /etc/docker/daemon.json ]]
echo '{"exec-opts":["native.cgroupdriver=systemd"],"cgroup-parent":"gitcrab.slice"}' > /etc/docker/daemon.json
systemctl restart docker
[[ $(docker info --format '{{.CgroupDriver}}:{{.CgroupVersion}}') == systemd:2 ]]
