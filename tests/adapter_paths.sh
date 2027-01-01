#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

for adapter in interop/{ce-web,ce-work-items,gitaly}; do
    test -s "$adapter/Cargo.toml"
    test -s "$adapter/Cargo.lock"
done

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
compat="$work/server checkout/tools/ce"
binary="$compat/interop/gitaly/target/debug/forge-gitaly"
mkdir -p "$(dirname "$binary")" "$compat/benchmark/tools/ce"
cp -R gitaly "$compat/"
ln -s "$compat/gitaly" "$compat/benchmark/tools/ce/gitaly"
cd "$work"
echo default > "$binary"
echo override > "custom binary"
echo library > "custom library"

cat > docker <<'SH'
#!/usr/bin/env bash
set -euo pipefail
case "$*" in
    *gitaly\ --version) echo 'Gitaly, version 19.6.2-g0682947' ;;
    *'mktemp -d '*) echo "${!#}" ;;
    *'cat > "$1/forge-gitaly"'*) cat > sent-binary ;;
    *'cat > "$1/work_item_store.so"'*) cat > sent-library ;;
esac
SH
chmod +x docker

lab_env=(env -i PATH="$work:/usr/bin:/bin" GITALY_TEST_OWNER=owner GITALY_TEST_PEER=peer GITALY_TEST_WORK_ITEM_ID=1)
for script in gitaly_lab.sh gitaly_branch_lab.sh; do
    for path in "$compat/gitaly" "$compat/benchmark/tools/ce/gitaly"; do
        for override in "" "$work/custom binary"; do
            rm -f sent-binary sent-library
            "${lab_env[@]}" GITALY_BIN="$override" FORGE_CE_WORK_ITEM_LIB="$work/custom library" \
                bash "$path/$script" ce project.git other.git 1
            cmp "${override:-$binary}" sent-binary
            if [[ $script == gitaly_branch_lab.sh ]]; then cmp "custom library" sent-library; fi
        done
    done
done

if "${lab_env[@]}" bash "$compat/gitaly/gitaly_branch_lab.sh" ce project.git owner/project 1 2>missing-library; then
    echo "Expected work item probes to require FORGE_CE_WORK_ITEM_LIB" >&2
    exit 1
fi
grep -q FORGE_CE_WORK_ITEM_LIB missing-library
