# GitCrab compatibility tools

These helpers compare [GitCrab](https://github.com/git-rust/git-crab) with GitLab FOSS CE 19.6.2 and support migration rehearsals. GitCrab builds and runs without this repository or Ruby.

Start with the [GitLab CE Compatibility and Performance Benchmark](benchmark/README.md) to inspect contract IDs, run the two-way database and storage exchange, or read an archived report. The summary separates schema diagnostics, direct startup, conversion, replay and performance.

## Use from GitCrab

Run these commands from the GitCrab checkout. The submodule pins the helpers to the revision expected by that checkout.

```sh
git submodule update --init tools/ce
```

Use [GitLab FOSS revision 1d622ae](https://gitlab.com/gitlab-org/gitlab-foss/-/tree/1d622aeef067af01274e9569ac3760c8c15c7e1d) and disposable instances with synthetic data. The labs can change users, permissions, repositories and stored data. Keep credentials, captures and exports outside both checkouts.

| Directory | Purpose | GitCrab instructions |
| --- | --- | --- |
| [api](api) | Validate REST responses with `json_schemer` 2.4.0 and export Rails routes | [REST comparisons](https://github.com/git-rust/git-crab/blob/main/tests/compat/README.md#rest-responses) |
| [qa](qa) | Run pinned GitLab QA suites and collect metadata with the upstream bundle | [GitLab QA](https://github.com/git-rust/git-crab/blob/main/tests/compat/README.md#upstream-gitlab-qa) |
| [gitaly](gitaly) | Run Gitaly labs and load the profile and work item bridges inside CE | [Adapter labs](https://github.com/git-rust/git-crab/blob/main/interop/gitaly/README.md) |
| [migration](migration) | Export external diffs and rehearse conversions on isolated snapshots | [External diffs](https://github.com/git-rust/git-crab/blob/main/docs/migration.md#external-merge-request-diffs) and [exchange](benchmark/README.md#run-the-two-way-exchange) |

## Develop

From this repository, run the local checks with Bash, Ruby and the `json_schemer` gem. They use a temporary schema and require no server or credentials.

```sh
gem install json_schemer -v 2.4.0
bash test.sh
```

For changes that touch both repositories, publish the helper commit first. Check out that commit under `tools/ce`, run the affected comparisons, and stage the updated submodule in GitCrab with `git add tools/ce`.

The original helpers came from [git-rust/git-crab at 1d4a326](https://github.com/git-rust/git-crab/tree/1d4a3267eb9fc9c4c7ccec0c2d9bd9b6736597f8). See [LICENSE](LICENSE).
