"""Offline comparison of disposable DB swap observations. No network access."""
from datetime import date, datetime
import json
from pathlib import Path
import re


TARGETS = {
    "ce": "GitLab CE",
    "rust": "GitCrab",
    "B": "GitCrab on CE data",
    "C": "CE on GitCrab data",
}
PAIRS = {"seed": ("ce", "rust"), "replay": ("B", "C")}
MAX_NATIVE_VERSION = 412
SETTINGS_VERSIONS = tuple(str(v) for v in range(410, MAX_NATIVE_VERSION + 1))
SETTINGS_COUNTS = ("namespace_settings", "compliance_management_frameworks")
DETAILS_VERSIONS = tuple(str(v) for v in range(412, MAX_NATIVE_VERSION + 1))
DETAILS_COUNTS = ("namespace_details", "namespaces")
REST_CASES = frozenset(json.loads(Path(__file__).with_name("rest-cases.json").read_text()))
PRIVATE = re.compile(
    r"(^|_)(emails?|password|passwd|secret|tokens?|credentials?|cookie|authorization|"
    r"key|fingerprint|fingerprint_sha256|username|avatar_url|author_name|committer_name|"
    r"first_name|last_name|full_name|phone|address|bio|linkedin|twitter|"
    r"discord|skype|github|website_url|organization|work_information|local_time|"
    r"ips?|extern_uid|external_uid|saml_provider_id)$"
)
VOLATILE = re.compile(r"(^|_)(i?ids?|shas?|oids?|at|last_activity_on)$")
CREDENTIAL = re.compile(
    r"(?i)\b(?:glpat-|glrt-|glcbt-|fg_)[\w-]+|"
    r"\b(?:authorization\s*[:=]\s*)?(?:bearer|basic)\s+\S+|"
    r"(?<=://)[^/\s@]+@|"
    r"(?:token|password|secret|cookie|authorization)\s*[=:]\s*\S+|"
    r"[\w.+%-]+@[\w.-]+"
)
HASH = re.compile(r"\b[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?\b")
URL_ID = re.compile(r"(/(?:projects|users|groups|issues|work_items|merge_requests|milestones|"
                    r"snippets|pipelines|jobs|notes|uploads)/)\d+(?=[/?#.]|$)")


def _clean(text):
    return CREDENTIAL.sub("<redacted>", text)


def normalize(value, base):
    """Keep JSON structure, types and array order. Scrub only synthetic responses."""
    def visit(item, field="", private=False):
        if isinstance(item, dict):
            user = "username" in item or "email" in item or field in {
                "user", "author", "owner", "assignee", "assignees", "reviewers", "merged_by"
            }
            result = {}
            for key, child in sorted(item.items()):
                name = key.lower().replace("-", "_")
                hide = private or PRIVATE.search(name) or (user and name in {
                    "name", "web_url", "path", "location", "job_title", "pronouns"
                })
                result[key] = visit(child, name, hide)
            return result
        if isinstance(item, list):
            return [visit(child, field, private) for child in item]
        if item is None:
            return None
        # A requested expiry is a calendar date, unlike generated timestamps.
        # Only retain the canonical date, never arbitrary response text.
        if not private and field == "expires_at" and isinstance(item, str):
            try:
                if date.fromisoformat(item).isoformat() == item:
                    return item
            except ValueError:
                return "<dynamic>"
        if private or VOLATILE.search(field):
            if isinstance(item, str):
                return "<redacted>" if private else "<dynamic>"
            return type(item)()
        if isinstance(item, str):
            if base and base.rstrip("/"):
                item = item.replace(base.rstrip("/"), "<origin>")
            item = re.sub(r"ssh://[^/\s]+/", "ssh://<origin>/", item)
            item = re.sub(r"https?://(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?", "<origin>", item)
            item = URL_ID.sub(r"\1<id>", item)
            return HASH.sub("<sha>", _clean(item))
        return item

    return visit(value)


MISSING = object()
JSON_TYPES = {dict: "object", list: "array", str: "string", bool: "boolean",
              int: "integer", float: "number", type(None): "null"}


def _typed(value):
    if value is MISSING:
        return {"type": "missing"}
    return {"type": JSON_TYPES[type(value)], "value": value}


def _diff(left, right, path=""):
    """Emit the first differing node on each branch, using RFC 6901 paths."""
    if type(left) is type(right):
        if isinstance(left, dict):
            for key in sorted(left.keys() | right.keys()):
                segment = key.replace("~", "~0").replace("/", "~1")
                yield from _diff(left.get(key, MISSING), right.get(key, MISSING), f"{path}/{segment}")
            return
        if isinstance(left, list):
            for i in range(max(len(left), len(right))):
                yield from _diff(left[i] if i < len(left) else MISSING,
                                 right[i] if i < len(right) else MISSING, f"{path}/{i}")
            return
        if left == right:
            return
    kind = "value" if type(left) is type(right) else "type"
    if left is MISSING or right is MISSING:
        kind = "missing"
    yield {"path": path, "kind": kind, "left": _typed(left), "right": _typed(right)}


def is_response(case):
    return (case.get("kind") == "rest" and type(case.get("status")) is int
            and 100 <= case["status"] <= 599 and "body" in case and isinstance(case.get("headers"), dict))


def _observation(name, case):
    if case is None:
        return {"result": "missing"}, MISSING
    if case.get("kind") == "skip":
        return {"result": "skipped", "reason": _clean(case.get("reason", "unspecified"))}, MISSING
    schema_errors = [_clean(message) for message in case.get("schema_errors", [])]
    ok = case.get("ok") is True and not schema_errors
    payload = {key: case[key] for key in ("kind", "status", "body") if key in case}
    if name in REST_CASES or case.get("kind") == "rest":
        ok = ok and is_response(case)
    elif case.get("kind") not in {"git", "check"}:
        ok = False
    if isinstance(case.get("headers"), dict):
        payload["headers"] = {key.lower(): val for key, val in case["headers"].items()}
    # A second pass also covers headers and callers with unnormalized synthetic data.
    summary = {"result": "passed" if ok else "failed"}
    if "status" in case:
        summary["status"] = case["status"]
    if case.get("reason"):
        summary["reason"] = _clean(case["reason"])
    if schema_errors:
        summary["schema_errors"] = schema_errors
    return summary, normalize(payload, "")


def valid_project_identity(origin, project_id_type, storage_type, count, latest):
    """Distinguish CE's numeric key from GitCrab's separate repository UUID."""
    if type(count) is not int or count <= 0 or not isinstance(latest, str):
        return False
    if origin == "ce":
        return (project_id_type == "bigint" and storage_type is None
                and re.fullmatch(r"[1-9][0-9]{13}", latest) is not None)
    if origin != "rust":
        return False
    if project_id_type == "uuid":
        return (storage_type is None and re.fullmatch(r"[1-9][0-9]{0,2}", latest) is not None
                and count <= int(latest) <= 400)
    return (project_id_type == "bigint" and storage_type == "uuid"
            and 403 <= 400 + count <= MAX_NATIVE_VERSION and latest == str(400 + count))


def valid_settings(witness):
    return (witness.get("pg_trgm") is True
            and all(type(witness.get(key)) is int and witness[key] >= 0 for key in SETTINGS_COUNTS))


def valid_details(witness, *, from_ce):
    details = witness.get("namespace_details")
    namespaces = witness.get("namespaces")
    return (type(details) is int and type(namespaces) is int and details > 0
            and (details <= namespaces if from_ce else details == namespaces))


def copy_error(label, witness):
    """Check the database origin and the cold Git copy before crediting replay."""
    if not isinstance(witness, dict) or not witness:
        return "Missing or malformed copy witness"
    if witness.get("git_contents_equal") is not True:
        return "Git copy not confirmed by git_contents_equal"
    for field in ("git_head_files", "tables", "projects", "issues", "merge_requests"):
        value = witness.get(field)
        if type(value) is not int or value <= 0:
            return f"Expected positive integer {field} in copy witness"

    if label not in ("B", "C"):
        return "Unknown copy origin"
    from_ce = label == "B"
    identity = {"project_storage_id_type", "rails_table_before", "migration_count",
                "migration_latest", "migration_successful"}
    details = any(key in witness for key in DETAILS_COUNTS)
    if details or identity.intersection(witness):
        if (not identity.issubset(witness) or witness["rails_table_before"] is not from_ce
                or witness["migration_successful"] is not True
                or not valid_project_identity("ce" if from_ce else "rust", witness.get("project_id_type"),
                                              witness["project_storage_id_type"], witness["migration_count"],
                                              witness["migration_latest"])):
            return "Wrong or incomplete project_id_type or migration history for copy origin"
    elif witness.get("project_id_type") != ("bigint" if from_ce else "uuid"):
        return "Wrong project_id_type for legacy copy origin"
    latest = witness.get("migration_latest")
    settings = any(key in witness for key in (*SETTINGS_COUNTS, "pg_trgm"))
    if (latest in SETTINGS_VERSIONS or details or settings) and not valid_settings(witness):
        return "Missing or invalid namespace settings counts or pg_trgm in copy witness"
    if not from_ce and details and latest not in DETAILS_VERSIONS:
        return "Unexpected namespace_details counts in copy witness"
    if (latest in DETAILS_VERSIONS or details) and not valid_details(witness, from_ce=from_ce):
        return "Missing or invalid namespace_details counts in copy witness"
    if witness.get("sqlx_table_before") is not (label == "C"):
        return "Wrong or missing sqlx_table_before for copy origin"
    foreign = "source_postgres" if from_ce else "sqlx_table_after"
    if foreign in witness:
        return f"Unexpected {foreign} for copy origin"
    if from_ce and type(witness.get("sqlx_table_after")) is not bool:
        return "Expected boolean sqlx_table_after in copy witness"
    versions = ("postgres",) if from_ce else ("postgres", "source_postgres")
    for field in versions:
        version = witness.get(field)
        if not isinstance(version, str) or not re.fullmatch(r"[1-9][0-9]{4,5}", version):
            return f"Expected PostgreSQL version string in {field}"
    return None


def _replay_copy_error(label, runs):
    witness = runs[label].get("witness")
    if reason := copy_error(label, witness):
        return reason
    if label == "B":
        # B carries the CE migration timestamp. The GitCrab version comes from C or its seed.
        copied = runs.get("C", {}).get("witness")
        runtime = runs.get("rust", {}).get("runtime")
        pg = runtime.get("postgres") if isinstance(runtime, dict) else None
        versions = (copied.get("migration_latest") if isinstance(copied, dict) else None,
                    pg.get("latest") if isinstance(pg, dict) else None)
        if any(v in SETTINGS_VERSIONS for v in versions) and not valid_settings(witness):
            return "Missing namespace settings counts or pg_trgm in CE copy witness"
        if any(v in DETAILS_VERSIONS for v in versions) and not valid_details(witness, from_ce=True):
            return "Missing namespace_details counts in CE copy witness"
    origin = "ce" if label == "B" else "rust"
    seed = runs.get(origin, {})
    if "runtime" not in seed:
        return None
    runtime = seed["runtime"]
    pg = runtime.get("postgres") if isinstance(runtime, dict) else None
    if (not isinstance(pg, dict) or runtime.get("origin") != origin
            or pg.get("projects") is not True or pg.get("successful") is not True
            or not valid_project_identity(origin, pg.get("project_id_type"), pg.get("project_storage_id_type"),
                                          pg.get("migrations"), pg.get("latest"))):
        return "Invalid runtime for copy origin"
    version = witness["postgres" if label == "B" else "source_postgres"]
    if (type(pg.get("server_version_num")) is not int or str(pg["server_version_num"]) != version
            or pg["project_id_type"] != witness["project_id_type"]
            or pg.get("project_storage_id_type") != witness.get("project_storage_id_type")
            or ("migration_count" in witness and
                (pg["migrations"], pg["latest"]) != (witness["migration_count"], witness["migration_latest"]))):
        return "Copy does not match the origin database"
    return None


def _pair(phase, runs, expected, differences):
    left, right = PAIRS[phase]
    a, b = runs.get(left, {}), runs.get(right, {})
    counts = dict(passed=0, failed=0, skipped=0, missing=0, blocked=0)
    cases = {}
    eligible = {label for label, run in ((left, a), (right, b))
                if run.get("started") is True
                and (phase != "replay" or not _replay_copy_error(label, runs))}
    ready = len(eligible) == 2
    for name in sorted(set(expected) | a.get("cases", {}).keys() | b.get("cases", {}).keys()):
        record = {}
        values = []
        for label, run in ((left, a), (right, b)):
            if label in eligible:
                record[label], value = _observation(name, run.get("cases", {}).get(name))
                values.append(value)
            else:
                record[label] = {"result": "blocked"}
        outcomes = {record[label]["result"] for label in (left, right)}
        before = len(differences)
        if ready and "skipped" not in outcomes:
            for delta in _diff(*values):
                differences.append({"phase": phase, "case": name, **delta})
        record["differences"] = len(differences) - before
        if not ready:
            result = "blocked"
        elif "missing" in outcomes:
            result = "missing"
        elif "skipped" in outcomes:
            result = "skipped"
        elif "failed" in outcomes or record["differences"]:
            result = "failed"
        else:
            result = "passed"
        counts[result] += 1
        cases[name] = {**record, "result": result}
    return {"left": left, "right": right, "ready": ready, "counts": counts, "cases": cases,
            "passed": ready and bool(cases) and counts["passed"] == len(cases)}


MR_ATTEMPTS = 3
_MR_TYPES = {"changes_count": "string", "prepared_at": "string", "diff_refs": "object"}
_MR_STATUSES = {
    "merge_status": ("unchecked", "checking", "cannot_be_merged_recheck", "can_be_merged", "cannot_be_merged"),
    "detailed_merge_status": (
        "approvals_syncing", "checking", "ci_must_pass", "ci_still_running", "commits_status", "conflict",
        "discussions_not_resolved", "draft_status", "jira_association_missing", "mergeable", "merge_request_blocked",
        "merge_time", "need_rebase", "not_approved", "not_open", "preparing", "requested_changes",
        "security_policy_pipeline_check", "security_policy_violations", "status_checks_must_pass", "unchecked",
        "locked_paths", "locked_lfs_files", "title_regex",
    ),
}


def _mr_statuses(row):
    return {key: row[key] if row.get(key) in known else "unknown" for key, known in _MR_STATUSES.items()}


def _settled(row):
    return (row["merge_status"] in ("can_be_merged", "cannot_be_merged")
            and row["detailed_merge_status"] not in ("unknown", "checking", "unchecked", "preparing",
                                                     "approvals_syncing", "ci_still_running", "not_open"))


def mr_observation(body):
    """Reduce one fresh, identity-checked response before any evidence is saved."""
    row = _mr_statuses(body)
    row.update({key: _typed(body.get(key, MISSING))["type"] for key in _MR_TYPES})
    refs = body.get("diff_refs")
    try:
        prepared = datetime.fromisoformat(body.get("prepared_at")).tzinfo is not None
    except (TypeError, ValueError):
        prepared = False
    ready = (prepared and _settled(row)
             and isinstance(body.get("changes_count"), str) and re.fullmatch(r"[0-9]+|1000\+", body["changes_count"])
             and isinstance(refs, dict) and refs.get("head_sha") == body.get("sha")
             and all(isinstance(refs.get(key), str) and re.fullmatch(r"[0-9a-f]{40}", refs[key])
                     and refs[key] != "0"*40 for key in ("base_sha", "head_sha", "start_sha")))
    return dict(row, state="ready" if ready else "pending")


def _mr_followup(attempts):
    if not isinstance(attempts, list) or not 1 <= len(attempts) <= MR_ATTEMPTS:
        raise ValueError("invalid MR observation count")
    result = []
    for attempt in attempts:
        state = attempt.get("state") if isinstance(attempt, dict) else None
        if state not in ("error", "timeout", "ready", "pending") or (result and result[-1]["state"] != "pending"):
            raise ValueError("invalid MR observation state")
        row = {"state": state}
        if state in ("ready", "pending"):
            row.update(_mr_statuses(attempt))
            for key in _MR_TYPES:
                if attempt.get(key) not in (*JSON_TYPES.values(), "missing"):
                    raise ValueError("invalid MR observation type")
                row[key] = attempt[key]
            if state == "ready" and (not _settled(row) or not _MR_TYPES.items() <= row.items()):
                raise ValueError("inconsistent MR observation")
        result.append(row)
    return result


def _preparation(run):
    cases = run.get("cases", {})
    early = cases.get("mr.read", {}).get("body")
    late = cases.get("mr.repeat", {}).get("body")
    if not isinstance(early, dict) or not isinstance(late, dict):
        return []
    # Only flag preparation fields. The requests use different actors and
    # a write in between, so a change in user-specific state is expected.
    if early.get("detailed_merge_status") != "preparing":
        return []
    return [k for k in (*_MR_TYPES, *_MR_STATUSES) if early.get(k) != late.get(k)]


def active_record_confirmed(run):
    return run.get("probes") == {"read": ["transaction completed"], "write": ["transaction completed"]}


def _run(run, phase):
    started = run.get("started")
    startup = "started" if started is True else "startup failed" if started is False else "blocked"
    counts = dict(passed=0, failed=0, skipped=0)
    if started is True:
        for name, case in run.get("cases", {}).items():
            counts[_observation(name, case)[0]["result"]] += 1
    errors = [_clean(error) for error in run.get("errors", [])]
    metrics = run.get("metrics", {}) if started is True else {}
    if run.get("phase", phase) != phase:
        errors.append(f"Expected {phase} evidence")
    if metrics and (metrics.get("samples", 0) <= 0 or metrics.get("failures", 0)):
        errors.append("Incomplete or failed performance samples")
    witness = run.get("witness")
    # Copy checks and isolated database probes can precede application startup.
    # They never count as completed workload assertions.
    return {"startup": startup, "counts": counts, "metrics": metrics, "errors": errors,
            "witness": normalize(witness, "") if isinstance(witness, dict) else {},
            "mr_preparation": _preparation(run),
            "upstream_checks": sum("upstream_schema" in c for c in run.get("cases", {}).values()),
            "probes": {op: [_clean(message) for message in messages]
                       for op, messages in (run.get("probes") or {}).items()}}


def _fixes(runs, pairs, differences):
    for name, run in runs.items():
        target = TARGETS[name]
        if run["startup"] == "startup failed":
            yield f"Resolve the startup error for {target} and retry on a fresh copy."
        elif run["startup"] == "blocked":
            yield f"Collect startup and workload evidence for {target}."
        elif run["errors"]:
            yield f"Resolve the recorded errors on {target}."
        if run["counts"]["failed"]:
            yield f"Review failed scenario assertions on {target}."
    for phase, pair in pairs.items():
        if pair["counts"]["missing"] or pair["counts"]["skipped"]:
            yield f"Complete skipped and missing cases in {phase}."
        if pair["ready"] and not pair["cases"]:
            yield f"Run the {phase} workload on both targets."
    seen = set()
    for delta in differences:
        key = (delta["phase"], delta["case"])
        if key not in seen and delta["path"]:
            seen.add(key)
            yield f"Reconcile {key[0]} / {key[1]} starting at {delta['path']}."


def _cell(value):
    if isinstance(value, float):
        value = f"{value:.2f}"
    return str(value).replace("|", r"\|").replace("\n", " ").replace("<", "&lt;")


def _literal(text):
    # JSON values may themselves contain pipes, markup or backticks.
    fence = "`" * (1 + max(map(len, re.findall(r"`+", text)), default=0))
    return fence + " " + text.replace("|", r"\|") + " " + fence


def _formatted(kind, value):
    if kind in ("missing", "null"):
        return kind
    if kind in ("array", "object") and len(value) > 120:
        value = value[:120] + "…"
    return f"{kind} {_literal(value)}"


def _appendix(differences):
    if not differences:
        return
    yield "\n## Appendix of response differences\n"
    yield ("Rows group cases with identical JSON Pointers and typed values. "
           "An empty pointer (`\"\"`) refers to the entire case. "
           "Only long objects and arrays are shortened. See `diff.json` for their full values.")
    for phase, (left, right) in PAIRS.items():
        rows = {}
        for delta in differences:
            if delta["phase"] != phase:
                continue
            values = tuple((side["type"], json.dumps(side.get("value"), ensure_ascii=False,
                                                     sort_keys=True, separators=(",", ":")))
                           for side in (delta["left"], delta["right"]))
            rows.setdefault((delta["path"], *values), []).append(delta["case"])
        if not rows:
            continue
        yield f"\n### {phase.capitalize()} differences\n"
        yield f"| Cases | JSON Pointer | {left} | {right} |"
        yield "|---|---|---|---|"
        for (path, a, b), names in sorted(rows.items()):
            pointer = _literal(path or '""')
            yield f"| {_cell(', '.join(names))} | {pointer} | {_formatted(*a)} | {_formatted(*b)} |"


def _diagnostics(runs):
    if any(run["upstream_checks"] for run in runs.values()):
        yield "\nUpstream JSON Schema checks performed per target — " + ", ".join(
            f"{k} {v['upstream_checks']}" for k, v in runs.items()) + "."
    for label, run in runs.items():
        if run["mr_preparation"]:
            yield f"\n**{label} MR preparation.** The first read reported `preparing`. " \
                  "The following fields changed by the later read after note creation and reopening. " \
                  + ", ".join(f"`{k}`" for k in run["mr_preparation"]) + \
                  ". Treat the early schema result and these timing-sensitive differences as provisional."
    copies = {label: run["witness"] for label, run in runs.items() if run["witness"]}
    if copies:
        yield "\n## Database copies\n"
        yield "| Field | " + " | ".join(copies) + " |"
        yield "|---|" + "---|" * len(copies)
        for field in sorted(set().union(*copies.values())):
            values = " | ".join(_cell(copy.get(field, "—")) for copy in copies.values())
            yield f"| {_cell(field)} | {values} |"
    if any(run["probes"] for run in runs.values()):
        yield "\n## ActiveRecord probes\n"
        yield ("These diagnostic transactions run separately from the application. "
               "Successful writes roll back. The results do not count toward replay coverage.")
        yield "\n| Target | Operation | Diagnostic result |"
        yield "|---|---|---|"
        for label, run in runs.items():
            for operation, messages in sorted(run["probes"].items()):
                message = ", ".join(messages) or "No result recorded"
                yield f"| {label} | {_cell(operation)} | {_cell(message)} |"


def _markdown(result):
    totals = result["totals"]
    blocked = [phase for phase, pair in result["pairs"].items() if not pair["ready"]]
    if blocked:
        verdict = " and ".join(blocked).capitalize() + " blocked"
    elif result["passed"]:
        verdict = "Recorded cases passed"
    elif totals["failed"]:
        verdict = "Compatibility checks failed"
    else:
        verdict = "Compatibility unverified"
    yield "# Direct database swap"
    yield f"\n**{verdict}.** GitCrab `{result['gitcrab']}` and GitLab CE {result['version']} `{result['ce']}`."
    evaluated = totals["passed"] + totals["failed"]
    if evaluated:
        yield f"\nPaired contracts evaluated **{evaluated}** · Failures **{totals['failed']}**"
    else:
        yield "\nNo paired contracts were evaluated."
    yield (f"\nStartup failures **{totals['startup_failed']}** · "
           f"Targets without startup evidence **{totals['startup_blocked']}**")
    if "binary_sha256" in result:
        yield f"\nGitCrab executable SHA-256 `{result['binary_sha256']}`, source changes `{result['source_dirty']}`."
        yield f"\nReference image `{result['image']}`. JSON checks use {result['schemas']}."
        yield "\nA compares two fresh installations. B starts GitCrab on the frozen CE copy. " \
              "C starts the CE web stack on a separate GitCrab copy. D summarizes these observations."
    yield "\n## Workload checks by target\n"
    yield "| Target | Startup | Executed | Passed | Failed | Skipped | Errors |"
    yield "|---|---|---:|---:|---:|---:|---:|"
    for label, run in result["runs"].items():
        counts = run["counts"]
        observed = "— | — | — | —"
        if run["startup"] == "started":
            executed = counts["passed"] + counts["failed"]
            observed = f"{executed} | {counts['passed']} | {counts['failed']} | {counts['skipped']}"
        yield f"| {label} · {TARGETS[label]} | {run['startup']} | {observed} | {len(run['errors'])} |"
    yield from _diagnostics(result["runs"])
    yield "\n## Paired contracts\n"
    yield ("Each case counts once. A failed assertion or a response difference fails a paired case. "
           "Skipped, missing and blocked cases prevent a pass. If a target cannot start, "
           "only its peer's individual results are available.")
    yield "\n| Phase | Pairing | Passed | Failed | Skipped | Missing | Blocked cases |"
    yield "|---|---|---:|---:|---:|---:|---:|"
    for phase, pair in result["pairs"].items():
        counts = pair["counts"]
        if not pair["ready"]:
            blocked = counts["blocked"] or "—"
            yield f"| {phase} | blocked | — | — | — | — | {blocked} |"
        else:
            state = "evaluated" if pair["cases"] else "no cases"
            yield (f"| {phase} | {state} | {counts['passed']} | {counts['failed']} | "
                   f"{counts['skipped']} | {counts['missing']} | {counts['blocked']} |")
    yield (f"\n`diff.json` contains {len(result['differences'])} differing paths. "
           "IDs, timestamps, local origins, hashes and sensitive fields are normalized.")
    for phase, pair in result["pairs"].items():
        left, right = pair["left"], pair["right"]
        yield f"\n### {phase.capitalize()}\n"
        if not pair["ready"]:
            unavailable = [label for label in (left, right) if result["runs"][label]["startup"] != "started"]
            if unavailable:
                yield f"Comparison blocked by unavailable targets ({', '.join(unavailable)}).\n"
            else:
                yield "Comparison blocked by unverified copies. See Errors.\n"
        if not pair["cases"]:
            yield "No paired cases recorded."
            continue
        yield f"| Case | {left} | {right} | Result | Differences |"
        yield "|---|---|---|---|---:|"
        for name, case in pair["cases"].items():
            columns = []
            for side in (left, right):
                outcome = case[side]
                summary = " ".join(_cell(outcome[key]) for key in ("result", "status", "reason")
                                   if key in outcome)
                if outcome.get("schema_errors"):
                    summary += " · Schema errors " + ", ".join(map(_cell, outcome["schema_errors"]))
                columns.append(summary)
            delta = case["differences"] if case["result"] not in ("blocked", "skipped") else "—"
            yield f"| {_cell(name)} | {columns[0]} | {columns[1]} | {case['result']} | {delta} |"
    yield "\n## Measurements\n"
    yield "Compare only successful runs with equal workloads and measurement scopes."
    yield "\n| Metric | ce | rust | B | C |"
    yield "|---|---|---|---|---|"
    metrics = [run["metrics"] for run in result["runs"].values()]
    for key in sorted(set().union(*metrics)):
        values = " | ".join(_cell(metric.get(key, "—")) for metric in metrics)
        yield f"| {_cell(key)} | {values} |"
    yield "\n## Errors\n"
    errors = [f"- {label} — {_cell(error)}" for label, run in result["runs"].items()
              for error in run["errors"]]
    yield from errors or ["No additional error messages recorded."]
    yield "\n## Next fixes\n"
    yield from [f"- {_cell(fix)}" for fix in result["next_fixes"]] or ["No observed differences."]
    yield from _appendix(result["differences"])


def report(data, outdir):
    """Write the human and machine reports and return the latter as a dictionary."""
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    differences = []
    raw = data["runs"]
    runs = {label: _run(raw.get(label, {}), phase) for phase, labels in PAIRS.items() for label in labels}
    for label in PAIRS["seed"]:
        if "mr_followup" in raw.get(label, {}):
            runs[label]["mr_followup"] = _mr_followup(raw[label]["mr_followup"])
    for label in PAIRS["replay"]:
        if runs[label]["startup"] == "started" and (reason := _replay_copy_error(label, raw)):
            runs[label]["errors"].append(reason)
    # Only the raw observations still include the seed runtime.
    if runs["B"]["startup"] != "blocked" and not _replay_copy_error("B", raw):
        runs["B"]["copy_witness_valid"] = True
    if runs["C"]["startup"] == "started" and not active_record_confirmed(raw["C"]):
        runs["C"]["errors"].append("ActiveRecord read and write probes must both complete")
    pairs = {phase: _pair(phase, raw, data.get("expected", {}).get(phase, []), differences)
             for phase in PAIRS}
    totals = {key: sum(pair["counts"][key] for pair in pairs.values())
              for key in ("passed", "failed", "skipped", "missing", "blocked")}
    totals["startup_failed"] = sum(run["startup"] == "startup failed" for run in runs.values())
    totals["startup_blocked"] = sum(run["startup"] == "blocked" for run in runs.values())
    result = {key: data[key] for key in ("gitcrab", "ce", "version")}
    result.update({k: data[k] for k in ("image", "binary_sha256", "source_dirty", "schemas") if k in data})
    result.update(runs=runs, pairs=pairs, totals=totals, differences=differences,
                  passed=all(pair["passed"] for pair in pairs.values())
                  and not any(run["errors"] for run in runs.values()),
                  next_fixes=list(_fixes(runs, pairs, differences)))
    (outdir / "diff.json").write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    (outdir / "compat_report.md").write_text("\n".join(_markdown(result)) + "\n", encoding="utf-8")
    return result


LEGACY_PROJECT_ERROR = "incompatible schema: projects.id is bigint, GitCrab requires UUID"
PROJECT_STORAGE_ERROR = LEGACY_PROJECT_ERROR + " storage_id and a verified migration history"
_CI_SIGNATURES = {
    "B": (
        ("errors", 'while executing migration 1: error returned from database: relation "projects" already exists',
         "projects_already_exists"),
        ("errors", LEGACY_PROJECT_ERROR, "projects_id_bigint"),
        ("errors", PROJECT_STORAGE_ERROR, "project_storage_and_history_required"),
    ),
    "C": (
        ("errors", "Rails unavailable, last HTTP status 502", "rails_502"),
        ("errors", "ActiveRecord::StatementInvalid", "statement_invalid"),
        ("errors", "PG::UndefinedTable", "undefined_table"),
        *(("errors", f'relation "{table}" does not exist', f"missing_{table}") for table in (
            "application_settings", "application_setting_terms", "appearances", "schema_migrations",
            "ar_internal_metadata", "features", "feature_gates", "users", "user_preferences",
            "organizations", "organization_settings", "organization_users", "organization_isolations",
            "namespaces", "namespace_settings", "routes", "redirect_routes", "plans", "gitlab_subscriptions",
        )),
        ("read", "column projects.path does not exist", "missing_projects_path"),
        ("write", "unknown attribute 'author_id' for SwapIssue", "unknown_issue_author"),
    ),
}
_CI_FIELDS = {"/body/" + name.replace(".", "/"): name for name in (
    "access_level", "visibility", "default_branch", "project_creation_level", "shared_runners_setting",
    "author.bot", "changes_count", "merge_status", "detailed_merge_status", "prepared_at", "diff_refs",
    "_links", "permissions", "jobs_enabled", "shared_runners_enabled", "repository_object_format",
    "permissions.group_access.notification_level", "permissions.project_access.notification_level",
)}
_CI_GROUP_CASES = {"groups.create", "groups.read"}
_CI_MR_CASES = {"mr.create", "mr.read", "mr.close", "mr.reopen", "mr.repeat"}
_CI_DETAIL_CASES = _CI_GROUP_CASES | {"projects.create", "projects.read", "projects.allowed", "projects.repeat",
                                      "groups.members"}
_CI_SHARED_FIELDS = (
    "description", "request_access_enabled", "auto_devops_enabled", "emails_disabled", "emails_enabled",
    "show_diff_preview_in_email", "max_artifacts_size", "lfs_enabled", "archived", "shared_with_groups",
    "runners_token",
)
_CI_GROUP_FIELDS = {"/body/" + name: name for name in (
    *_CI_SHARED_FIELDS, "kind", "pending_deletion", "permanent_deletion_date", "subgroup_creation_level",
    "share_with_group_lock", "mentions_disabled", "math_rendering_limits_enabled", "lock_math_rendering_limits_enabled",
    "crm_enabled", "resource_access_token_notify_inherited", "lock_resource_access_token_notify_inherited",
    "default_branch_protection", "default_branch_protection_defaults", "organization_id", "require_sha_for_merge",
    "lock_require_sha_for_merge", "require_two_factor_authentication", "require_two_factor_authentication_from_ancestor",
    "two_factor_grace_period", "prevent_sharing_groups_outside_hierarchy", "enabled_git_access_protocol",
    "projects", "shared_projects", "avatar_url", "marked_for_deletion_on", "step_up_auth_required_oauth_provider",
)}
_CI_PROJECT_FIELDS = {"/body/" + name.replace(".", "/"): name for name in (
    *_CI_SHARED_FIELDS, "auto_devops_deploy_strategy", "auto_cancel_pending_pipelines", "build_git_strategy",
    "ci_default_git_depth", "group_runners_enabled", "container_registry_enabled", "packages_enabled",
    "allow_merge_on_skipped_pipeline", "only_allow_merge_if_pipeline_succeeds", "remove_source_branch_after_merge",
    "issues_enabled", "merge_method", "_links.cluster_agents", "resolve_outdated_diff_discussions",
    "service_desk_enabled", "creator_id", "description_html", "printing_merge_request_link_enabled",
    "automatic_rebase_enabled", "enforce_auth_checks_on_uploads", "suggestion_commit_message", "merge_commit_template",
    "squash_commit_template", "issue_branch_template", "warn_about_potentially_unwanted_characters",
    "autoclose_referenced_issues", "forking_access_level", "analytics_access_level", "container_registry_access_level",
    "security_and_compliance_access_level", "environments_access_level", "feature_flags_access_level",
    "infrastructure_access_level", "monitor_access_level", "model_experiments_access_level", "model_registry_access_level",
    "package_registry_access_level", "ci_delete_pipelines_in_seconds", "resource_group_default_process_mode",
    "protect_merge_request_pipelines", "ci_display_pipeline_variables", "ci_skip_branch_pipelines_for_mrs",
    "can_create_merge_request_in", "mr_default_title_template", "container_expiration_policy", "import_status",
    "ci_config_path", "ci_id_token_sub_claim_components", "ci_job_token_scope_enabled",
    "ci_push_repository_for_job_token_allowed", "cicd_catalog_enabled", "import_error", "import_type", "import_url",
    "readme_url", "restrict_user_defined_variables", "runner_token_expiration_interval",
    "service_desk_address", "updated_at",
)}
_CI_CATEGORIES = {
    "/body/_links": "links", "/body/permissions": "permissions", "/headers": "headers", "/status": "status",
}


def _ci_codes(label, run):
    codes = []
    for source, signature, code in _CI_SIGNATURES.get(label, ()):
        messages = run["errors"] if source == "errors" else run["probes"].get(source)
        if type(messages) is list and signature in messages:
            codes.append(code)
    return sorted(codes)


def _ci_mr_field(name, node):
    value = node.get("value", MISSING) if isinstance(node, dict) else MISSING
    if (value is not MISSING and type(value) not in JSON_TYPES) or node != _typed(value):
        raise ValueError("invalid MR difference type")
    return node["type"] if name in _MR_TYPES else _mr_statuses({name: value})[name]


def _ci_fields(differences, failed):
    eligible = REST_CASES.intersection(failed)
    fields = {}
    mr_initial = {}
    for delta in differences:
        case, path, kind = delta["case"], delta["path"], delta["kind"]
        if delta["phase"] != "seed" or case not in eligible or kind not in ("type", "value", "missing"):
            continue
        if case in ("groups.members", "projects.members"):
            match = re.fullmatch(r"/body/[0-9]+/(access_level|avatar_url|created_at|locked|web_url)", path)
            if not match and case == "groups.members":
                match = re.fullmatch(r"/body/[0-9]+/(public_email|two_factor_enabled)", path)
            name = match[1] if match else None
        else:
            name = _CI_FIELDS.get(path)
            if not name and case in _CI_DETAIL_CASES:
                name = (_CI_GROUP_FIELDS if case in _CI_GROUP_CASES else _CI_PROJECT_FIELDS).get(path)
        if not name and case in _CI_DETAIL_CASES:
            name = next((category for prefix, category in _CI_CATEGORIES.items()
                         if path == prefix or path.startswith(prefix + "/")), "unknown")
        if not name:
            continue
        if case in _CI_MR_CASES and (name in _MR_TYPES or name in _MR_STATUSES):
            initial = mr_initial.setdefault(case, {})
            if name in initial or delta.get("left") == delta.get("right"):
                raise ValueError("ambiguous MR difference")
            initial[name] = {"ce": _ci_mr_field(name, delta.get("left")),
                             "rust": _ci_mr_field(name, delta.get("right"))}
        if kind == "missing":
            left = delta["left"]["type"] == "missing"
            if left == (delta["right"]["type"] == "missing"):
                raise ValueError("ambiguous missing field")
            kind = "missing_ce" if left else "missing_rust"
        fields.setdefault(case, {}).setdefault(kind, set()).add(name)
    labels = {case: {kind: sorted(names) for kind, names in changes.items()} for case, changes in fields.items()}
    return labels, mr_initial


def ci_summary(report):
    """Project the private comparison onto the fixed public CI fields."""
    counts = ("passed", "failed", "skipped")
    measures = ("rps", "p50_ms", "p95_ms", "p99_ms", "mean_mib", "peak_mib")

    def field(row, key, kind=dict):
        if type(row) is not dict or type(row.get(key)) is not kind:
            raise ValueError("invalid comparison field")
        return row[key]

    def numbers(row, names):
        result = {}
        for key in names:
            value = row.get(key)
            allowed = (int, float) if key in measures else (int,)
            if type(value) not in allowed or not 0 <= value < 2**63:
                raise ValueError("invalid comparison number")
            result[key] = value
        return result

    runs = {}
    for label in TARGETS:
        run = field(field(report, "runs"), label)
        startup = field(run, "startup", str)
        if startup not in ("started", "startup failed", "blocked"):
            raise ValueError("invalid comparison startup")
        metrics = field(run, "metrics")
        keys = (key for key in ("samples", "failures", *measures) if key in metrics)
        runs[label] = dict(startup=startup, counts=numbers(field(run, "counts"), counts),
                           metrics=numbers(metrics, keys), errors=len(field(run, "errors", list)))
        if (label == "B" and startup != "blocked" and run.get("copy_witness_valid") is True
                and not _replay_copy_error(label, report["runs"])):
            runs[label]["sqlx_table_after"] = field(run["witness"], "sqlx_table_after", bool)
        if codes := _ci_codes(label, run):
            runs[label]["codes"] = codes
        if label in PAIRS["seed"] and "mr_followup" in run:
            runs[label]["mr_followup"] = _mr_followup(run["mr_followup"])
    plan = json.loads(Path(__file__).with_name("cases.json").read_text())
    pairs = {}
    for phase in PAIRS:
        pair = field(field(report, "pairs"), phase)
        pairs[phase] = dict(counts=numbers(field(pair, "counts"), (*counts, "missing", "blocked")))
        if phase == "seed":
            cases = field(pair, "cases")
            pairs[phase]["failed_cases"] = [
                name for name in plan[phase] if name in cases and field(cases[name], "result", str) == "failed"
            ]
            fields, mr_initial = _ci_fields(field(report, "differences", list), pairs[phase]["failed_cases"])
            if fields:
                pairs[phase]["fields"] = fields
            if mr_initial:
                if (pair.get("left"), pair.get("right")) != PAIRS["seed"]:
                    raise ValueError("invalid MR comparison order")
                pairs[phase]["mr_initial"] = mr_initial
            no_deltas = [name for name in pairs[phase]["failed_cases"]
                         if name in _CI_DETAIL_CASES and field(cases[name], "differences", int) == 0]
            if no_deltas:
                pairs[phase]["no_deltas"] = no_deltas
        elif pair.get("ready") is False and pairs[phase]["counts"]["blocked"] and pair.get("cases"):
            cases = field(pair, "cases")
            for label in PAIRS[phase]:
                if runs[label]["startup"] != "started" or _replay_copy_error(label, report["runs"]):
                    continue
                observed = {}
                for name in plan[phase]:
                    if name in cases and field(cases[name], "result", str) == "blocked":
                        outcome = field(field(cases[name], label), "result", str)
                        if outcome in counts:
                            observed[name] = outcome
                if observed:
                    runs[label]["replay_cases"] = observed
    return dict(passed=field(report, "passed", bool), runs=runs, pairs=pairs)
