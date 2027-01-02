#!/usr/bin/env python3
"""Compare pinned FOSS DDL with a native SQLx bootstrap in a private PostgreSQL cluster."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import tempfile
from urllib.parse import quote

from snapshot import cluster, digest, require, sql

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
CE = "1d622aeef067af01274e9569ac3760c8c15c7e1d"
STRUCTURE = "3d3c22e67ba3c734aa181f7de0c762aff8cae0ee8279f3fd268dcbd619ae0aa8"
SETTINGS_COLUMNS = "593038073f837d66c4ed04874366e7e8537f8b924ff2ae7ad83b28beb85456c8"
# CE 19.6.2 inventory of the table, six columns, owned sequence, primary key and both indexes.
GATE_CATALOG = "76e15d7deffc2db3493f28b96c78a1d94506c7b06ea5f6c22bef251ad7feb8b2"
FEATURE_CATALOG = "60b8430ec83ace2ef71ead469cdc7679b63ccc552960b7e3bf11af2cb3c08c79"
NAMESPACE_CATALOG = "b30a68e5d469f5aa88dde49864e2d1c26d76ec35bd6519456abf14cf1d85527e"
FRAMEWORK_CATALOG = "919adca097e4b45a0e10f1c0a8df4d86d21c748f4c5c6e51adb95b4587e9724c"
DETAILS_CATALOG = "7d945fb29f63c7d65fe41a855b14818182c4d0bef877710524081693044a4ddb"
DETAILS_SYNC = "ff7235e3c6bc5eebf74d32371fd15b13979546a1e113f773e89d68af98929141"
DETAILS_TRIGGER = ("CREATE TRIGGER sync_namespace_details AFTER INSERT OR UPDATE OF description, deletion_marked_at "
                   "ON public.namespaces FOR EACH ROW EXECUTE FUNCTION forge_sync_namespace_details()")
# Physical inventory entries introduced or changed by 413, including the three existing namespace triggers.
PROJECT_NAMESPACE_CATALOG = "cdcc0128d6e7a664a8fdabc364d0b2b792c2f74353b4a4466c9222e2986152d8"
PROJECT_NAMESPACE_KEYS = (
    ("column", "public", "projects", "project_namespace_id"),
    ("constraint", "public", "projects", "check_fa75869cb1"),
    ("foreign_key", "public", "projects", "fk_6ca23af0a3"),
    ("index", "public", "projects", "index_projects_on_project_namespace_id"),
    ("function", "public", "", "forge_reserve_project_namespace()"),
    ("function", "public", "", "forge_sync_project_namespace()"),
    ("function", "public", "", "delete_associated_project_namespace()"),
    ("trigger", "public", "projects", "reserve_project_namespace"),
    ("trigger", "public", "projects", "Maintain_project_namespace"),
    ("trigger", "public", "projects", "trigger_delete_project_namespace_on_project_delete"),
    ("constraint", "public", "namespaces", "namespaces_kind_check"),
    ("constraint", "public", "namespaces", "namespaces_path_check"),
    ("constraint", "public", "namespaces", "namespaces_traversal_ids_check"),
    ("trigger", "public", "namespaces", "namespace_path"),
    ("trigger", "public", "namespaces", "namespace_route"),
    ("trigger", "public", "namespaces", "sync_namespace_settings"),
)
PROJECT_NAMESPACES_VALID = """
SELECT NOT EXISTS (
    SELECT FROM public.namespaces n
    FULL JOIN public.projects p ON p.project_namespace_id=n.id
    LEFT JOIN public.namespace_settings s ON s.namespace_id=n.id
    LEFT JOIN public.namespace_details d ON d.namespace_id=n.id
    LEFT JOIN public.namespaces parent ON parent.id=p.namespace_id
    LEFT JOIN public.namespace_routes r ON r.project_id=p.storage_id
    WHERE d.namespace_id IS NULL
       OR (n.kind IN ('user','group')) IS DISTINCT FROM (s.namespace_id IS NOT NULL)
       OR (n.kind='project') IS DISTINCT FROM (p.id IS NOT NULL)
       OR (p.id IS NOT NULL AND (
           parent.kind NOT IN ('user','group') OR parent.full_path IS DISTINCT FROM p.owner
           OR n.parent_id IS DISTINCT FROM p.namespace_id OR n.path IS DISTINCT FROM p.path
           OR n.full_path IS DISTINCT FROM p.owner||'/'||p.path
           OR n.name IS DISTINCT FROM coalesce(p.name,p.path) OR n.visibility IS DISTINCT FROM p.visibility
           OR n.traversal_ids IS DISTINCT FROM parent.traversal_ids||n.id
           OR n.description IS DISTINCT FROM CASE WHEN NOT p.description_is_null THEN p.description END
           OR d.description IS DISTINCT FROM n.description
           OR r.full_path IS DISTINCT FROM n.full_path OR r.namespace_id IS NOT NULL
           OR EXISTS (SELECT FROM public.namespace_routes route WHERE route.namespace_id=n.id)
       ))
)"""
ISSUE_NAMESPACE_CATALOG = "1d86dc32de1f00921e626d164b2644283b5d26f91c9fd8c619496113ddf350a8"
ISSUE_NAMESPACE_KEYS = (
    ("column", "public", "issues", "namespace_id"),
    ("constraint", "public", "issues", "check_c33362cd43"),
    ("foreign_key", "public", "issues", "fk_c78fbacd64"),
    ("index", "public", "issues", "index_issues_on_namespace_id_iid_unique"),
    ("function", "public", "", "issue_project_pair()"),
    ("trigger", "public", "issues", "assign_issue_namespace_guard"),
    ("trigger", "public", "issues", "assign_issue_project"),
)
ISSUE_NAMESPACES_VALID = """
SELECT NOT EXISTS (
    SELECT FROM public.issues i
    LEFT JOIN public.projects p ON p.id=i.project_id AND p.storage_id=i.project_storage_id
                              AND p.project_namespace_id=i.namespace_id
    WHERE p.id IS NULL
)"""
ARCHIVE_410 = "4a51f056ecc5a427d4372b3699be5457dd10b509333b70c2ae136c9818d9cb73"
ARCHIVE_411 = "cd7e9e32d0b1b60c500a952385a89d8321c8170e8ee569714d196b039a0bffd1"
BACKGROUND = {
    "batched_migration": ("ac3c8cb33f0b586e590470368cea4e40fdf04cc26c90063829de7fe594a01b45",
                          {0: "paused", 1: "active", 3: "finished", 4: "failed", 5: "finalizing", 6: "finalized"}),
    "batched_job": ("ff13e5353b46e44ea88701006217badba914653d29e0737bb4785b4bf5a91b9c",
                    {0: "pending", 1: "running", 2: "failed", 3: "succeeded"}),
}
KEY = ("kind", "schema", "relation", "object")
BASELINE_SOURCES = {
    401: dict(source="migrations/0401_schema.sql",
              sha384="658bf3cffea7ddd406ddac8880806c178b229761e50532c88aebe0d85522df913e58dd9c7f6d8e527f0c0a0857c80ff0"),
    402: dict(source="migrations/0402_integrity.sql",
              sha384="c56b0bf338ec79bbc5e1e8ef963edd3c432052daa3531262472af1d73ff2263f43a867c9fb3356b9300bb667c7a602ae"),
    403: dict(source="migrations/0403_defaults.sql",
              sha384="7401453f64fb1aeb28ccd0eafb10398e441e0e821b69132f92fdfcaeb9f407755e2bf6def03a3169f3c0b3c15f796cd4"),
}
SETTINGS_SOURCES = BASELINE_SOURCES | {
    404: dict(source="migrations/0404_application_settings.sql",
              sha384="e79fd9294ebc3f991c3c372e1c4a5e5d62ff173f973a50d22c4fd7b8ee981d2c49dc2298f01665bfd76a9fd446e4150a"),
}
REFERENCE_SOURCES = SETTINGS_SOURCES | {
    405: dict(source="migrations/0405_project_references.sql",
              sha384="3b7e8481513ecd27402b375e6470ec901ea2b3255f66b524cc78c8f96320567ae3b68ab668bf815a87a80cccf9064c53"),
}
GROUP_LINK_SOURCES = REFERENCE_SOURCES | {
    406: dict(source="migrations/0406_project_group_links.sql",
              sha384="99f607c4602e3b1a646c1d145ebafd7a8caa379158b6a75e5dddf6cf478c36c1e8a6390fd6f4c36e54bb18788383b1b1"),
}
INTEGRATION_SOURCES = GROUP_LINK_SOURCES | {
    407: dict(source="migrations/0407_integration_project_id.sql",
              sha384="82607ed2021f1aa27aed3d7088a6389ccfe4dcb38866e994e07892062d5d47862878fbc185ad8d804a04af3fa21047a0"),
}
ISSUE_SOURCES = INTEGRATION_SOURCES | {
    408: dict(source="migrations/0408_issue_projects.sql",
              sha384="1d1d29d08e51e8531205b27465ccc8ca03e4097529cf9786ee7f1589a20180521e780564185c2f250c3b56b5de35fd5e"),
}
GATE_SOURCES = ISSUE_SOURCES | {
    409: dict(source="migrations/0409_feature_gates.sql",
              sha384="84e5433b5fb76216bfe8459c9702e34942efcbca87c15b99369b4521ffc7aea1c632ca4c41b2c764b2bcee0910a49a18"),
}
NAMESPACE_SOURCES = GATE_SOURCES | {
    410: dict(source="migrations/0410_namespace_settings.sql",
              sha384="81cea0bc986c91c6c57fb70fc43e824e20550add020e42784312e61a64bd56eef258374a0bd276223dfaac935445f73a"),
}
ARCHIVE_SOURCES = NAMESPACE_SOURCES | {
    411: dict(source="migrations/0411_group_archived.sql",
              sha384="a801f986db0db70d3c38cc75780a9fc9309dfc9f1f52ef6d34499130a8eb46b24ea8c1b43bf63b6fff54776daee77aaa"),
}
DETAILS_SOURCES = ARCHIVE_SOURCES | {
    412: dict(source="migrations/0412_namespace_details.sql",
              sha384="9f9593f2e98cb4d273f94c250c1bbff37025339af8b6af1318269aff9339efb3440c214018e4ffc6e0cc91386a87fcc6"),
}
PROJECT_NAMESPACE_SOURCES = DETAILS_SOURCES | {
    413: dict(source="migrations/0413_project_namespaces.sql",
              sha384="492cc0b409fe77000d8a6520796bbc894e9c38a6390aef60c81a80a1375d95d29ce8fe6b1380a976d3b7c3be0d98ed7d"),
}
FEATURE_SOURCES = PROJECT_NAMESPACE_SOURCES | {
    414: dict(source="migrations/0414_features.sql",
              sha384="d6ec4f3ac6868299f1e3995378cc531834b0a6c607862812c570df7d382214ef3219be0eeeb4f806a544e281d0d1289f"),
}
ISSUE_NAMESPACE_SOURCES = FEATURE_SOURCES | {
    415: dict(source="migrations/0415_issue_namespaces.sql",
              sha384="a39bb65713580c9316edd61a76fb538eb2f5ce842ebc8dec00c4c805115a8c8818fc4bb2d6593a9e195c4c0f981648bf"),
}
PROJECT_PROFILES = {f"baseline_401_{max(sources)}": sources for sources in
                    (BASELINE_SOURCES, SETTINGS_SOURCES, REFERENCE_SOURCES, GROUP_LINK_SOURCES,
                     INTEGRATION_SOURCES, ISSUE_SOURCES, GATE_SOURCES, NAMESPACE_SOURCES, ARCHIVE_SOURCES,
                     DETAILS_SOURCES, PROJECT_NAMESPACE_SOURCES, FEATURE_SOURCES, ISSUE_NAMESPACE_SOURCES)}
# Candidates for data-level checks. These are not assertions of semantic equivalence.
LEGACY_PROJECTS = (
    ("projects.id", "projects.id", "project lookup", "internal key type"),
    ("projects.id", "projects.api_id", "project lookup", "external id translation"),
    ("projects.path", "projects.name", "project routing", "namespace and slug reconstruction"),
)
BASELINE_PROJECTS = (
    ("projects.id", "projects.id", "project lookup", "public project number"),
    ("projects.id", "projects.storage_id", "project lookup", "internal issue parent key"),
    ("projects.path", "projects.path", "project routing", "namespace and slug reconstruction"),
    ("projects.name", "projects.name", "project lookup", "display name"),
    ("issues.author_id", "issues.author_id", "issue creation", "author number"),
)
MAPPING = (
    ("namespaces.path", "namespaces.path", "group routing", "ancestor scope"),
    ("users.id", "accounts.api_id", "author attribution", "user id translation"),
    ("issues.project_id", "issues.project_id", "issue lookup", "parent key type"),
    ("issues.author_id", "issues.author", "issue creation", "user id to username"),
    ("issues.iid", "issues.iid", "issue lookup", "project-local numbering"),
    ("resource_milestone_events.action", "resource_events.action", "milestone history", "enum encoding"),
)
PROBES = {
    "shared.project_id": "SELECT id FROM public.projects",
    "shared.issue_iid": "SELECT id,iid,title FROM public.issues",
    "B.projects.uuid": "SELECT id FROM public.projects WHERE id=$1::uuid",
    "B.projects.api_id": "SELECT api_id FROM public.projects",
    "B.issues.author": "SELECT author FROM public.issues",
    "B.resource_events": "SELECT author,action,milestone_state FROM public.resource_events",
    "C.projects.bigint": "SELECT id FROM public.projects WHERE id=$1::bigint",
    "C.projects.path": "SELECT path FROM public.projects",
    "C.issues.author_id": "SELECT author_id FROM public.issues",
    "C.resource_milestone_events": "SELECT user_id,action,state FROM public.resource_milestone_events",
}
PROJECT_PROBES = PROBES | {
    "B.projects.uuid": "SELECT id FROM public.forge_projects WHERE id=$1::uuid",
    "B.projects.api_id": "SELECT api_id FROM public.forge_projects",
}


def baseline_profile(expected):
    return next((profile for profile, sources in PROJECT_PROFILES.items() if expected == sources), None)


def project_baseline(expected):
    """Choose project keys from the pinned SQLx sources before inspecting either database."""
    if expected and max(expected) <= 400:
        return False
    require(baseline_profile(expected) is not None, "unsupported SQLx project history")
    return True


def project_profile(env, expected=None):
    """Resolve the installed project layout only on the client's disposable database."""
    key, storage, rows = json.loads(run_sql(env, b"""
        SELECT json_build_array(
            id.atttypid::regtype::text,
            CASE WHEN s.attnotnull THEN s.atttypid::regtype::text
                 WHEN s.attnum IS NOT NULL THEN 'nullable' END,
            (SELECT json_agg(json_build_array(version,success,encode(checksum,'hex')) ORDER BY version)
             FROM public._sqlx_migrations))
        FROM pg_class p JOIN pg_attribute id ON id.attrelid=p.oid
        LEFT JOIN pg_attribute s ON s.attrelid=p.oid AND s.attname='storage_id' AND NOT s.attisdropped
        WHERE p.oid='public.projects'::regclass AND p.relkind IN ('r','p') AND p.relpersistence='p'
          AND id.attname='id' AND NOT id.attisdropped AND id.attnotnull"""))
    if not isinstance(rows, list) or not rows:
        raise ValueError("missing applied project history")
    if expected is not None:
        project_baseline(expected)
        require(not check_history(expected, rows), "unexpected SQLx history")
    if (key, storage) == ("uuid", None):
        if not all(0 < version <= 400 and success is True for version, success, _ in rows):
            raise ValueError("unexpected legacy project history")
        return "legacy_0239"
    if (key, storage) == ("bigint", "uuid"):
        for profile, sources in PROJECT_PROFILES.items():
            if not check_history(sources, rows):
                return profile
    raise ValueError("project identity or baseline mismatch")


def project_relation(env, expected=None):
    return "public.projects" if project_profile(env, expected) == "legacy_0239" else "public.forge_projects"


def git(repo, *args, data=b""):
    env = dict(PATH=os.environ["PATH"], LC_ALL="C", GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0",
               GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_OPTIONAL_LOCKS="0")
    result = subprocess.run(["git", "--no-lazy-fetch", "--no-replace-objects", "-C", repo, *args],
                            env=env, input=data, capture_output=True, timeout=90)
    require(result.returncode == 0, "missing local Git objects")
    return result.stdout


def blobs(repo, revision, paths):
    entries = git(repo, "ls-tree", "-r", revision, "--", *paths).decode().splitlines()
    files = []
    for row in entries:
        mode, kind, oid, path = row.split(maxsplit=3)
        if path.endswith("/.gitkeep"):
            continue
        require(mode == "100644" and kind == "blob", "unexpected migration entry")
        files.append((oid, path))
    require(files, "no migration sources")
    result = git(repo, "cat-file", "--batch", data=b"".join(k.encode()+b"\n" for k, _ in files))
    offset = 0
    for oid, path in files:
        end = result.index(b"\n", offset)
        header = result[offset:end].decode().split()
        require(header[:2] == [oid, "blob"], "missing migration blob")
        offset = end + 1 + int(header[2])
        yield path, result[end+1:offset]
        offset += 1
    require(offset == len(result), "unexpected batch data")


def sources(ce_repo, candidate):
    require(re.fullmatch("[0-9a-f]{40}", candidate), "expected full candidate revision")
    structure = git(ce_repo, "cat-file", "blob", CE+":db/structure.sql")
    require(digest(structure) == STRUCTURE and git(ce_repo, "cat-file", "blob", CE+":VERSION").strip()
            == b"19.6.2", "unexpected CE release or structure")
    rails = defaultdict(dict)
    for path, content in blobs(ce_repo, CE, ["db/migrate", "db/post_migrate", "db/schema_migrations"]):
        version = Path(path).name.split("_")[0]
        require(re.fullmatch("[0-9]{14}", version), "unknown migration file")
        row = rails[version]
        if path.startswith("db/schema_migrations/"):
            require("marker" not in row and re.fullmatch(rb"[0-9a-f]{64}", content.strip()), "invalid Rails marker")
            # GitLab::Database::SchemaMigrations::Migrations hashes the version, not the Ruby source.
            row["marker"] = content.strip().decode()
            require(row["marker"] == digest(version.encode()), "Rails marker drift")
        else:
            require("source" not in row, "duplicate Rails migration version")
            row.update(source=path, sha256=digest(content))
    require(rails and all(row.keys() == {"source", "marker", "sha256"} for row in rails.values()),
            "incomplete Rails source inventory")
    return structure, dict(rails), native_sources(candidate)


def native_sources(candidate):
    require(re.fullmatch("[0-9a-f]{40}", candidate), "expected full candidate revision")
    expected = {}
    for path, content in blobs(ROOT / "server", candidate, ["migrations"]):
        version = int(Path(path).name.split("_")[0])
        require(path.endswith(".sql") and version not in expected, "unknown or duplicate SQLx version")
        expected[version] = dict(source=path, sha384=hashlib.sha384(content).hexdigest())
    return expected


def run_sql(env, statement, *, allow_failure=False):
    result = subprocess.run(["psql", "-XAtq", "-v", "ON_ERROR_STOP=1", "-v", "VERBOSITY=sqlstate"],
                            input=statement, env=env, cwd=env["HOME"], capture_output=True, timeout=180)
    if result.returncode:
        code = re.search(rb"ERROR:\s+([0-9A-Z]{5})\b", result.stderr)
        require(code and allow_failure, "catalog query failed")
        return code[1].decode()
    return "prepared" if allow_failure else result.stdout


def inventory(env):
    raw = run_sql(env, (HERE / "schema_inventory.sql").read_bytes())
    indexed = {}
    for line in raw.splitlines():
        *path, facts = json.loads(line)
        key = tuple(path)
        require(len(key) == len(KEY) and key not in indexed and isinstance(facts, dict), "bad catalog identity")
        indexed[key] = facts
    require(("database", "", "", "") in indexed, "missing database facts")
    return indexed


def check_settings(expected, rows):
    """Bind the physical application_settings projection to the pinned SQLx history."""
    relation = ("public", "application_settings")
    if 404 not in expected:
        require(not any(key[1:3] == relation for key in rows), "unexpected application_settings")
        return
    table = rows.get(("table", *relation, ""), {})
    columns = sorted((name, facts.get("type"), facts.get("nullable"))
                     for (kind, ns, rel, name), facts in rows.items()
                     if kind == "column" and (ns, rel) == relation)
    require(table.get("kind") == "r" and table.get("persistence") == "p"
            and digest(json.dumps(columns, separators=(",", ":")).encode()) == SETTINGS_COLUMNS,
            "application_settings column mismatch")


def check_project_fk(rows, table, name, child, parent):
    fk = rows.get(("foreign_key", "public", table, name), {})
    definition = f"FOREIGN KEY ({child}) REFERENCES projects({parent}) ON DELETE CASCADE"
    require(fk.get("type") == "f" and fk.get("validated") is True and fk.get("definition") == definition,
            f"{table}.{child} foreign key mismatch")


def catalog_digest(entries):
    return digest(json.dumps(sorted(entries), sort_keys=True, separators=(",", ":")).encode())


def check_relation(rows, name, fingerprint):
    """Include all physical columns, keys, constraints, indexes and the owned sequence."""
    entries = [(key, facts) for key, facts in rows.items()
               if key[1] == "public" and key[2] in (name, name + "_id_seq")]
    if fingerprint is None:
        require(not entries, f"unexpected {name}")
    else:
        require(catalog_digest(entries) == fingerprint, f"{name} catalog mismatch")


def check_catalog(expected, rows):
    if 401 in expected:
        for name in ("projects", "issues"):
            pk = rows.get(("constraint", "public", name, name + "_pkey"), {})
            require(pk.get("type") == "p" and pk.get("validated") is True
                    and pk.get("definition") == "PRIMARY KEY (id)", f"{name}.id primary key mismatch")
        for name, version, nullable in (("badges", 405, True), ("deploy_tokens", 405, True),
                                        ("pages_deployments", 405, False), ("snippets", 405, True),
                                        ("project_group_links", 406, False), ("integrations", 407, True),
                                        ("issues", 408, False)):
            kind, parent = ("bigint", "id") if version in expected else ("uuid", "storage_id")
            table = rows.get(("table", "public", name, ""), {})
            column = rows.get(("column", "public", name, "project_id"), {})
            require(table.get("kind") == "r" and table.get("persistence") == "p"
                    and column.get("type") == kind and column.get("nullable") is nullable,
                    f"{name}.project_id column mismatch")
            check_project_fk(rows, name, name + "_project_id_fkey", "project_id", parent)
        key = ("column", "public", "issues", "project_storage_id")
        if 408 in expected:
            storage = rows.get(key, {})
            require(storage.get("type") == "uuid" and storage.get("nullable") is False,
                    "issues.project_storage_id column mismatch")
            check_project_fk(rows, "issues", "issues_project_storage_id_fkey", "project_storage_id", "storage_id")
            check_project_fk(rows, "issues", "issues_project_pair_fkey",
                             "project_id, project_storage_id", "id, storage_id")
        else:
            require(key not in rows, "unexpected issues.project_storage_id")
        check_relation(rows, "feature_gates", GATE_CATALOG if 409 in expected else None)
        check_relation(rows, "namespace_settings", NAMESPACE_CATALOG if 410 in expected else None)
        check_relation(rows, "compliance_management_frameworks", FRAMEWORK_CATALOG if 410 in expected else None)
        if 410 in expected:
            require(("extension", "public", "", "pg_trgm") in rows, "missing public.pg_trgm")
            archive = rows.get(("function", "public", "", "forge_group_archived(group_id bigint)"))
            require(archive == dict(kind="f", result="boolean",
                                    definition_sha256=ARCHIVE_411 if 411 in expected else ARCHIVE_410),
                    "forge_group_archived definition mismatch")
        check_relation(rows, "namespace_details", DETAILS_CATALOG if 412 in expected else None)
        if 412 in expected:
            sync = rows.get(("function", "public", "", "forge_sync_namespace_details()"))
            require(sync == dict(kind="f", result="trigger", definition_sha256=DETAILS_SYNC),
                    "forge_sync_namespace_details definition mismatch")
            trigger = rows.get(("trigger", "public", "namespaces", "sync_namespace_details"))
            require(trigger == dict(enabled="O", definition=DETAILS_TRIGGER), "sync_namespace_details trigger mismatch")
        if 413 in expected:
            entries = [(key, rows.get(key)) for key in PROJECT_NAMESPACE_KEYS]
            require(catalog_digest(entries) == PROJECT_NAMESPACE_CATALOG, "projects.project_namespace_id catalog mismatch")
        else:
            require(("column", "public", "projects", "project_namespace_id") not in rows,
                    "unexpected projects.project_namespace_id")
        check_relation(rows, "features", FEATURE_CATALOG if 414 in expected else None)
        if 415 in expected:
            entries = [(key, rows.get(key)) for key in ISSUE_NAMESPACE_KEYS]
            require(catalog_digest(entries) == ISSUE_NAMESPACE_CATALOG, "issues.namespace_id catalog mismatch")
        else:
            require(("column", "public", "issues", "namespace_id") not in rows, "unexpected issues.namespace_id")
    check_settings(expected, rows)


def check_project_namespaces(env):
    require(sql(env, PROJECT_NAMESPACES_VALID).strip() == b"t", "projects.project_namespace_id integrity mismatch")


def check_issue_namespaces(env):
    require(sql(env, ISSUE_NAMESPACES_VALID).strip() == b"t", "issues.namespace_id integrity mismatch")


def check_empty_feature_gates(env):
    require(sql(env, "SELECT EXISTS (SELECT FROM public.feature_gates)").strip() == b"f",
            "feature_gates populated on fresh bootstrap")


def check_empty_features(env):
    require(sql(env, "SELECT EXISTS (SELECT FROM public.features)").strip() == b"f",
            "features populated on fresh bootstrap")


def compare(ce, rust):
    totals = defaultdict(Counter)
    changes = []
    for key in sorted(ce.keys() | rust.keys()):
        left, right = ce.get(key), rust.get(key)
        if left is None or right is None:
            result = "ce_only" if right is None else "rust_only"
            fields = []
        else:
            fields = sorted(k for k in left.keys() | right.keys()
                            if k not in left or k not in right or type(left[k]) != type(right[k]) or left[k] != right[k])
            result = "changed" if fields else "same_projection"
        totals[key[0]][result] += 1
        if result != "same_projection":
            changes.append(dict(zip(KEY, key, strict=True)) | dict(status=result, fields=fields))
    return dict(totals=dict(totals), changes=changes)


def map_fields(ce, rust, *, baseline=False):
    def column(rows, name):
        return rows.get(("column", "public", *name.split(".")), {})

    projects = BASELINE_PROJECTS if baseline else LEGACY_PROJECTS
    mappings = []
    for left, right, scenario, impact in projects + MAPPING:
        source, target = column(ce, left), column(rust, right)
        mappings.append(dict(ce=left, rust=right, ce_type=source.get("type"), rust_type=target.get("type"),
                             ce_nullable=source.get("nullable"), rust_nullable=target.get("nullable"),
                             scenario=scenario, review=impact, state="unverified"))
    return mappings


def check_issue_attribution(ce, rust, *, baseline=False):
    """Check populated snapshot projections for the ID-preserving mapping only."""
    def number(value):
        require(type(value) is int and value > 0, "invalid issue mapping ID")
        return value

    def projection(rows, native):
        projects, authors, issues = {}, {}, {}
        for row in rows["projects"]:
            key = row.get("storage_id" if native and baseline else "id")
            if native:
                require(isinstance(key, str) and key, "missing native project key")
            require(key not in projects, "duplicate project key")
            projects[key] = number(row.get("api_id" if native and not baseline else "id"))
        require(len(set(projects.values())) == len(projects), "duplicate public project ID")
        for row in rows["accounts" if native else "users"]:
            uid, name = number(row["api_id" if native else "id"]), row["username"]
            key = name if native else uid
            require(isinstance(name, str) and name and key not in authors, "ambiguous issue author")
            authors[key] = (uid, name)
        require(len({uid if native else name for uid, name in authors.values()}) == len(authors),
                "ambiguous issue author")
        paired = native and baseline and any("project_storage_id" in row for row in rows["issues"])
        for row in rows["issues"]:
            project = row["project_id"] if native else number(row["project_id"])
            if paired:
                storage = row.get("project_storage_id")
                require(isinstance(storage, str) and projects.get(storage) == number(project),
                        "changed issue project")
                project = storage
            author = row["author"] if native else number(row["author_id"])
            require(project in projects and author in authors, "unresolved issue relationship")
            if native and baseline:
                require(number(row.get("author_id")) == authors[author][0], "changed issue author")
            key = (projects[project], number(row["iid"]))
            require(key not in issues, "duplicate issue in project")
            issues[key] = authors[author]
        require(issues, "empty issue snapshot")
        return issues

    expected, actual = projection(ce, False), projection(rust, True)
    require(expected.keys() == actual.keys(), "changed project or issue IID")
    require(expected == actual, "changed issue author")


def check_history(expected, applied):
    actual = {}
    for version, success, checksum in applied:
        require(type(version) is int and version not in actual, "ambiguous SQLx history")
        actual[version] = (success, checksum)
    failures = []
    for version in sorted(expected.keys() | actual.keys()):
        if version not in actual or version not in expected:
            kind = "missing" if version not in actual else "unknown"
        elif actual[version][0] is not True:
            kind = "failed"
        elif actual[version][1] != expected[version]["sha384"]:
            kind = "checksum"
        else:
            continue
        failures.append(dict(version=version, problem=kind, scenario="SQLx bootstrap"))
    return failures


def probe(env, queries=PROBES):
    return {name: run_sql(env, f"BEGIN READ ONLY; PREPARE shape AS {query}; ROLLBACK;".encode(),
                           allow_failure=True) for name, query in queries.items()}


def sqlx_history(env):
    return json.loads(sql(env, """SELECT coalesce(json_agg(json_build_array(version,success,encode(checksum,'hex'))
                              ORDER BY version),'[]'::json) FROM public._sqlx_migrations"""))


def background_sources(ce_repo):
    models = {}
    for model, (pin, states) in BACKGROUND.items():
        path = f"lib/gitlab/database/background_migration/{model}.rb"
        body = git(ce_repo, "cat-file", "blob", CE+":"+path)
        declarations = re.findall(rb"^ +state :(\w+), value: (\d+)$", body, re.M)
        require(digest(body) == pin and [(int(n), name.decode()) for name, n in declarations] == list(states.items()),
                "unreviewed background migration model")
        models[model] = dict(source=path, sha256=pin, states=states)
    return models


def background_history(env, rails):
    """Inspect one frozen CE copy without exporting identifiers, arguments or job metrics."""
    require(sql(env, "SHOW transaction_read_only").strip() == b"on", "background catalog is writable")
    observation = json.loads(run_sql(env, b"""
        BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
        SET LOCAL search_path = pg_catalog;
        WITH linked AS (
            SELECT m.status AS parent, j.status AS job, count(*) AS n
            FROM public.batched_background_migration_jobs j
            LEFT JOIN public.batched_background_migrations m ON m.id=j.batched_background_migration_id
            GROUP BY m.status, j.status
        )
        SELECT json_build_object(
            'ledger',(SELECT coalesce(json_agg(encode(sha256(convert_to(version,'UTF8')),'hex')), '[]')
                      FROM public.schema_migrations),
            'migrations',(SELECT coalesce(json_agg(json_build_array(status,
                           encode(sha256(convert_to(queued_migration_version,'UTF8')),'hex'))), '[]')
                          FROM public.batched_background_migrations),
            'jobs',(SELECT coalesce(json_agg(json_build_array(parent,job,n)), '[]') FROM linked));
        ROLLBACK;
    """))
    return summarize_background(observation, rails)


def summarize_background(observation, rails):
    markers = {row["marker"] for row in rails.values()}
    applied = set(observation["ledger"])
    migrations, versions, jobs = Counter(), Counter(), Counter()
    parent_states = BACKGROUND["batched_migration"][1]
    job_states = BACKGROUND["batched_job"][1]
    # BatchedMigration.unfinished excludes only these two states, including during a hold.
    terminal = ("finished", "finalized")
    for status, marker in observation["migrations"]:
        migrations[parent_states.get(status, "unknown")] += 1
        if marker is None:
            versions["unspecified"] += 1
        elif marker not in markers:
            versions["outside_source"] += 1
        elif marker not in applied:
            versions["missing_from_ledger"] += 1
        else:
            versions["source_and_ledger"] += 1
    unsettled = orphaned = 0
    for parent, status, count in observation["jobs"]:
        job = job_states.get(status, "unknown")
        jobs[job] += count
        if parent is None:
            orphaned += count
        elif parent_states.get(parent) in terminal and job != "succeeded":
            unsettled += count
    unfinished = sum(n for state, n in migrations.items() if state not in terminal)
    risks = []
    if unfinished:
        risks.append("batched_background_migrations.status unfinished")
    if unsettled:
        risks.append("batched_background_migration_jobs.status not succeeded under terminal parent")
    if orphaned:
        risks.append("batched_background_migration_jobs.batched_background_migration_id missing parent")
    if versions["missing_from_ledger"]:
        risks.append("batched_background_migrations.queued_migration_version missing from schema_migrations")
    return dict(schema_migrations=len(observation["ledger"]), matching_markers=len(applied & markers),
                background_rows=migrations.total(), migrations=migrations, unfinished=unfinished,
                queued_versions=versions, jobs=jobs, terminal_unsettled_jobs=unsettled,
                orphan_jobs=orphaned, risks=risks)


def bootstrap(env, structure, binary):
    sql(env, "CREATE DATABASE ce_catalog TEMPLATE template0")
    sql(env, "CREATE DATABASE rust_catalog TEMPLATE template0")
    ce = dict(env, PGDATABASE="ce_catalog")
    rust = dict(env, PGDATABASE="rust_catalog")
    try:
        run_sql(ce, b"SET check_function_bodies=off; SET client_min_messages=warning;\n"+structure)
        dsn = "postgresql://lab_admin@localhost/rust_catalog?host="+quote(env["PGHOST"], safe="")+"&sslmode=disable"
        result = subprocess.run([binary, "create-user", "schematester"], env=dict(rust, DATABASE_URL=dsn),
                                cwd=env["HOME"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=180)
        require(result.returncode == 0, "clean SQLx bootstrap failed")
    finally:
        # Flush the local DDL before read-only inspection. Thousands of relation files
        # can exceed the tiny snapshot fixture's shutdown grace, even on a failed load.
        run_sql(env, b"CHECKPOINT;")
    for item in (ce, rust):
        sql(env, f"ALTER DATABASE {item['PGDATABASE']} SET default_transaction_read_only TO on")
        require(sql(item, "SHOW transaction_read_only").strip() == b"on", "catalog is writable")
    return ce, rust


def project_allocation(env, field, sequence):
    """Predict an owned bigint allocator on a frozen database without consuming an ID."""
    require(field in ("id", "api_id"), "unknown project key")
    if sequence is None:
        return None, None, "missing owned sequence"
    require(re.fullmatch(r"public[.][a-z0-9_]+", sequence), "unexpected project sequence")
    # Ownership survives a serial default being changed or dropped. Inspect the expression
    # under a fixed search path, without evaluating it. Identity uses an internal dependency.
    next_id, occupied, risk = json.loads(sql(env, f"""
        BEGIN READ ONLY;
        SET LOCAL search_path = pg_catalog;
        WITH allocation AS (
            SELECT CASE
                WHEN ((dep.deptype='i' AND a.attidentity IN ('a','d')) OR
                      (dep.deptype='a' AND a.attidentity='' AND
                       pg_get_expr(d.adbin,d.adrelid)=format('nextval(%L::regclass)',s.seqrelid::regclass::text)))
                     IS NOT TRUE THEN 'allocator mismatch'
                WHEN a.atttypid<>'bigint'::regtype OR s.seqincrement<>1 OR s.seqcache<>1 OR s.seqcycle
                     THEN 'unsupported sequence policy'
                WHEN x.is_called AND x.last_value>=s.seqmax THEN 'sequence exhausted'
                END AS risk,
                CASE WHEN NOT x.is_called THEN x.last_value
                     WHEN x.last_value<s.seqmax THEN x.last_value+1 END AS candidate
            FROM {sequence} x CROSS JOIN pg_sequence s
            JOIN pg_depend dep ON dep.classid='pg_class'::regclass AND dep.objid=s.seqrelid
                AND dep.refclassid='pg_class'::regclass AND dep.deptype IN ('a','i')
            JOIN pg_attribute a ON a.attrelid=dep.refobjid AND a.attnum=dep.refobjsubid
            LEFT JOIN pg_attrdef d ON d.adrelid=a.attrelid AND d.adnum=a.attnum
            WHERE s.seqrelid='{sequence}'::regclass AND a.attrelid='public.projects'::regclass AND a.attname='{field}'
        )
        SELECT json_build_array(CASE WHEN risk IS NULL THEN candidate END,
            CASE WHEN risk IS NULL THEN EXISTS(
                SELECT FROM public.projects p WHERE p.{field}=allocation.candidate) END, risk)
        FROM allocation;
        ROLLBACK;"""))
    return next_id, occupied, risk


def scope(env, field, *, parent="id"):
    """Check project-scoped IDs without calling nextval or treating empty data as tested."""
    dual = parent == ("id", "storage_id")
    require((field, parent) in (("id", "id"), ("api_id", "id"), ("id", "storage_id")) or (field == "id" and dual),
            "unknown project key")
    match = "p.id=i.project_id AND p.storage_id=i.project_storage_id" if dual else f"p.{parent}=i.project_id"
    orphan = "p.id IS NULL" if dual else f"i.project_id IS NOT NULL AND p.{parent} IS NULL"
    require(sql(env, "SHOW transaction_read_only").strip() == b"on", "project catalog is writable")
    facts = json.loads(sql(env, f"""
        BEGIN READ ONLY;
        SET LOCAL search_path = pg_catalog;
        WITH scopes AS (SELECT project_id,iid,count(*) AS n FROM public.issues
                        WHERE iid IS NOT NULL GROUP BY project_id,iid)
        SELECT json_build_object(
            'projects',(SELECT count(*) FROM public.projects),
            'null_ids',(SELECT count(*) FROM public.projects WHERE {field} IS NULL),
            'duplicate_ids',(SELECT count(*) FROM (SELECT {field} FROM public.projects
                             WHERE {field} IS NOT NULL GROUP BY {field} HAVING count(*)>1) duplicates),
            'issues',(SELECT count(*) FROM public.issues),
            'orphans',(SELECT count(*) FROM public.issues i LEFT JOIN public.projects p ON {match} WHERE {orphan}),
            'duplicate_iids',(SELECT count(*) FROM scopes WHERE n>1),
            'iids_in_multiple_projects',(SELECT count(*) FROM
                (SELECT iid FROM scopes GROUP BY iid HAVING count(DISTINCT project_id)>1) x),
            'sequence',pg_get_serial_sequence('public.projects','{field}'),
            'maximum',(SELECT max({field}) FROM public.projects));
        ROLLBACK;"""))
    facts["next"], facts["occupied"], problem = project_allocation(env, field, facts["sequence"])
    facts["risks"] = []
    if facts["null_ids"]:
        facts["risks"].append(f"projects.{field} null")
    if facts["duplicate_ids"]:
        facts["risks"].append(f"projects.{field} duplicate")
    if facts["duplicate_iids"]:
        facts["risks"].append("issues.project_id+iid duplicate in project")
    if facts["orphans"]:
        facts["risks"].append("issues.project_id missing parent")
    if problem:
        facts["risks"].append(f"projects.{field} {problem}")
    elif facts["maximum"] is not None and facts["next"] <= facts["maximum"]:
        facts["risks"].append(f"projects.{field} sequence behind allocation")
    return facts


def experiment(ce_repo, candidate, binary, binary_sha256):
    with binary.open("rb") as stream:
        require(hashlib.file_digest(stream, "sha256").hexdigest() == binary_sha256, "candidate binary mismatch")
    structure, rails, expected = sources(ce_repo, candidate)
    baseline = project_baseline(expected)
    queries = PROJECT_PROBES if baseline else PROBES
    models = background_sources(ce_repo)
    implementation = [HERE / name for name in ("schema.py", "schema_inventory.sql", "snapshot.py")]
    metadata = dict(ce=CE, version="19.6.2", structure_sha256=STRUCTURE, candidate=candidate,
                    driver=git(ROOT, "rev-parse", "HEAD").decode().strip(), binary_sha256=binary_sha256,
                    driver_clean=not git(ROOT, "status", "--porcelain", "--", *implementation),
                    driver_files={p.name: digest(p.read_bytes()) for p in implementation},
                    migrations_tree=git(ROOT / "server", "rev-parse", candidate+":migrations").decode().strip())
    with tempfile.TemporaryDirectory(prefix="d02-") as scratch, cluster(Path(scratch)) as env:
        ce, rust = bootstrap(env, structure, binary)
        catalogs = [inventory(item) for item in (ce, rust)]
        check_catalog(expected, catalogs[1])
        if 413 in expected:
            check_project_namespaces(rust)
        if 415 in expected:
            check_issue_namespaces(rust)
        if 409 in expected:
            for item in (ce, rust):
                check_empty_feature_gates(item)
                if 414 in expected:
                    check_empty_features(item)
        parent = ("id", "storage_id") if 408 in expected else "storage_id"
        native = scope(rust, "id", parent=parent) if baseline else scope(rust, "api_id")
        integrity = dict(ce=scope(ce, "id"), rust=native)
        prepared = {side: probe(item, queries) for side, item in (("ce", ce), ("rust", rust))}
        applied = sqlx_history(rust)
        background = background_history(ce, rails)
    ce_counts = {k: background[k] for k in ("schema_migrations", "background_rows")}
    migrations = dict(rails_source=rails, ce_ddl_only=ce_counts, deployed_rails_state="unknown",
                      background_models=models, ce_ddl_background=background,
                      sqlx_expected=expected, sqlx_applied=applied, sqlx_errors=check_history(expected, applied))
    comparison = compare(*catalogs)
    comparison.update(metadata=metadata, mapping_version=2 if baseline else 1,
                      mappings=map_fields(*catalogs, baseline=baseline),
                      sql_shapes=queries, read_only_prepare=prepared, integrity=integrity, behavior="not_measured")
    return comparison, migrations, catalogs


def save(out, result):
    comparison, migrations, catalogs = result
    out.mkdir(mode=0o700)
    for name, obj in (("comparison", comparison), ("migrations", migrations)):
        with (out / (name+".json")).open("x") as stream:
            json.dump(obj, stream, indent=2, sort_keys=True)
    for name, rows in zip(("ce", "rust"), catalogs, strict=True):
        with (out / (name+".jsonl")).open("x") as stream:
            for key, facts in sorted(rows.items()):
                stream.write(json.dumps([*key, facts], sort_keys=True)+"\n")
    background = migrations["ce_ddl_background"]
    print(json.dumps(dict(metadata=comparison["metadata"], totals=comparison["totals"],
                          ce_ddl_background=background, deployed_rails_state=migrations["deployed_rails_state"],
                          sqlx_count=len(migrations["sqlx_applied"]), sqlx_errors=migrations["sqlx_errors"],
                          behavior=comparison["behavior"]), sort_keys=True))
    return int(bool(migrations["sqlx_errors"] or background["risks"])
               or any(item["risks"] for item in comparison["integrity"].values()))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--ce-source", type=Path, required=True)
    cli.add_argument("--candidate", required=True)
    cli.add_argument("--binary", type=Path, required=True)
    cli.add_argument("--binary-sha256", required=True)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args()
    args.ce_source = args.ce_source.resolve()
    args.out = args.out.absolute()
    parent = args.out.parent
    if (args.out.exists() or args.out.is_symlink() or parent.resolve() != parent
            or parent.stat().st_uid != os.getuid() or parent.stat().st_mode & 0o022
            or any(args.out.is_relative_to(path) for path in (ROOT.parent, (ROOT / "server").resolve(), args.ce_source))):
        cli.error("choose a new destination outside all source checkouts with a private parent")
    def interrupt(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupt)
    raise SystemExit(save(args.out, experiment(args.ce_source, args.candidate, args.binary.resolve(),
                                              args.binary_sha256)))
