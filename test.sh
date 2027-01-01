#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

for script in */*.rb; do ruby -c "$script" > /dev/null; done
for script in gitaly/*.sh qa/run-gitlab-qa; do bash -n "$script"; done
test -x qa/run-gitlab-qa
test -s qa/qa-suites.tsv
ruby tests/external_diffs.rb
bash tests/adapter_paths.sh

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
echo '{"type":"object","required":["id"]}' > "$work/item.json"
ruby api/schemas.rb "$work" > "$work/result.json" <<'JSON'
[
  {"schema":"item.json","http":200,"body":{"id":1}},
  {"schema":"item.json","http":200,"body":{}},
  {"schema":"item.json","http":403,"body":{"id":1}}
]
JSON
ruby -rjson -e '
  checks = JSON.parse(STDIN.read)
  abort "Unexpected schema results" unless checks.map { |c| c.fetch("errors").empty? } == [true, false, false]
' < "$work/result.json"
echo 'Ruby syntax, Bash syntax, external diff and REST schema checks passed.'
