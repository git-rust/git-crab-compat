# Disposable Vultr CE lab

The [release benchmark](../../../.github/workflows/benchmark.yml) checks
[#60](https://github.com/git-rust/git-crab-compat/issues/60) and
[#71](https://github.com/git-rust/git-crab-compat/issues/71) on one temporary
Ubuntu 24.04 x64 VM in Frankfurt. Pull requests run offline tests without
cloud credentials.

## Before the first run

1. Use a dedicated Vultr account or organization. Check the
   [account limits](https://docs.vultr.com/platform/billing/manage-account-limits)
   for one available instance and enough **Max Instance Cost** for
   `voc-g-8c-32gb-160s-amd` (8 dedicated vCPUs, 32 GB RAM, 160 GB disk).
   The [plan catalog](https://api.vultr.com/v2/plans?per_page=500) lists
   $240/month and $0.329/hour in `fra`. Budget at least one billable hour.
   The job refuses a rate above $0.33/hour before tax. Charges continue
   until destruction, including while stopped.
2. Grant the API key list, read, create and delete access to instances and
   firewall groups, including rules. Check [Vultr API access control](https://docs.vultr.com/platform/api/manage-api-access-control).
   Both the benchmark runner and a separate cleanup runner need access.
   GitHub-hosted runner IPs can change. Keep the key valid until cleanup
   finishes.
3. Configure **Settings → Environments → benchmark** in both repositories.
   Restrict each environment to protected `main` and configure its
   `VULTR_API_KEY` for the same dedicated account. GitCrab runs the paid
   job and immediate recovery. The companion handles scheduled and legacy
   cleanup. Keep both environments available for unattended teardown.
   Keep the key out of workflow inputs, logs and repository variables.

## Release trigger and scope

The [Docker Hub workflow](https://github.com/git-rust/git-crab/blob/main/.github/workflows/dockerhub.yml)
in `git-rust/git-crab` calls the benchmark automatically only when the current
attempt publishes a new GitHub prerelease from protected `main`. There is
no standalone `workflow_dispatch` for renting a VM. Replaying a completed
publication or rerunning a failed benchmark cannot start another paid run.

Before billing, the job verifies the public prerelease, alpha version,
tag and expected server commit. The reusable workflow revision must match
the server's `tools/ce` submodule pin. The job uses the server repository's
`benchmark` environment. A VM tagged `gitcrab-e8` blocks a new rental.

`MODE=compatibility` runs host and client checks, PostgreSQL initialization,
CE import, external reviews, CI history and both rollback rehearsals.
It skips the paired exchange and capacity measurements. A pass provides
no round A authorization under [ST-037](https://github.com/git-rust/git-crab-compat/issues/73).

[Terraform 1.12.2 and the locked Vultr provider](main.tf) manage the
firewall group, SSH rule and VM. The runner checks the public hourly price,
regional availability and existing labs, then applies a firewall-only
plan. The official Vultr CLI reads back the complete rule list. Only a
single TCP port 22 rule for the runner's IPv4 /32 permits the second
plan to create the VM. The [provider](https://github.com/vultr/terraform-provider-vultr/pull/726)
can report the same /32 in the computed `source` field. Both checks accept
that exact value or an empty source while requiring the runner subnet.
The runner rejects unexpected replacements,
deletions or a different plan, region or firewall. It never retries a
failed apply.

Cloud-init installs a one-use SSH host key and the client's public key.
The runner pins that host key before connecting. The VM checks out
the pinned companion and published server commits separately.
It verifies the server's pinned compatibility submodule before running
`./run prepare /opt/gitcrab-server` from the companion's `benchmark/` directory. The API token and
client private key stay on the hosted runner. Terraform state, plan files
and inputs can contain secrets. They stay under the runner's private
temporary directory, separated by run ID and attempt. Never publish
them or raw CLI output.

The seven-day `benchmark.json` artifact records the companion commit
(`revision`), published server commit (`server_checkout_revision` and
`server_revision`), CE pin, plan and region. Inspect `checks`, `last_stage`
and `workload_passed` for the rehearsal outcome. Setup failures can leave
no report. Verify cloud cleanup separately.

### Earlier runs

Older manual runs offered `firewall` (rules only), `smoke` (host checks),
`preflight` (empty lab isolation and clock), `performance` (paired exchange)
and `full` (compatibility followed by performance). These names describe
archived results only. For paired reports, check `e8.direct_passed` and
both `e8.transfer_modes`. A successful conversion cannot approve direct
replacement. With the old `use_schema_387` option, `server_revision` identifies
the [alternate server](https://github.com/git-rust/git-crab/commit/053c3b6e35145867ce0d906c2d7ef1f03aa47f77).

## Cleanup and recovery

The workload has a 235-minute timeout. Even after a partial apply,
the job checks the exact attempt and runs Terraform destroy against its
local state. It targets the VM first because Vultr can acknowledge deletion
before the VM disappears. The job waits for both the instance references
and the firewall attachment count to clear before destroying the firewall.
It verifies absence again using a fresh inventory.

After an unsuccessful Docker Hub run, GitCrab's
[workflow_run recovery](https://github.com/git-rust/git-crab/blob/main/.github/workflows/compat-cleanup.yml)
checks the completed run ID and attempt before retrying teardown.
Without the original Terraform state, recovery imports only the identified
resources. It never runs a creation plan.

The [companion sweeper](../../../.github/workflows/benchmark-cleanup.yml)
checks every 30 minutes for labs at least six hours old. GitHub may delay
or disable scheduled runs. These timeouts do not cap total spend.

For a **legacy companion run** only, open **Actions → Remove expired Vultr labs
→ Run workflow** on companion `main`. Enter the completed benchmark's numeric
`run_id` and `attempt`. Docker Hub run IDs are ineligible for this manual
lookup. Leaving both fields empty sweeps expired labs only.

Check the final absence confirmation. If the inventory is ambiguous,
inspect the account immediately. Match the VM label and firewall description
`gitcrab-compat-RUNID-ATTEMPT` and the instance tags `gitcrab-e8` and
`git-rust-git-crab-compat`. The shared `gitcrab-e8` tag blocks concurrent
rentals when an older lab remains. The companion sweeper ignores the former
`gitcrab-e8-RUNID-ATTEMPT` namespace. Use the original repository for those
labs. Never reuse this namespace or attach a lab firewall
to another machine.

## Local checks

Run from `benchmark/` in the companion checkout on Linux x86-64 with Python 3.12, jq,
ShellCheck, curl, tar and unzip. The bootstrap downloads checksum-pinned
Terraform and Vultr CLI binaries and verifies the provider lock file.
Tests use synthetic data and a mock Terraform provider. They require
no account or cloud key.

```bash
python3 -B -m unittest discover -s tools/vultr
shellcheck -S warning -x -P . tools/vultr/*.sh
RUNNER_TEMP="$(mktemp -d)" bash tools/vultr/terraform.sh test
```
