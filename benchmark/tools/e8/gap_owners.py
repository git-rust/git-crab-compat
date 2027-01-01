"""List repository-qualified E8 gap owners from prepared, offline inputs."""

import json
from pathlib import Path
import runpy


# One server key can span several workloads after the repository split.
COMPAT_ISSUES = {
    ("project_transfer_and_publication", "transfer of populated projects"): 36,
    ("project_transfer_and_publication", "Pages"): 45,
    ("project_transfer_and_publication", "import/export"): 53,
    ("instance_administration", "administrative changes beyond the default project limit"): 47,
    ("git_transport", "LFS"): 37,
    ("branch_tag_protection", "protected refs"): 37,
    ("planning_metadata", "boards"): 38,
    ("merge_requests", "merge requests"): 39,
    ("merge_requests", "reviews"): 39,
    ("project_content", "search"): 40,
    ("project_content", "wiki"): 40,
    ("project_content", "snippets"): 40,
    ("project_content", "attachments"): 40,
    ("project_content", "releases"): 45,
    ("deployment", "environments"): 45,
    ("integrations", "integrations"): 46,
    ("webhooks", "webhooks"): 46,
    ("notifications", "notifications"): 46,
    ("background_jobs", "background jobs"): 46,
}


def reconcile(gaps, followups):
    rows = {}
    for gap in gaps:
        if gap in rows:
            raise ValueError(f"duplicate E8 gap: {gap}")
        target = followups.get(gap, {})
        key, number = target.get("key"), target.get("issue")
        if number is not None:
            owner = f"git-rust/git-crab#{number}"
        else:
            issue = COMPAT_ISSUES.get((key, gap))
            owner = f"git-rust/git-crab-compat#{issue}" if issue is not None else None
        rows[gap] = {"key": key, "owner": owner}
    return rows


def report():
    here = Path(__file__).resolve().parent
    gaps = json.loads((here / "coverage.json").read_bytes())["missing"]
    server = runpy.run_path(str(here.parents[1] / "tests/compat/public_tracking.py"))
    followups = {gap: server["followup"](key) for gap, key in server["GAPS"].items()}
    return reconcile(gaps, followups)


if __name__ == "__main__":
    print(json.dumps(report(), indent=2))
