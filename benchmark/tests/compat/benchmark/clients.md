# T05 client matrix and Git checks

[clients.tsv](clients.tsv) pins 32 benchmark workflows. Every row specifies a
client target, GitLab role, local dependencies, operation, availability and a
source location under `doc/` at GitLab FOSS CE 19.6.2
(`1d622aeef067af01274e9569ac3760c8c15c7e1d`). The versions are benchmark
choices. CE documents the relevant workflows. These targets do not imply
GitLab certification of specific third-party releases. Beta and experimental
package formats stay separate. The package list covers the formats in
[CE's registry table](https://gitlab.com/gitlab-org/gitlab-foss/-/blob/1d622aeef067af01274e9569ac3760c8c15c7e1d/doc/user/packages/package_registry/supported_functionality.md#L23-39)
as well as Gradle, sbt, Yarn and Terraform. The HTTP client uses the smart
Git protocol over disposable cleartext loopback. HTTPS and certificate
behavior remain untested.

## Check the lock

Use an existing private directory outside the checkouts for `work` and the
pinned FOSS checkout for `ce`. No package install, registry access or service
discovery runs during this command.

```bash
b=tests/compat/benchmark
python3 -B "$b/clients.py" --ce-source "$ce" --out "$work/clients.json"
python3 -B driver.py run compat.benchmark.test_clients
```

The [compiler](clients.py) verifies the byte digest, pinned HEAD, VERSION
and document anchors. The output includes each source digest, data states,
required benchmark legs, dependencies and the observed local tool inventory.
Review the TSV and update its SHA-256 pin together when changing a target.

* `missing_tool` means an executable or Python distribution was absent.
* `version_unknown` leaves a tool unverified when a safe probe is unavailable.
* `unsupported_version` signals a difference from the chosen client lock.
* `no_driver` means prerequisites were detected but execution is pending.
* `local_driver` enables a focused local run. No status grants parity.

Git, Git LFS and OpenSSH support offline version probes here. Record separate
binary digests for Git, SSH and ssh-keygen. Use the sibling OpenSSH client
version for ssh-keygen, which has no independent version query. Inspect Python
package metadata without importing the client. Other executables are only
located. Additional client probes and application-specific fixture checks are
still required for those rows.

## Paired Git HTTP diagnostic

The [paired workflow](rest.md#run-the-paired-rest-diagnostic-in-a-pull-request-92)
uses the Git executable embedded in each isolated instance. For
`git.http.reporter`, the [fixture](../../../tools/vultr/rest_fixture.rb) runs
`git ls-remote --symref` and then `git clone` into a fresh directory as a
Reporter over loopback HTTP. Each command must exit successfully and show
`main` as the default branch. The two branches, `main` and `zulu`, and
`HEAD` must point to the seeded commit. The clone must have an empty tree.

[git_evidence.py](../../../tools/vultr/git_evidence.py) checks four observations
in a separate F02 receipt for leg A, attempt 1. The third JSON line records
the actual Git version in `git.tool.version` and the executable digest in
`git.tool.sha256`. Both values must agree across the two instances and steps.
`behavioral_passes` stays at zero. Full T05 coverage still requires the
[pinned Git 2.56.1 client](clients.tsv), owner pushes, rejected Reporter
writes, fetches and SSH checks.

## Paired browser diagnostic

The [paired workflow](rest.md#run-the-paired-rest-diagnostic-in-a-pull-request-92)
runs one `browser.sign_in.anonymous` case. On each side,
[browser_runtime.py](../../../tools/vultr/browser_runtime.py) starts a separate
Chromium container sharing only that server's network namespace. Playwright
1.66.1 uses the `en-US` locale and a 1280 × 720 viewport.

The fresh CE fixture opts out of product usage data collection and verifies
that frontend tracking is off before the form check. Telemetry is outside
the scope of this case. The probe's request rules remain unchanged.

[The probe](../../../tools/vultr/browser_probe.cjs) opens the public sign-in
page once per server with an anonymous `GET /users/sign_in`. It allows
same-origin resources and rejects redirects. It checks the route, form,
username field and submit control without submitting the form.
Any blocked request results in `lab_error`. The report records only an
allowlisted reason for the first block in `first_block`, or `none` if no
request was blocked. It omits raw requests.

[browser_evidence.py](../../../tools/vultr/browser_evidence.py) records two
observations for leg A, attempt 1. After container cleanup, the driver
verifies the separate F02 receipt and reports the observed Playwright and
Chromium versions. This case earns zero behavioral passes. Full T04 browser
coverage and the T05 client matrix still require separate runs.

Local runs of `rest_pair.py` require the same `playwright-core` 1.66.1
archive at `$lab/playwright-core.tgz` before startup. Use the
[workflow download and SHA-256 check](../../../../.github/workflows/rest-pair.yml)
with the pin from [clients.sh](../../../tools/vultr/clients.sh).

## Exercise both Git transports

[clients_git.py](clients_git.py) uses the [DB Swap Git helpers](../db_swap/git_ops.py)
and [temporary database launcher](https://github.com/git-rust/git-crab/blob/70f927376ace56df691dcff37d963dc7d5f05890/tests/smoke.py). Provide Git, OpenSSH,
the PostgreSQL 17 tools and a short private TMPDIR. Use a disposable worker
with external traffic disabled. Unset BASE_URL, DATABASE_URL and FORGE_REPOS.
Use the binary digest and revision from the build record. The digest is
verified. The revision is recorded as declared.

```bash
python3 -B "$b/clients_git.py" --ce-source "$ce" --binary "$bin" \
    --binary-sha256 "$known_sha256" --source-sha "$build_commit" \
    --out "$work/git-client-results.json"
```

Each transport uses a new private project, a separate local home and a
Reporter clone. An owner pushes two deterministic commits, two branches and
a lightweight tag. The client checks the advertised endpoint against the
owned listeners, disables HTTP redirects, restricts protocols and checks
both the stored URL and the resolved fetch and push targets. OpenSSH learns
the temporary server key on its first read, compares it with the local
server fingerprint and requires the same key thereafter.

The server restarts on the original ports and repository root. No new
credential or remote mapping is expected. An owner pushes a third commit
which must be absent in the existing clone before the push. The Reporter
fetches through the original remote and the driver checks FETCH_HEAD,
remote tracking refs, the original tag, the default branch and the exact
bytes of the guide. Both phases attempt a Reporter write and verify a
protocol rejection followed by a successful read of the unchanged ref set.
Raw bodies, SSH material and credentials stay outside the report.

Exit 0 requires all four local checks. Exit 1 indicates an observed protocol
or data difference. Exit 2 indicates unavailable inputs, a partial run or
a lab error without a recorded protocol difference. Inspect each row even
on a nonzero exit. The [offline controls](test_clients.py) include a fake
successful Git exit with no object, an incorrect tag, stale fetch contents,
URL rewriting and a lost SSH host pin.

The fresh and warm records apply only to GitCrab on the original database.
The paired legs stay blocked. Running the other clients, testing transfer
and project moves, redirects, retry behavior, clean reauthentication and
client remapping require additional work.
