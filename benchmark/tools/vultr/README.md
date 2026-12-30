# Disposable Vultr CE lab

[GitLab CE Compatibility and Performance Benchmark on Vultr](../../../.github/workflows/benchmark.yml) runs the synthetic
rehearsals for [#53](https://github.com/git-rust/git-crab/issues/53) and
[#55](https://github.com/git-rust/git-crab/issues/55) on one temporary
Ubuntu 24.04 x64 VM in Frankfurt. Pull requests run offline tests without
cloud credentials. Only a confirmed manual dispatch on protected `main`
can rent an instance.

## Before the first run

1. Use a dedicated Vultr account or organization. Check the
   [account limits](https://docs.vultr.com/platform/billing/manage-account-limits)
   for one available instance and enough **Max Instance Cost** for
   `voc-g-8c-32gb-160s-amd` (8 dedicated vCPUs, 32 GB RAM, 160 GB disk).
   The [plan catalog](https://api.vultr.com/v2/plans?per_page=500) lists
   $240/month and $0.329/hour in `fra`. Four billable hours cost about
   $1.32 before tax. The job checks availability and refuses a rate above
   $0.33/hour. Charges continue until destruction, including while stopped.
2. Grant the API key list, read, create and delete access to instances and
   firewall groups, including rules. Check [Vultr API access control](https://docs.vultr.com/platform/api/manage-api-access-control).
   Both the benchmark runner and a separate cleanup runner need access.
   GitHub-hosted runner IPs can change. Keep the key valid until cleanup
   finishes.
3. In **Settings → Environments → benchmark**, restrict deployments to
   the protected `main` branch of `git-rust/git-crab-compat`. Avoid reviewers and wait timers that could stall
   unattended cleanup. The workflow uses the existing environment secret `VULTR_API_KEY`.
   Keep the key out of workflow inputs, logs and repository variables.

## Run

Select **Actions → GitLab CE Compatibility and Performance Benchmark on Vultr → Run workflow** and choose `main`.
Start with `firewall` and leave `confirm_cost` unchecked. This creates
one temporary firewall group and SSH rule, checks both through the CLI,
then verifies cleanup. It generates no SSH keys, rents no VM and produces
no benchmark results. Check the final absence confirmation in the job log.

For `smoke` and the other VM workloads, tick `confirm_cost` and confirm that
the VM and firewall disappear afterwards. GitHub serializes lab jobs.
A previous instance tagged `gitcrab-e8` also blocks a new rental.

| Mode | Checks on the VM |
| --- | --- |
| `smoke` | Docker and host cgroup limits, PSI counters, PostgreSQL init and offline CE evidence controls |
| `preflight` | [Empty lab isolation, clock and cleanup checks](#check-the-empty-lab) before any project writes |
| `compatibility` | Smoke plus the isolated CE import, external reviews, CI history and both rollback rehearsals |
| `performance` | Smoke plus the [paired database and storage exchange](../e8/exchange.md) with capacity sampling |
| `full` | Compatibility followed by performance if all prior stages pass |

For `performance` and `full`, Actions checks the
[supported migrations](../e8/exchange.md#check-the-server-before-changing-the-lab),
tests the benchmark and builds the server before renting the VM.
The workflow pins GitCrab main once per run. Select `use_schema_387` to run
the paired exchange against the pinned
[053c3b6e server](https://github.com/git-rust/git-crab/commit/053c3b6e35145867ce0d906c2d7ef1f03aa47f77).
Compatibility and rollback rehearsals use the GitCrab main revision even
with this option. The benchmark always runs at the companion dispatch SHA.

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
the companion dispatch commit and the selected server revision separately.
It verifies the server's pinned compatibility submodule before running
`./run prepare /opt/gitcrab-server` from the companion's `benchmark/` directory. The API token and
client private key stay on the hosted runner. Terraform state, plan files
and inputs can contain secrets. They stay under the runner's private
temporary directory, separated by run ID and attempt. Never publish
them or raw CLI output.

The seven-day `benchmark.json` artifact identifies the plan, region,
last workload stage, companion commit (`revision`), server main commit
(`server_checkout_revision`), paired candidate (`server_revision`) and
GitLab FOSS CE pin (`ce_version`, `ce_revision`). For compatibility with
existing readers, `e8` holds the paired results. `workload_passed` records
the workflow checks. Inspect `e8.direct_passed` and both entries in
`e8.transfer_modes` before interpreting a successful conversion. A converted
run cannot approve direct replacement. When available, the report includes
the candidate digest, A/B latency, throughput, errors, resource use
and recovery intervals. The collector verifies the four idle and load
windows against process samples. A failed gate stays red even if
measurements exist. Setup failures can leave no report. The report
excludes raw captures, database dumps and credentials. Complete CE parity,
write downtime and independent rollback evidence require further review.

## Check the empty lab

On protected `main`, [dispatch the workflow](../../README.md#optional-vultr-run)
with `mode=preflight`, `confirm_cost=true` and `use_schema_387=false`.
Before renting the VM, Actions checks the GitCrab checkout against the
resolved GitCrab `main` SHA, builds a debug `forge-server` and records its
SHA-256. The VM verifies the binary digest before launch.

On one disposable VM, the driver interrupts one setup and then starts
two fresh pairs in turn. Both sides use the same pinned GitLab CE 19.6.2
Docker image with `--network none`, 3 CPUs and 12 GiB of memory per container.
The GitCrab side runs the verified server binary. The driver creates no
projects and skips seeding, `./run compare` and round A.

Check the driver (`revision`) and server (`server_revision`) commits in the
filtered `benchmark.json`. Review `preflight` for isolation checks,
`CLOCK_BOOTTIME` continuity across a sampler restart and the container
cleanup journal for each attempt. Verify [VM and firewall removal](#cleanup-and-recovery)
separately. A pass covers lab preparation only.

## Cleanup and recovery

The workload has a 235-minute timeout. Even after a partial apply,
the job checks the exact attempt and runs Terraform destroy against its
local state. It targets the VM first because Vultr can acknowledge deletion
before the VM disappears. The job waits for both the instance references
and the firewall attachment count to clear before destroying the firewall.
It verifies absence again using a fresh inventory.

[Remove expired Vultr labs](../../../.github/workflows/benchmark-cleanup.yml)
retries a failed or cancelled run on a separate runner. With no saved state,
cleanup imports the identified resources into a new private Terraform
directory. An orphaned firewall with one rule and no VM needs only a
group import. Destroying the detached group removes its remaining rules.
Recovery never runs a creation plan. The scheduled sweep checks every
30 minutes for labs at least six hours old. GitHub may delay or disable
schedules. These timeouts do not cap total spend.

For a specific failed attempt, open **Actions → Remove expired Vultr labs
→ Run workflow** on `main`. Enter the numeric **run_id** from the Actions
URL and the **attempt** number. GitHub must report the selected benchmark
attempt as completed. Leaving both fields empty sweeps expired labs only.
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
