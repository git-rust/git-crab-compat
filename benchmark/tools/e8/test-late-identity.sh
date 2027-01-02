#!/usr/bin/env bash
# Exercise the reverse driver with a socket-only PostgreSQL source and a separate CE model.
set -euo pipefail
umask 077
root=$(mktemp -d /tmp/e8-identity.XXXXXXXX)
unset PGOPTIONS PGSERVICE PGSERVICEFILE PGHOSTADDR E8_LAB_SLOT
export PGTZ=UTC PGHOST=$root PGPORT=18539 PGUSER=bench PGDATABASE=postgres
export FBASE=$root/fixture CHECKPOINT=$root/point E7_LABEL=e712345678
export CE_REVERSE_CONTAINER=model CE_REVERSE_URL=http://127.0.0.1:3457
cleanup() {
    if [[ -f $root/db/postmaster.pid ]]; then
        pg_ctl -D "$root/db" -m fast -w stop >/dev/null || return 1
    fi
    rm -rf -- "$root"
}
trap cleanup EXIT
mkdir "$FBASE" "$root/driver"
cp tools/e8/reverse/{late-identity.sh,late-identity.sql,fetches.sh,env.sh,schema.sh,slot.sh} "$root/driver"
cat >> "$root/driver/env.sh" <<'ENV'
target_sql() { PGOPTIONS= psql -XqAt -v ON_ERROR_STOP=1 -d model "$@"; }
docker() {
    case "$*" in
        'port model 8080/tcp') echo 127.0.0.1:3457 ;;
        'exec model cat /var/opt/gitlab/e8-324-original/db.oid') cat "$PGHOST/db.oid" ;;
        *) return 2 ;;
    esac
}
ENV
driver=$root/driver/late-identity.sh
initdb -D "$root/db" -U bench --auth-host=reject --auth-local=trust --locale=C.UTF-8 >/dev/null
pg_ctl -D "$root/db" -o "-h '' -k $root -p $PGPORT" -w -l "$root/log" start >/dev/null
src() { psql -XqAt -v ON_ERROR_STOP=1 "$@"; }
offline=0
ce() {
    if ((offline)); then
        echo 'Unexpected reconnect to CE' >&2
        return 1
    fi
    src -d model "$@"
}
[[ $(src -c "SHOW data_directory") == "$root/db" && -z $(src -c "SHOW listen_addresses") ]]
reject() {
    if bash "$driver" "$1" >"$root/stdout" 2>"$root/error"; then
        echo "Unexpected acceptance of $2 in $1" >&2
        exit 1
    fi
}
src <<'SQL'
CREATE DATABASE model;
CREATE TABLE _sqlx_migrations(version int, success boolean);
INSERT INTO _sqlx_migrations VALUES(320,true);
SQL
bash "$driver" verify
src -c 'UPDATE _sqlx_migrations SET version=388'
reject import 'future schema'
legacy=true
native_projects=projects
if [[ -f migrations/0403_defaults.sql ]]; then legacy=false; native_projects=forge_projects; fi
src -v legacy="$legacy" <<'SQL'
UPDATE _sqlx_migrations SET version=387;
\if :legacy
CREATE TABLE accounts(username text PRIMARY KEY, api_id bigint UNIQUE, blocked boolean DEFAULT false);
CREATE TABLE namespaces(id bigint PRIMARY KEY, kind text, personal_owner text, parent_id bigint, full_path text,
                        deletion_marked_at timestamptz);
CREATE TABLE projects(id uuid PRIMARY KEY, api_id bigint, namespace_id bigint, owner text, name text);
CREATE TABLE members(project_id uuid, username text, role text, expires_at date, created_at timestamptz);
CREATE TABLE instance_settings(singleton boolean);
INSERT INTO instance_settings VALUES(true);
BEGIN;
\i migrations/0364_project_member_creator.sql
\i migrations/0369_account_current_sign_in.sql
\i migrations/0371_account_last_sign_in.sql
\i migrations/0372_account_confirmation_instant.sql
\i migrations/0373_account_syntax_highlighting.sql
\i migrations/0378_account_last_activity.sql
\i migrations/0386_group_shared_runners.sql
\i migrations/0387_project_shared_runners.sql
COMMIT;
\else
-- The identity model assigns synthetic IDs and intentionally mutates them.
-- Use the baseline columns and defaults without its generated IDs or routes.
BEGIN;
\i migrations/0401_schema.sql
\i migrations/0402_integrity.sql
\i migrations/0403_defaults.sql
CREATE SCHEMA fixture;
ALTER DATABASE postgres SET search_path = fixture, public;
SET search_path = fixture, public;
CREATE TABLE fixture.accounts (LIKE public.accounts INCLUDING DEFAULTS);
ALTER TABLE accounts ALTER COLUMN token_digest SET DEFAULT 'token',
    ALTER COLUMN created_at SET DEFAULT '2025-01-01';
CREATE TABLE fixture.namespaces (LIKE public.namespaces INCLUDING DEFAULTS);
ALTER TABLE namespaces ALTER COLUMN path SET DEFAULT 'fixture', ALTER COLUMN name SET DEFAULT 'Fixture',
    ALTER COLUMN traversal_ids SET DEFAULT '{}';
SELECT pg_get_viewdef('public.forge_projects'::regclass) AS projection \gset
CREATE TABLE fixture.projects (LIKE public.projects INCLUDING DEFAULTS);
CREATE VIEW fixture.forge_projects WITH (security_invoker=true) AS :projection
ALTER TABLE fixture.projects RENAME TO project_rows;
CREATE VIEW fixture.projects AS TABLE fixture.forge_projects;
CREATE TABLE fixture.members (LIKE public.members INCLUDING DEFAULTS);
CREATE TABLE fixture.membership_requests (LIKE public.membership_requests INCLUDING DEFAULTS INCLUDING IDENTITY);
CREATE TABLE fixture.gitlab_account_imports (LIKE public.gitlab_account_imports INCLUDING DEFAULTS);
CREATE TABLE fixture.gitlab_repository_import_projects (LIKE public.gitlab_repository_import_projects);
COMMIT;
\endif
INSERT INTO accounts(username,api_id) VALUES('owner',1),('developer',2),('reporter',3),('outsider',4);
UPDATE accounts SET current_sign_in_at='2026-03-03 02:00:00.123456+02',
    last_sign_in_at='2026-03-01 00:01:02+00',last_activity_on='2026-03-03',
    account_confirmed_at='2025-11-12 08:55:22.765432+00',color_scheme_id=7 WHERE username='owner';
UPDATE accounts SET current_sign_in_at='2026-02-01 01:02:03+00',sign_ins_tracked_from_creation=false
    WHERE username='developer';
UPDATE accounts SET current_sign_in_at='2026-02-10 03:00:00+00',last_sign_in_at='2026-02-10 03:00:00+00'
    WHERE username='reporter';
INSERT INTO namespaces(id,kind,personal_owner,full_path) SELECT api_id+10,'user',username,username FROM accounts;
INSERT INTO namespaces(id,kind,full_path,deletion_marked_at) VALUES(15,'group','e712345678-team-deletion_scheduled-15',now());
INSERT INTO projects(id,api_id,namespace_id,owner,name) SELECT md5(i::text)::uuid,i+100,11,'owner','e712345678-'||kind
    FROM (VALUES(1,'git'),(2,'registry'),(3,'ui'),(4,'ci')) p(i,kind);
INSERT INTO members SELECT p.id,a.username,CASE WHEN a.api_id=2 THEN 'writer' ELSE 'reader' END,NULL,
    timestamptz '2026-03-01 00:00:00.123456+00'+(p.api_id+a.api_id)*interval '1 minute',
    CASE WHEN a.api_id=2 THEN 1 WHEN p.api_id=101 THEN 2 END
    FROM projects p CROSS JOIN accounts a WHERE p.api_id<=102 AND a.api_id IN (2,3);
SQL
src > "$FBASE/map.json" <<'SQL'
SELECT jsonb_build_object('version',1,'users',(SELECT jsonb_object_agg(username,api_id+40) FROM accounts),
  'projects',(SELECT jsonb_object_agg(id,jsonb_build_object('id',api_id+100,'api_id',api_id,'namespace',51,
     'path',owner||'/'||name,'kind',name)) FROM projects));
SQL
echo '{"source":15,"target":55,"source_path":"e712345678-team-deletion_scheduled-15","target_path":"e712345678-team-deletion_scheduled-55"}' > "$FBASE/group.map"
src -v map="$(<"$FBASE/map.json")" -v g="$(<"$FBASE/group.map")" > "$FBASE/relations.json" <<'SQL'
SELECT jsonb_build_object('version',1,'group',:'g'::jsonb,
  'users',(SELECT jsonb_agg(jsonb_build_object('source',jsonb_build_object('name',username,'id',api_id,'namespace',api_id+10),
         'target',jsonb_build_object('id',api_id+40,'namespace',api_id+50))) FROM accounts),
  'projects',(SELECT jsonb_agg(jsonb_build_object('source',jsonb_build_object('uuid',id,'namespace',11,'path',owner||'/'||name),
         'target',(:'map'::jsonb->'projects'->id::text)||jsonb_build_object('project_namespace',api_id+200))) FROM projects));
SQL
ce <<'SQL'
CREATE TABLE users(id bigint PRIMARY KEY,username text,state text DEFAULT 'active',admin boolean DEFAULT false,
    current_sign_in_at timestamp,last_sign_in_at timestamp,sign_in_count int DEFAULT 0,confirmed_at timestamp,
    last_activity_on date,color_scheme_id bigint DEFAULT 1,encrypted_password text DEFAULT 'unchanged',updated_at timestamp);
INSERT INTO users(id,username,confirmed_at) VALUES(41,'owner','2026-10-25'),(42,'developer','2026-10-24'),
    (43,'reporter','2026-10-23'),(44,'outsider',NULL);
CREATE TABLE namespaces(id bigint PRIMARY KEY,owner_id bigint,type text,parent_id bigint,path text,state int DEFAULT 0,
    shared_runners_enabled boolean DEFAULT true,allow_descendants_override_disabled_shared_runners boolean DEFAULT false,
    request_access_enabled boolean NOT NULL DEFAULT true);
INSERT INTO namespaces(id,owner_id,type,path) SELECT id+10,id,'User',username FROM users;
INSERT INTO namespaces(id,type,path,state) VALUES(55,'Group','e712345678-team-deletion_scheduled-55',2);
CREATE TABLE projects(id bigint PRIMARY KEY, namespace_id bigint, project_namespace_id bigint,path text,
    shared_runners_enabled boolean DEFAULT true,updated_at timestamp DEFAULT '2025-11-15',
    request_access_enabled boolean NOT NULL DEFAULT true,remove_source_branch_after_merge boolean);
INSERT INTO projects(id,namespace_id,project_namespace_id,path)
    SELECT i+200,51,i+300,'e712345678-'||kind FROM (VALUES(1,'git'),(2,'registry'),(3,'ui'),(4,'ci')) p(i,kind);
INSERT INTO namespaces(id,type,parent_id,path) SELECT project_namespace_id,'Project',namespace_id,path FROM projects;
CREATE TABLE project_ci_cd_settings(project_id bigint UNIQUE NOT NULL,group_runners_enabled boolean NOT NULL DEFAULT true,
    skip_branch_pipelines_for_mrs boolean NOT NULL DEFAULT false);
INSERT INTO project_ci_cd_settings(project_id) SELECT id FROM projects;
CREATE TABLE application_settings(default_syntax_highlighting_theme int,shared_runners_enabled boolean);
INSERT INTO application_settings VALUES(1,true);
CREATE TABLE members(id bigint PRIMARY KEY,source_type text,source_id bigint,user_id bigint,member_namespace_id bigint,
    access_level int,expires_at date,state int DEFAULT 0,created_by_id bigint,created_at timestamp,requested_at timestamp);
INSERT INTO members SELECT p.id*100+u.id,'Project',p.id,u.id,p.project_namespace_id,
   CASE WHEN u.id=42 THEN 30 ELSE 20 END,NULL,0,41,'2026-10-26'
   FROM projects p CROSS JOIN users u WHERE p.id<=202 AND u.id IN(42,43);
SQL
echo "1-$E7_LABEL" >"$FBASE/version"
echo '{}' >"$FBASE/fetches.source"
src -c 'CREATE DATABASE e8_324_previous_gitlab ALLOW_CONNECTIONS false' \
    -c 'CREATE DATABASE e8_324_previous_registry ALLOW_CONNECTIONS false'
src -c "SELECT CASE WHEN datname='e8_324_previous_registry' THEN 'registry' ELSE 'gitlabhq_production' END,oid
    FROM pg_database WHERE datname IN ('e8_324_previous_gitlab','e8_324_previous_registry') ORDER BY 1" >"$root/db.oid"
CE_REVERSE_URL=http://127.0.0.1:3458 reject import 'wrong CE port'
src -c 'ALTER DATABASE e8_324_previous_registry ALLOW_CONNECTIONS true'
reject import 'unfenced registry'
driver=$root/driver/fetches.sh reject import 'fetch import with unfenced registry'
grep -Fq 'parked CE databases' "$root/error"
src -c 'ALTER DATABASE e8_324_previous_registry ALLOW_CONNECTIONS false'
[[ ! -e $FBASE/late-identity.started && ! -e $FBASE/fetches.receipt ]]
reject verify 'no receipt'
# A late mismatch must roll back earlier profile changes. A retry cannot reinitialize.
ce -c 'UPDATE members SET member_namespace_id=301 WHERE id=20243'
mkdir "$root/bad"
cp "$FBASE"/{map.json,relations.json,group.map,version} "$root/bad/"
FBASE=$root/bad reject import 'wrong target member namespace'
[[ $(ce -c 'SELECT current_sign_in_at IS NULL AND color_scheme_id=1 FROM users WHERE id=41') == t ]]
ce -c 'UPDATE members SET member_namespace_id=302 WHERE id=20243'
FBASE=$root/bad reject import 'interrupted first import'
mkdir "$root/unconfirmed"
cp "$FBASE"/{map.json,relations.json,group.map,version} "$root/unconfirmed/"
ce -c 'UPDATE users SET confirmed_at=NULL WHERE id=41'
FBASE=$root/unconfirmed reject import 'unconfirmed target with known source confirmation'
[[ $(ce -c 'SELECT confirmed_at IS NULL FROM users WHERE id=41') == t ]]
ce -c "UPDATE users SET confirmed_at='2026-10-25' WHERE id=41"
bash "$driver" import
[[ $(ce -c 'SELECT count(*) FROM users WHERE updated_at IS NULL') == 4 ]]
[[ $(ce -c "SELECT count(*) FROM users WHERE sign_in_count=0 AND encrypted_password='unchanged'") == 4 ]]
[[ $(ce -c "SELECT current_sign_in_at,last_sign_in_at,confirmed_at,last_activity_on,color_scheme_id FROM users WHERE id=41") == \
    '2026-03-03 00:00:00.123456|2026-03-01 00:01:02|2025-11-12 08:55:22.765432|2026-03-03|7' ]]
[[ $(ce -c 'SELECT current_sign_in_at,last_sign_in_at,confirmed_at FROM users WHERE id=42') == '2026-02-01 01:02:03||2026-10-24 00:00:00' ]]
[[ $(ce -c 'SELECT current_sign_in_at=last_sign_in_at FROM users WHERE id=43') == t ]]
[[ $(ce -c 'SELECT confirmed_at,last_activity_on FROM users WHERE id=44') == '|' ]]
[[ $(ce -c 'SELECT created_by_id,created_at,access_level FROM members WHERE id=20143') == '42|2026-03-01 01:44:00.123456|20' ]]
[[ $(ce -c 'SELECT created_by_id IS NULL FROM members WHERE id=20243') == t ]]
[[ $(ce -c "SELECT count(*) FROM projects WHERE updated_at='2025-11-15'") == 4 ]]
digest() {
    ce -c 'SELECT u FROM users u ORDER BY id; SELECT m FROM members m ORDER BY id;
           SELECT p FROM projects p ORDER BY id; SELECT n FROM namespaces n ORDER BY id;
           SELECT s FROM project_ci_cd_settings s ORDER BY project_id;' | sha256sum
}
before=$(digest)
bash "$driver" import
bash "$driver" verify
[[ $(digest) == "$before" ]]
drift() {
    local state
    "$1" -c "$2"
    state=$(digest)
    reject import "$2"
    reject verify "$2"
    [[ $(digest) == "$state" ]]
    "$1" -c "$3"
}
drift ce 'UPDATE users SET current_sign_in_at=NULL WHERE id=41' "UPDATE users SET current_sign_in_at='2026-03-03 00:00:00.123456' WHERE id=41"
drift ce 'UPDATE users SET last_sign_in_at=current_sign_in_at WHERE id=42' 'UPDATE users SET last_sign_in_at=NULL WHERE id=42'
drift ce 'UPDATE users SET sign_in_count=1 WHERE id=43' 'UPDATE users SET sign_in_count=0 WHERE id=43'
drift ce 'UPDATE users SET confirmed_at=NULL WHERE id=42' "UPDATE users SET confirmed_at='2026-10-24' WHERE id=42"
drift ce 'UPDATE users SET last_activity_on=current_date WHERE id=44' 'UPDATE users SET last_activity_on=NULL WHERE id=44'
drift ce 'UPDATE users SET color_scheme_id=1 WHERE id=41' 'UPDATE users SET color_scheme_id=7 WHERE id=41'
drift ce 'UPDATE members SET created_by_id=41 WHERE id=20143' 'UPDATE members SET created_by_id=42 WHERE id=20143'
drift ce 'UPDATE members SET id=333 WHERE id=20143' 'UPDATE members SET id=20143 WHERE id=333'
drift ce 'UPDATE members SET access_level=30 WHERE id=20143' 'UPDATE members SET access_level=20 WHERE id=20143'
drift ce "UPDATE members SET created_at=created_at+interval '1 microsecond'" "UPDATE members SET created_at=created_at-interval '1 microsecond'"
drift ce 'UPDATE namespaces SET parent_id=52 WHERE id=301' 'UPDATE namespaces SET parent_id=51 WHERE id=301'
drift ce 'UPDATE namespaces SET shared_runners_enabled=false WHERE id=51' 'UPDATE namespaces SET shared_runners_enabled=true WHERE id=51'
drift ce 'UPDATE application_settings SET default_syntax_highlighting_theme=2' 'UPDATE application_settings SET default_syntax_highlighting_theme=1'
drift ce 'UPDATE projects SET shared_runners_enabled=false WHERE id=201' 'UPDATE projects SET shared_runners_enabled=true WHERE id=201'
drift src 'UPDATE namespaces SET shared_runners_enabled=false,allow_descendants_override_disabled_shared_runners=true WHERE id=15' \
   'UPDATE namespaces SET shared_runners_enabled=true,allow_descendants_override_disabled_shared_runners=false WHERE id=15'
drift src 'UPDATE accounts SET sign_ins_tracked_from_creation=true WHERE api_id=2' 'UPDATE accounts SET sign_ins_tracked_from_creation=false WHERE api_id=2'
drift src 'UPDATE projects SET shared_runners_enabled=false WHERE api_id=103' 'UPDATE projects SET shared_runners_enabled=true WHERE api_id=103'
bash "$driver" verify
mv "$FBASE/late-identity.sha256" "$root/receipt"
reject import 'lost receipt'
reject verify 'lost receipt'
echo 'Verified four accounts, four direct members, runner defaults, read-only replay and identity drift.'

src -v legacy="$legacy" <<'SQL'
\if :legacy
ALTER TABLE accounts ADD COLUMN created_at timestamptz NOT NULL DEFAULT '2025-01-01';
\i migrations/0388_project_remove_source_branch.sql
\i migrations/0389_membership_requests.sql
\i migrations/0390_account_updated_at.sql
\i migrations/0392_project_ci_controls.sql
\endif
UPDATE _sqlx_migrations SET version=395;
UPDATE projects SET remove_source_branch_after_merge=true;
UPDATE accounts SET updated_at=timestamptz '2026-11-01 02:00:00.123450+03'+api_id*interval '1 microsecond';
SQL
ce <<'SQL'
UPDATE users SET current_sign_in_at=NULL,last_sign_in_at=NULL,color_scheme_id=1,last_activity_on=NULL;
UPDATE projects SET remove_source_branch_after_merge=true;
SQL
mkdir "$root/current"
cp "$FBASE"/{map.json,relations.json,group.map,version} "$root/current/"
FBASE=$root/current
src -c "UPDATE accounts SET updated_at='infinity' WHERE api_id=1"
reject import 'non-finite update'
[[ ! -e $FBASE/late-identity.started ]]
src -c "UPDATE accounts SET updated_at='2026-10-31 23:00:00.123451+00' WHERE api_id=1"
PGTZ=Pacific/Honolulu bash "$driver" import
[[ $(ce -c "SELECT count(*) FROM users WHERE updated_at=timestamp '2026-10-31 23:00:00.123450'+(id-40)*interval '1 microsecond'") == 4 ]]
before=$(digest)
bash "$driver" import
bash "$driver" verify
[[ $(digest) == "$before" ]]
drift src "UPDATE accounts SET updated_at=updated_at+interval '1 microsecond' WHERE api_id=2" \
    "UPDATE accounts SET updated_at=updated_at-interval '1 microsecond' WHERE api_id=2"
drift ce "UPDATE users SET updated_at=updated_at+interval '1 microsecond' WHERE id=43" \
    "UPDATE users SET updated_at=updated_at-interval '1 microsecond' WHERE id=43"
src -c "UPDATE accounts SET updated_at=updated_at+interval '1 microsecond' WHERE api_id=1"
drift ce "UPDATE users SET updated_at=updated_at+interval '1 microsecond' WHERE id=41" \
    "UPDATE users SET updated_at=updated_at-interval '1 microsecond' WHERE id=41"
grep -Fq 'Changed identity receipt' "$root/error"
src -c "UPDATE accounts SET updated_at=updated_at-interval '1 microsecond' WHERE api_id=1"
drift ce 'UPDATE users SET updated_at=NULL WHERE id=44' "UPDATE users SET updated_at='2026-10-31 23:00:00.123454' WHERE id=44"
drift src 'INSERT INTO membership_requests(group_id,user_id) VALUES(15,4)' 'DELETE FROM membership_requests'
drift src 'UPDATE projects SET group_runners_enabled=false WHERE api_id=101' 'UPDATE projects SET group_runners_enabled=true'
drift ce 'UPDATE projects SET remove_source_branch_after_merge=NULL WHERE id=202' 'UPDATE projects SET remove_source_branch_after_merge=true'
drift ce 'UPDATE projects SET request_access_enabled=false WHERE id=201' 'UPDATE projects SET request_access_enabled=true'
drift ce 'UPDATE namespaces SET request_access_enabled=false WHERE id=54' 'UPDATE namespaces SET request_access_enabled=true'
drift ce 'UPDATE namespaces SET request_access_enabled=false WHERE id=55' 'UPDATE namespaces SET request_access_enabled=true'
drift ce 'UPDATE members SET requested_at=now() WHERE id=20142' 'UPDATE members SET requested_at=NULL'
drift ce 'UPDATE project_ci_cd_settings SET skip_branch_pipelines_for_mrs=true WHERE project_id=204' \
    'UPDATE project_ci_cd_settings SET skip_branch_pipelines_for_mrs=false'
drift ce 'UPDATE project_ci_cd_settings SET group_runners_enabled=false WHERE project_id=203' \
    'UPDATE project_ci_cd_settings SET group_runners_enabled=true'
bash "$driver" verify
echo 'Verified SQLx 395 UTC update times, project and namespace defaults and read-only identity replay.'
src -c 'UPDATE _sqlx_migrations SET version=399'
bash "$driver" verify
expected_schema=399
if [[ -f migrations/0400_group_default_branch.sql ]]; then
    expected_schema=400
    src -f migrations/0400_group_default_branch.sql -c 'UPDATE _sqlx_migrations SET version=400'
    bash "$driver" verify
elif [[ $legacy == false ]]; then
    expected_schema=403
    src -c 'UPDATE _sqlx_migrations SET version=403'
    bash "$driver" verify
    for step in 0404_application_settings 0405_project_references 0406_project_group_links 0407_integration_project_id 0408_issue_projects 0409_feature_gates 0410_namespace_settings 0411_group_archived 0412_namespace_details 0413_project_namespaces 0414_features 0415_issue_namespaces; do
        [[ -f migrations/$step.sql ]] || break
        expected_schema=${step:1:3}
        if [[ $expected_schema == 413 ]]; then
            # Backfill the real project rows while the mutable identity fixture stays isolated.
            src <<'SQL'
SET search_path=public;
INSERT INTO projects(storage_id,id,owner,path,ready,description_is_null)
SELECT id,api_id,owner,name,true,true FROM fixture.forge_projects;
SQL
        fi
        src -1 -f "migrations/$step.sql" -c "UPDATE _sqlx_migrations SET version=$expected_schema"
        if [[ $expected_schema == 415 ]]; then
            ce -c 'CREATE TABLE issues(project_id bigint, namespace_id bigint);
                INSERT INTO issues SELECT id,project_namespace_id FROM projects'
            ce -c 'UPDATE issues SET namespace_id=51 WHERE project_id=201'
            reject verify 'CE issue points at the owner namespace'
            grep -Fq 'Unsupported SQLx 415 CE issue namespace' "$root/error"
            ce -c 'UPDATE issues SET namespace_id=301 WHERE project_id=201'
        fi
        if [[ $expected_schema == 414 ]]; then
            ce -f migrations/0414_features.sql
            ce -c "INSERT INTO features VALUES(9,'example',now(),now())"
            reject verify 'populated CE features'
            grep -Fq 'Cannot replay SQLx 414 populated CE features' "$root/error"
            ce -c 'DELETE FROM features'
            src -c "INSERT INTO public.features VALUES(9,'example',now(),now())"
            reject verify 'populated native features'
            grep -Fq 'Cannot replay SQLx 414 populated features' "$root/error"
            src -c 'DELETE FROM public.features'
        fi
        if [[ $expected_schema == 409 ]]; then
            ce -f migrations/0409_feature_gates.sql
            ce -c "INSERT INTO feature_gates VALUES(9,'example','boolean','true',now(),now())"
            reject verify 'populated CE feature gates'
            grep -Fq 'Cannot replay SQLx 409 populated CE feature_gates' "$root/error"
            ce -c 'DELETE FROM feature_gates'
        fi
        if [[ $expected_schema == 413 ]]; then
            reject verify 'missing native project namespace mapping'
            src -v links="$(<"$FBASE/relations.json")" > "$FBASE/updated" <<'SQL'
SELECT jsonb_set(:'links'::jsonb,'{projects}',jsonb_agg(jsonb_set(r,'{source,project_namespace}',to_jsonb(p.project_namespace_id))))
FROM jsonb_array_elements(:'links'::jsonb->'projects') r
JOIN public.projects p ON p.storage_id=(r#>>'{source,uuid}')::uuid;
SQL
            mv "$FBASE/updated" "$FBASE/relations.json"
            reject verify '412 identity receipt without project mapping'
            grep -Fq 'Changed identity receipt' "$root/error"
            mkdir "$root/project-namespaces"
            cp "$FBASE"/{map.json,relations.json,group.map,version} "$root/project-namespaces/"
            FBASE=$root/project-namespaces
            ce -c 'UPDATE users SET current_sign_in_at=NULL,last_sign_in_at=NULL,color_scheme_id=1,last_activity_on=NULL'
            bash "$driver" import
            project_ns=$(src -c 'SELECT project_namespace_id FROM public.projects WHERE id=101')
            drift src "INSERT INTO public.namespace_settings(namespace_id,created_at,updated_at) VALUES($project_ns,now(),now())" \
                "DELETE FROM public.namespace_settings WHERE namespace_id=$project_ns"
            drift src "UPDATE public.namespace_details SET description='external' WHERE namespace_id=$project_ns" \
                "UPDATE public.namespace_details SET description=NULL WHERE namespace_id=$project_ns"
            drift src "UPDATE public.namespaces SET parent_id=12 WHERE id=$project_ns" \
                "UPDATE public.namespaces SET parent_id=11 WHERE id=$project_ns"
            drift src "UPDATE public.namespace_routes SET full_path='owner/wrong' WHERE project_id=(SELECT storage_id FROM public.projects WHERE id=101)" \
                "UPDATE public.namespace_routes SET full_path='owner/e712345678-git' WHERE full_path='owner/wrong'"
        fi
        if [[ $expected_schema == 412 ]]; then
            pg_dump --section=pre-data --schema-only --no-owner --no-acl -t public.namespace_details | ce
            ce <<'SQL'
ALTER TABLE projects ADD COLUMN description text, ADD COLUMN description_html text, ADD COLUMN cached_markdown_version integer;
CREATE TABLE group_deletion_schedules(group_id bigint PRIMARY KEY,user_id bigint,marked_for_deletion_on date);
INSERT INTO group_deletion_schedules VALUES(55,41,current_date);
INSERT INTO namespace_details(namespace_id,created_at,updated_at)
SELECT id,now(),now() FROM namespaces;
UPDATE namespace_details SET creator_id=41,deletion_scheduled_at=now(),
    state_metadata='{"deletion_scheduled_by_user_id":41,"last_changed_by_user_id":41}' WHERE namespace_id=55;
SQL
            ce -c 'DELETE FROM namespace_details WHERE namespace_id=51'
            reject verify 'missing CE personal detail'
            grep -Fq 'Unsupported SQLx 412 namespace details' "$root/error"
            ce -c 'INSERT INTO namespace_details(namespace_id,created_at,updated_at) VALUES(51,now(),now())'
            ce -c "UPDATE namespace_details SET description='external' WHERE namespace_id=301"
            reject verify 'independent CE project description'
            ce -c 'UPDATE namespace_details SET description=NULL WHERE namespace_id=301'
            ce -c 'UPDATE namespace_details SET creator_id=42 WHERE namespace_id=55'
            reject verify 'wrong CE group creator'
            ce -c 'UPDATE namespace_details SET creator_id=41 WHERE namespace_id=55'
            src -c "UPDATE public.namespace_details SET description='external' WHERE namespace_id=15"
            reject verify 'independent native description'
            src -c 'UPDATE public.namespace_details SET description=NULL WHERE namespace_id=15'
        fi
        if [[ $expected_schema == 410 ]]; then
            cp tools/e8/{namespace-settings,application-settings}.sql "$root/"
            # The fixture schema uses mutable IDs. Exercise the real 410 trigger on public rows.
            src <<'SQL'
SET search_path=public;
ALTER SEQUENCE namespaces_id_seq RESTART WITH 11;
INSERT INTO accounts(username,token_digest) SELECT username,sha256(username::bytea)
    FROM fixture.accounts ORDER BY api_id;
INSERT INTO namespaces(kind,path,name) VALUES('group','team','Team');
SQL
            pg_dump --section=pre-data --schema-only --no-owner --no-acl -t public.namespace_settings | ce
            ce <<'SQL'
CREATE TABLE compliance_management_frameworks(namespace_id bigint);
INSERT INTO namespace_settings(namespace_id,created_at,updated_at)
SELECT id,now(),now() FROM namespaces WHERE type IN ('User','Group');
SQL
        fi
        if [[ $expected_schema == 41[0-5] ]]; then
            ce -c 'DELETE FROM namespace_settings WHERE namespace_id=51'
            reject verify 'missing CE personal namespace settings'
            grep -Fq 'Unsupported SQLx 410 namespace settings' "$root/error"
            ce -c 'INSERT INTO namespace_settings(namespace_id,created_at,updated_at) VALUES(51,now(),now())'
            ce -c 'UPDATE namespace_settings SET emails_enabled=false WHERE namespace_id=55'
            reject verify 'unmapped CE settings'
            ce -c 'UPDATE namespace_settings SET emails_enabled=true WHERE namespace_id=55'
            ce -c 'INSERT INTO namespace_settings(namespace_id,created_at,updated_at,repository_read_only)
                   VALUES(301,now(),now(),true)'
            reject verify 'unmapped CE project settings'
            ce -c 'UPDATE namespace_settings SET repository_read_only=false WHERE namespace_id=301'
            reject verify 'CE project row with SQL defaults'
            grep -Fq 'Unsupported SQLx 410 namespace settings' "$root/error"
            ce -c 'DELETE FROM namespace_settings WHERE namespace_id=301'
            for change in jwt_ci_cd_job_token_enabled=true require_sha_for_merge=false; do
                ce -c "UPDATE namespace_settings SET $change WHERE namespace_id=55"
                reject verify "unsupported CE root group default $change"
                grep -Fq 'Unsupported SQLx 410 namespace settings' "$root/error"
                ce -c 'UPDATE namespace_settings SET jwt_ci_cd_job_token_enabled=DEFAULT,require_sha_for_merge=DEFAULT WHERE namespace_id=55'
            done
            src -c 'UPDATE public.namespace_settings SET archived=true WHERE namespace_id=15'
            reject verify 'divergent native settings'
            src -c 'UPDATE public.namespace_settings SET archived=false WHERE namespace_id=15'
        fi
        bash "$driver" verify
    done
fi
drift src 'UPDATE projects SET group_runners_enabled=false WHERE api_id=101' 'UPDATE projects SET group_runners_enabled=true'

# Reuse the isolated CE model as the frozen input to the opposite direction.
# Build the account and member receipts as the two CLI importers leave them.
source tools/e8/forward-identity.sh
work=$root/forward
source=$work/ce
mkdir -p "$source"
target_db() { src "$@"; }
manifest=$work/manifest.json
E7_CE_CREDS=$root/roles
echo '{"projects":{"git":201,"registry":202,"ui":203,"ci":204}}' >"$manifest"
echo '{"id":55,"full_path":"e712345678-team-deletion_scheduled-55"}' >"$source/group"
ce -c "SELECT json_object_agg(username,json_build_object('id',id,'username',username)) FROM users" >"$E7_CE_CREDS"
ce <<'SQL'
ALTER TABLE projects ADD COLUMN creator_id bigint DEFAULT 41;
ALTER TABLE users ADD COLUMN external boolean DEFAULT false, ADD COLUMN user_type int DEFAULT 0;
ALTER TABLE members ADD COLUMN type text DEFAULT 'ProjectMember';
SQL
if [[ $expected_schema != 41[0-5] ]]; then
    ce -c 'CREATE TABLE namespace_settings(namespace_id bigint PRIMARY KEY, default_branch_name text)'
fi
if [[ -n ${FORGE_BIN:-} ]]; then
    src -c 'CREATE DATABASE roundtrip'
    export PGDATABASE=roundtrip
    export DATABASE_URL="postgres://bench@localhost:$PGPORT/$PGDATABASE?host=$PGHOST"
    export FORGE_REPOS=$work/repos
    export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 GIT_TERMINAL_PROMPT=0
    ce -c "SELECT json_build_object('id',id,'username',username,'name',username,'state',state,
        'user_type',user_type,'external',external,'verified_primary_email',CASE WHEN confirmed_at IS NOT NULL
           THEN username||'@example.invalid' END) FROM users ORDER BY id" > "$source/accounts"
    ce -c "SELECT json_build_object('id',m.id,'source_id',m.source_id,'source_type',m.source_type,'user_id',m.user_id,
            'access_level',m.access_level,'state',m.state,'expires_at',m.expires_at,'created_at',m.created_at AT TIME ZONE 'UTC',
            'forge_import_restricted',false) FROM members m ORDER BY id" > "$source/members"
    "$FORGE_BIN" import-accounts --source "$source/accounts" --source-instance "$E7_LABEL" > "$work/users.tsv"
    schema=$(src -c 'SELECT max(version) FROM _sqlx_migrations WHERE success')
    [[ $schema == "$expected_schema" ]] || {
        echo "Expected SQLx $expected_schema from the server checkout, got $schema in roundtrip" >&2
        exit 1
    }
    git init -q -b main "$root/git"
    git -C "$root/git" -c user.name=Fixture -c user.email=fixture@example.invalid commit --allow-empty -qm seed
    git -C "$root/git" bundle create "$root/source.bundle" --all
    for name in git registry ui ci; do
        project=$(jq -er --arg name "$name" '.projects[$name]' "$manifest")
        args=(import-repository --owner owner --name "$E7_LABEL-$name" --preserve-source-instance "$E7_LABEL"
            --preserve-source-project-id "$project" --source "$root/source.bundle")
        digest=$("$FORGE_BIN" "${args[@]}" --dry-run | jq -er .snapshot_sha256)
        "$FORGE_BIN" "${args[@]}" --expect-snapshot "$digest" >/dev/null
        for _ in 1 2; do
            "$FORGE_BIN" import-project-members --owner owner --name "$E7_LABEL-$name" --source-project "$project" \
              --source "$source/members" --users "$work/users.tsv" >/dev/null
        done
    done
    src <<'SQL'
INSERT INTO namespaces(id,kind,path,name,visibility,created_at,updated_at,deletion_marked_at,
    deletion_marked_by,deletion_original_name,deletion_original_path) OVERRIDING SYSTEM VALUE
VALUES(55,'group','e712345678-team-deletion_scheduled-55','e712345678-team-deletion_scheduled-55','private',
       now(),now(),now(),'owner','e712345678-team','e712345678-team');
SQL
    [[ $(src -c 'SELECT count(*) FROM accounts WHERE current_sign_in_at IS NULL AND last_sign_in_at IS NULL
        AND account_confirmed_at IS NULL AND last_activity_on IS NULL AND color_scheme_id IS NULL') == 4 ]]
    [[ $(src -c 'SELECT count(*) FROM members m JOIN gitlab_member_imports i ON m.project_id=i.project_id AND
                 m.username=i.username AND m.created_at=i.source_created_at WHERE m.created_by_id IS NULL') == 4 ]]
else
    src -v legacy="$legacy" <<'SQL'
\if :legacy
ALTER TABLE accounts ADD COLUMN primary_email text, ADD COLUMN external boolean DEFAULT false,
    ADD COLUMN instance_admin boolean DEFAULT false, ADD COLUMN resource_bot boolean DEFAULT false,
    ADD COLUMN token_digest bytea DEFAULT 'token', ADD COLUMN password_hash text;
\endif
UPDATE accounts SET current_sign_in_at=NULL,last_sign_in_at=NULL,last_activity_on=NULL,
    account_confirmed_at=NULL,color_scheme_id=NULL,sign_ins_tracked_from_creation=true,
    primary_email=CASE WHEN api_id<>4 THEN username||'@example.invalid' END;
UPDATE members SET created_by_id=NULL;
UPDATE projects SET api_id=api_id+100;
SELECT max(version) BETWEEN 413 AND 415 AS project_namespaces FROM _sqlx_migrations \gset
\if :project_namespaces
UPDATE public.projects SET id=id+100,description_is_null=false;
\endif
UPDATE namespaces SET id=55,full_path='e712345678-team-deletion_scheduled-55' WHERE id=15;
\if :legacy
\i migrations/0098_gitlab_account_imports.sql
\i migrations/0303_restricted_account_imports.sql
\i migrations/0238_import_project_identities.sql
\endif
INSERT INTO gitlab_account_imports SELECT 'e712345678',api_id+40,username,false FROM accounts;
INSERT INTO gitlab_repository_import_projects SELECT api_id,'e712345678',id FROM projects;
CREATE TABLE gitlab_member_imports AS SELECT p.id AS project_id,p.api_id AS source_container,
    p.api_id*100+a.source_user AS source_member,a.source_user,m.username,
    CASE WHEN m.role='reader' THEN 20 ELSE 30 END AS access_level,m.expires_at,m.created_at AS source_created_at
    FROM members m JOIN gitlab_account_imports a USING(username) JOIN projects p ON m.project_id=p.id;
SQL
fi
forge_digest() {
    src -c 'SELECT a FROM accounts a ORDER BY username; SELECT m FROM members m ORDER BY project_id,username;' | sha256sum
}
refuse_forward() {
    local before
    before=$(forge_digest)
    if (set -e; forward_identity "$1") >"$root/stdout" 2>"$root/error"; then
        echo "Forward identity accepted $2" >&2
        exit 1
    fi
    [[ $(forge_digest) == "$before" ]]
}
if [[ $expected_schema == 41[3-5] ]]; then
    ce -c "UPDATE projects SET description=CASE id WHEN 201 THEN 'text' WHEN 202 THEN '' END;
           UPDATE namespace_details d SET description=p.description FROM projects p WHERE p.project_namespace_id=d.namespace_id"
fi
refuse_forward verify 'no input'
if [[ $expected_schema == 415 ]]; then
    ce -c 'UPDATE issues SET namespace_id=302 WHERE project_id=201'
    refuse_forward import 'CE issue points at a sibling project'
    grep -Fq 'Unsupported SQLx 415 CE issue namespace' "$root/error"
    [[ ! -e $work/identity.json ]]
    ce -c 'UPDATE issues SET namespace_id=301 WHERE project_id=201'
fi
if [[ $expected_schema == 41[45] ]]; then
    ce -c "INSERT INTO features VALUES(9,'example',now(),now())"
    refuse_forward import 'populated CE features'
    grep -Fq 'Missing proof of empty CE features' "$root/error"
    [[ ! -e $work/identity.json ]]
    ce -c 'DELETE FROM features'
fi
if [[ $expected_schema == 409 || $expected_schema == 41[0-5] ]]; then
    ce -c "INSERT INTO feature_gates VALUES(9,'example','boolean','true',now(),now())"
    refuse_forward import 'populated CE feature gates'
    grep -Fq 'Missing proof of empty CE feature_gates' "$root/error"
    [[ ! -e $work/identity.json ]]
    ce -c 'DELETE FROM feature_gates'
fi
capture_forward_identity false | jq -e '(.users|length)==4 and all(.users[]; has("updated_at")|not)' >/dev/null
if [[ $expected_schema == 400 || $expected_schema == 40[3-9] || $expected_schema == 41[0-5] ]]; then
    capture_forward_identity true true | jq -es 'length==1 and .[0].group_default_branch_unset==true' >/dev/null
    if [[ $expected_schema == 41[0-5] ]]; then
        if [[ $expected_schema == 41[2-5] ]]; then
            ce -c "UPDATE namespace_details SET state_metadata=jsonb_build_object('transfer_attempt_count',2) WHERE namespace_id=51"
            refuse_forward import 'unmapped CE transfer history'
            grep -Fq 'Unsupported SQLx 412 namespace details' "$root/error"
            [[ ! -e $work/identity.json ]]
            ce -c "UPDATE namespace_details SET state_metadata='{}' WHERE namespace_id=51"
        fi
        ce -c 'INSERT INTO compliance_management_frameworks VALUES(55)'
        refuse_forward import 'unsupported CE compliance framework'
        ce -c 'DELETE FROM compliance_management_frameworks'
        ce -c 'INSERT INTO namespace_settings(namespace_id,created_at,updated_at) VALUES(301,now(),now())'
        refuse_forward import 'CE project row with SQL defaults'
        grep -Fq 'Unsupported SQLx 410 namespace settings' "$root/error"
        [[ ! -e $work/identity.json ]]
        ce -c 'DELETE FROM namespace_settings WHERE namespace_id=301'
        ce -c 'UPDATE namespace_settings SET jwt_ci_cd_job_token_enabled=true,require_sha_for_merge=false WHERE namespace_id=55'
        refuse_forward import 'CE root group service defaults'
        grep -Fq 'Unsupported SQLx 410 namespace settings' "$root/error"
        [[ ! -e $work/identity.json ]]
        ce -c 'UPDATE namespace_settings SET jwt_ci_cd_job_token_enabled=DEFAULT,require_sha_for_merge=DEFAULT WHERE namespace_id=55'
        ce -c "UPDATE namespace_settings SET default_branch_name='release' WHERE namespace_id=55"
    else
        ce -c "INSERT INTO namespace_settings VALUES(55,'release')"
    fi
    refuse_forward import 'unsupported CE group default branch'
    [[ ! -e $work/identity.json ]]
    ce -c 'UPDATE namespace_settings SET default_branch_name=NULL WHERE namespace_id=55'
fi
ce -c 'UPDATE users SET updated_at=NULL WHERE id=44'
refuse_forward import 'missing update time'
ce -c "UPDATE users SET updated_at='2026-10-31 23:00:00.123454' WHERE id=44"
ce -c 'UPDATE projects SET remove_source_branch_after_merge=NULL WHERE id=201'
refuse_forward import 'unknown branch removal setting'
ce -c 'UPDATE projects SET remove_source_branch_after_merge=true WHERE id=201'
ce -c 'UPDATE project_ci_cd_settings SET group_runners_enabled=false WHERE project_id=204'
refuse_forward import 'disabled group runners'
ce -c 'UPDATE project_ci_cd_settings SET group_runners_enabled=true WHERE project_id=204'
ce -c 'UPDATE members SET requested_at=now() WHERE id=20142'
refuse_forward import 'pending request'
ce -c 'UPDATE members SET requested_at=NULL WHERE id=20142'
ce -c 'UPDATE users SET color_scheme_id=8 WHERE id=44'
refuse_forward import 'unsupported scheme'
ce -c 'UPDATE users SET color_scheme_id=1 WHERE id=44'
ce -c 'UPDATE members SET created_by_id=1000 WHERE id=20143'
refuse_forward import 'unmapped creator'
ce -c 'UPDATE members SET created_by_id=42 WHERE id=20143'
ce -c 'UPDATE namespaces SET shared_runners_enabled=false WHERE id=55'
refuse_forward import 'disabled runner inheritance'
ce -c 'UPDATE namespaces SET shared_runners_enabled=true WHERE id=55'
auth_digest() {
    src -c 'SELECT api_id,token_digest,password_hash,primary_email,blocked,instance_admin,external,resource_bot FROM accounts ORDER BY api_id;
            SELECT project_id,username,role,expires_at,created_at FROM members ORDER BY project_id,username;' | sha256sum
}
auth=$(auth_digest)
src -c "UPDATE accounts SET updated_at='2026-10-31 23:00:00.123451+00' WHERE username='owner'"
mkdir "$root/failed"
src -c 'UPDATE gitlab_member_imports SET source_created_at=NULL WHERE source_member=20243'
work=$root/failed refuse_forward import 'date mismatch after profile writes'
src -c 'UPDATE gitlab_member_imports i SET source_created_at=m.created_at FROM members m WHERE m.project_id=i.project_id AND m.username=i.username'
forward_identity import
[[ $(auth_digest) == "$auth" ]]
[[ $(src -c "SELECT username,updated_at AT TIME ZONE 'UTC' FROM accounts ORDER BY username") == \
    "$(ce -c 'SELECT username,updated_at FROM users ORDER BY username')" ]]
[[ $(src -c "SELECT current_sign_in_at,last_sign_in_at,account_confirmed_at,last_activity_on,color_scheme_id FROM accounts WHERE api_id=1") == \
    '2026-03-03 00:00:00.123456+00|2026-03-01 00:01:02+00|2025-11-12 08:55:22.765432+00|2026-03-03|7' ]]
[[ $(src -c 'SELECT last_sign_in_at,account_confirmed_at FROM accounts WHERE api_id=2') == '|2026-10-24 00:00:00+00' ]]
[[ $(src -c 'SELECT account_confirmed_at,last_activity_on FROM accounts WHERE api_id=4') == '|' ]]
[[ $(src -c "SELECT created_by_id,role FROM members m JOIN $native_projects p ON p.id=m.project_id WHERE username='reporter' AND p.api_id=201") == '2|reader' ]]
[[ $(src -c "SELECT count(*) FROM accounts WHERE password_hash IS NULL AND NOT blocked AND NOT instance_admin AND NOT resource_bot") == 4 ]]
unset E7_CE_CREDS
pg_ctl -D "$root/db" -m fast -w restart -l "$root/log" >/dev/null
[[ $(src -c "SHOW data_directory") == "$root/db" && -z $(src -c "SHOW listen_addresses") ]]
offline=1
before=$(forge_digest)
forward_identity import
forward_identity verify
if [[ $expected_schema == 40[4-9] || $expected_schema == 41[0-5] ]]; then
    src -c 'INSERT INTO public.application_settings(id, signup_enabled) VALUES (9,false)'
    refuse_forward verify 'populated target application settings'
    refuse_forward import 'populated target application settings on retry'
    src -c 'DELETE FROM public.application_settings'
fi
if [[ $expected_schema == 409 || $expected_schema == 41[0-5] ]]; then
    src -c "INSERT INTO public.feature_gates VALUES(9,'example','boolean','true',now(),now())"
    refuse_forward verify 'populated target feature gates'
    refuse_forward import 'populated target feature gates on retry'
    src -c 'DELETE FROM public.feature_gates'
    mkdir "$root/no-gates-proof"
    for edit in 'del(.feature_gates_empty)' '.feature_gates_empty=false'; do
        jq "$edit" "$work/identity.json" > "$root/no-gates-proof/identity.json"
        work=$root/no-gates-proof refuse_forward verify 'snapshot without confirmed empty CE feature gates'
    done
fi
if [[ $expected_schema == 41[45] ]]; then
    src -c "INSERT INTO public.features VALUES(9,'example',now(),now())"
    refuse_forward verify 'populated target features'
    refuse_forward import 'populated target features on retry'
    src -c 'DELETE FROM public.features'
    mkdir "$root/no-features-proof"
    for edit in 'del(.features_empty)' '.features_empty=false'; do
        jq "$edit" "$work/identity.json" > "$root/no-features-proof/identity.json"
        work=$root/no-features-proof refuse_forward verify 'missing proof of empty CE features'
    done
fi
if [[ $expected_schema == 41[3-5] ]]; then
    src -c "SELECT p.id,d.description IS NULL,d.description
        FROM public.projects p JOIN public.namespace_details d ON d.namespace_id=p.project_namespace_id
        ORDER BY p.id" | cmp - <(printf '201|f|text\n202|f|\n203|t|\n204|t|\n')
    src -c "UPDATE public.projects SET description='changed' WHERE id=201"
    refuse_forward import 'divergent target project description on retry'
    refuse_forward verify 'divergent target project description'
    src -c "UPDATE public.projects SET description='text' WHERE id=201"
    mkdir "$root/no-project-proof"
    if [[ $expected_schema == 415 ]]; then
        jq 'del(.issue_namespaces_checked)' "$work/identity.json" > "$root/no-project-proof/identity.json"
        work=$root/no-project-proof refuse_forward verify 'missing CE issue namespace proof'
    fi
    for edit in 'del(.project_namespaces)' '.projects[0].own=99999' 'del(.projects[0].description)'; do
        jq "$edit" "$work/identity.json" > "$root/no-project-proof/identity.json"
        work=$root/no-project-proof refuse_forward import 'missing or stale project namespace identity'
        work=$root/no-project-proof refuse_forward verify 'missing or stale project namespace identity'
    done
fi
if [[ $expected_schema == 41[0-5] ]]; then
    src -c "DELETE FROM public.namespace_settings WHERE namespace_id IN (SELECT id FROM public.namespaces WHERE kind='group')"
    refuse_forward verify 'missing target group settings'
    src -c "INSERT INTO public.namespace_settings(namespace_id,created_at,updated_at)
            SELECT id,created_at,updated_at FROM public.namespaces WHERE kind='group'"
    src -c 'UPDATE public.namespace_settings SET setup_for_company=false'
    refuse_forward import 'changed namespace settings after restart'
    refuse_forward verify 'changed namespace settings after restart'
    src -c 'UPDATE public.namespace_settings SET setup_for_company=NULL'
    if [[ $expected_schema == 41[2-5] ]]; then
        src -c "UPDATE public.namespace_details SET description='' WHERE namespace_id=(SELECT min(id) FROM public.namespaces)"
        refuse_forward verify 'non-NULL native description after restart'
        src -c 'UPDATE public.namespace_details SET description=NULL WHERE namespace_id=(SELECT min(id) FROM public.namespaces)'
        mkdir "$root/no-details-proof"
        jq 'del(.namespace_details_checked)' "$work/identity.json" > "$root/no-details-proof/identity.json"
        work=$root/no-details-proof refuse_forward verify 'missing CE detail proof'
    fi
    mkdir "$root/no-settings-proof"
    for edit in 'del(.namespace_settings_default)' '.namespace_settings_default=false' \
        'del(.project_settings_absent)' '.project_settings_absent=false'; do
        jq "$edit" "$work/identity.json" > "$root/no-settings-proof/identity.json"
        work=$root/no-settings-proof refuse_forward verify 'snapshot missing namespace settings proof'
        work=$root/no-settings-proof refuse_forward import 'retry missing namespace settings proof'
    done
fi
if [[ $expected_schema == 40[5-9] || $expected_schema == 41[0-5] ]]; then
    references=(snippets)
    if [[ $expected_schema == 40[6-9] || $expected_schema == 41[0-5] ]]; then references+=(project_group_links); fi
    if [[ $expected_schema == 40[7-9] || $expected_schema == 41[0-5] ]]; then references+=(integrations); fi
    if [[ $expected_schema == 40[89] || $expected_schema == 41[0-5] ]]; then references+=(issues); fi
    for table in "${references[@]}"; do
        src -c "ALTER TABLE public.$table DROP CONSTRAINT ${table}_project_id_fkey"
        refuse_forward verify "missing numeric $table project reference"
        src -c "ALTER TABLE public.$table ADD CONSTRAINT ${table}_project_id_fkey FOREIGN KEY(project_id) REFERENCES public.projects(id) ON DELETE CASCADE"
    done
fi
if [[ $expected_schema == 400 || $expected_schema == 40[3-9] || $expected_schema == 41[0-5] ]]; then
    mkdir "$root/legacy"
    for edit in 'del(.group_default_branch_unset)' '.group_default_branch_unset=false'; do
        jq "$edit" "$work/identity.json" > "$root/legacy/identity.json"
        work=$root/legacy refuse_forward verify 'snapshot without confirmed branch defaults'
    done
    src -c "UPDATE namespaces SET default_branch_name='release' WHERE id=55"
    refuse_forward verify 'changed group default branch'
    src -c 'UPDATE namespaces SET default_branch_name=NULL WHERE id=55'
fi
[[ $(forge_digest) == "$before" ]]
src -c 'UPDATE members SET created_by_id=NULL WHERE created_by_id=2'
refuse_forward import 'lost creator on replay'
refuse_forward verify 'lost creator after restart'
src -c "UPDATE members SET created_by_id=2 WHERE project_id=(SELECT id FROM $native_projects WHERE api_id=201) AND username='reporter'"
src -c 'UPDATE gitlab_member_imports SET source_created_at=NULL'
refuse_forward verify 'missing membership date receipt'
src -c 'UPDATE gitlab_member_imports i SET source_created_at=m.created_at FROM members m WHERE m.project_id=i.project_id AND m.username=i.username'
src -c 'UPDATE accounts SET account_confirmed_at=now() WHERE api_id=4'
refuse_forward import 'unexpected confirmation'
src -c 'UPDATE accounts SET account_confirmed_at=NULL WHERE api_id=4'
src -c "UPDATE accounts SET updated_at='2026-10-31 23:00:00.123454+00' WHERE api_id=4"
src -c "UPDATE accounts SET updated_at=updated_at+interval '1 microsecond' WHERE api_id=3"
refuse_forward import 'changed update time'
refuse_forward verify 'changed update time after restart'
src -c "UPDATE accounts SET updated_at=updated_at-interval '1 microsecond' WHERE api_id=3"
src -c "UPDATE namespaces SET shared_runners_enabled=false WHERE personal_owner='owner'"
refuse_forward verify 'disabled personal runner policy'
src -c "UPDATE namespaces SET shared_runners_enabled=true WHERE personal_owner='owner'"
forward_identity verify
mkdir -p "$work/ci/queues"
printf '[]\n' >"$work/ci/queues/fetches"
(cd "$work" && sha256sum identity.json > SHA256SUMS && cd ci && sha256sum queues/fetches > SHA256SUMS)
check_forward_receipts
if [[ $expected_schema == 41[2-5] ]]; then
    cp -R "$work/ci" "$root/no-details-proof/"
    for edit in 'del(.users[0].parent)' 'del(.projects[0].own)' \
        '.users[0].parent=.projects[0].own' '.projects[0].own=.group' \
        '.users[0].parent=0' '.projects[0].own=-1' '.projects[0].own=1.5' '.group|=tostring'; do
        jq "$edit" "$work/identity.json" > "$root/no-details-proof/identity.json"
        (cd "$root/no-details-proof" && sha256sum identity.json > SHA256SUMS && sha256sum -c SHA256SUMS >/dev/null)
        work=$root/no-details-proof check_forward_receipts
        work=$root/no-details-proof refuse_forward verify "invalid CE namespace identity $edit"
        work=$root/no-details-proof refuse_forward import "invalid CE namespace identity on retry $edit"
    done
fi
for sums in "$work/SHA256SUMS" "$work/ci/SHA256SUMS"; do
    mv "$sums" "$root/expected"
    : > "$sums"
    if check_forward_receipts 2>"$root/error"; then exit 1; fi
    cat "$root/expected" "$root/expected" > "$sums"
    if check_forward_receipts 2>"$root/error"; then exit 1; fi
    mv "$root/expected" "$sums"
done
check_forward_receipts
echo 'Verified CE identity recovery, actor mapping and restart checks without source access.'
