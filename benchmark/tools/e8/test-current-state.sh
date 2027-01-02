# shellcheck shell=bash
# Sourced after creating the same wiki and delivery proof used at 387.
set -euo pipefail
[[ ${BASH_SOURCE[0]} != "$0" ]] || exit 2
[[ $PGDATABASE == "current_$fixture_version" && $(source_sql -c 'SHOW data_directory') == "${root:?}/db" ]]
case $fixture_version in
    399) fixture_count=347 ;;
    400) fixture_count=348 ;;
    40[3-9]|41[0-5]) fixture_count=$((fixture_version-400)) ;;
    *) exit 2 ;;
esac
source_sql <<'SQL'
INSERT INTO ci_pipeline_counters(project_id,last_iid) SELECT project_id,iid FROM ci_pipelines;
INSERT INTO ci_jobs(pipeline_id,name,stage,stage_index,script,after_script,tags,status,finished_at)
SELECT id,'probe','test',0,ARRAY['echo fixture'],'{}','{}','success',now() FROM ci_pipelines;
UPDATE accounts SET updated_at=created_at+interval '1 microsecond' WHERE username='reader';
SQL
[[ $(check_schema migrations "$fixture_version" "$git_id" "$wiki_head") == "$fixture_count" ]]
source_inventory >"$root/current.counts"
copy=current_copy_$fixture_version
source_sql -d template1 -c "CREATE DATABASE $copy TEMPLATE template0"
pg_dump --no-owner --no-acl -d "$PGDATABASE" | source_sql -d "$copy" >/dev/null
export PGDATABASE=$copy
source_inventory | cmp - "$root/current.counts"
[[ $(check_schema migrations "$fixture_version" "$git_id" "$wiki_head") == "$fixture_count" ]]
[[ $(source_sql -c "SELECT updated_at=created_at+interval '1 microsecond' FROM accounts WHERE username='reader'") == t ]]
if [[ $fixture_version == 40[3-9] || $fixture_version == 41[0-5] ]]; then
    source_sql -f tools/e8/project-references.sql -f - <<'SQL'
UPDATE forge_projects SET display_name='Different display name' WHERE name='e7aabbccdd-git';
SELECT true AS identity_checked FROM projects p
JOIN forge_projects f ON f.api_id=p.id AND f.id=p.storage_id
JOIN issues i ON i.project_id=f.:"issue_ref"
JOIN :"native_issues" v ON v.id=i.id AND v.project_id=p.storage_id
JOIN accounts a ON a.username=i.author AND a.api_id=i.author_id
WHERE p.path=f.name AND p.path='e7aabbccdd-git' AND p.name='Different display name'
  AND p.name=f.display_name AND pg_typeof(p.id)='bigint'::regtype
  AND pg_get_serial_sequence('public.projects','id')='public.projects_id_seq'
  AND (SELECT reloptions @> ARRAY['security_invoker=true'] FROM pg_class WHERE oid='public.forge_projects'::regclass)
\gset
SQL
fi
source_sql -v project="$git_id" -f tools/e8/project-references.sql -f - <<'SQL' | jq -es --arg project "$git_id" \
    'length==1 and .[0].uuid==$project and .[0].encrypted=="01"' >/dev/null
BEGIN;
INSERT INTO snippets(repo_id,owner,title,head,file_paths,visibility,project_id)
SELECT gen_random_uuid(),owner,'Example',repeat('a',40),'{demo.txt}','private',:"snippet_ref"
FROM :"native_projects" WHERE name='e7aabbccdd-git';
SELECT true AS snippet_checked FROM snippets s
JOIN :"native_projects" p ON p.:"snippet_ref"=s.project_id
JOIN issues i ON i.project_id=p.:"issue_ref"
WHERE p.name='e7aabbccdd-git' AND s.title='Example'
\gset
INSERT INTO ci_variable_key_state(singleton,fingerprint) VALUES(true,sha256('fixture'::bytea))
ON CONFLICT(singleton) DO NOTHING;
INSERT INTO integrations(project_id,slug,active,events,properties)
SELECT :"integration_ref",'external-wiki',true,'{}',CASE WHEN id=:'project'::uuid THEN decode('01','hex') ELSE decode('02','hex') END
FROM :"native_projects";
INSERT INTO integrations(group_id,slug,active,events,properties)
SELECT id,'external-wiki',true,'{}',decode('03','hex') FROM namespaces LIMIT 1;
\i tools/e8/reverse/integration.sql
ROLLBACK;
SQL
source_sql -f tools/e8/reverse-ci.sql |
    jq -e '.unsupported==false and .pipelines==1 and .jobs==1 and .history[0].builds[0].name=="probe"' >/dev/null

deny_current() {
    local expected=$1 change=$2 restore=$3
    source_sql -c "$change"
    if check_schema migrations "$fixture_version" "$git_id" "$wiki_head" 2>"$root/error"; then
        echo "Accepted $fixture_version with $change" >&2
        exit 1
    fi
    grep -Fq "$expected" "$root/error" || { cat "$root/error" >&2; exit 1; }
    if [[ $change == 'UPDATE ci_jobs '* || $change == 'ALTER TABLE ci_jobs '* ]]; then
        if source_sql -f tools/e8/reverse-ci.sql >"$root/ci" 2>"$root/error"; then
            echo "Exported $expected" >&2
            exit 1
        fi
        grep -Fq "$expected" "$root/error"
        [[ ! -s $root/ci ]]
    fi
    source_sql -c "$restore"
}

deny_current 'SQLx 321' \
    "INSERT INTO project_daily_fetches(project_id,day,fetches) VALUES ('$git_id',DATE '2026-01-02',2147483648)" \
    'DELETE FROM project_daily_fetches'
deny_current '387 project runner policy' 'UPDATE projects SET shared_runners_enabled=false' \
    'UPDATE projects SET shared_runners_enabled=true'
deny_current '388 remove_source_branch_after_merge' 'UPDATE projects SET remove_source_branch_after_merge=false' \
    'UPDATE projects SET remove_source_branch_after_merge=true'
for table in namespaces projects; do
    deny_current '389 request_access_enabled' "UPDATE $table SET request_access_enabled=false" \
        "UPDATE $table SET request_access_enabled=true"
done
deny_current '389 pending membership request' \
    "INSERT INTO membership_requests(project_id,user_id) SELECT '$git_id',api_id FROM accounts WHERE username='reader'" \
    'DELETE FROM membership_requests'
for stamp in "'infinity'" "created_at-interval '1 microsecond'"; do
    deny_current '390 invalid account updated_at' "UPDATE accounts SET updated_at=$stamp WHERE username='reader'" \
        "UPDATE accounts SET updated_at=created_at+interval '1 microsecond' WHERE username='reader'"
done
deny_current '391 repository health' \
    "INSERT INTO project_repository_health(project_id,generated_at) VALUES ('$git_id',ARRAY[now()])" \
    'DELETE FROM project_repository_health'
deny_current '392 skip_branch_pipelines_for_mrs' 'UPDATE projects SET skip_branch_pipelines_for_mrs=true' \
    'UPDATE projects SET skip_branch_pipelines_for_mrs=false'
deny_current '392 group_runners_enabled' 'UPDATE projects SET group_runners_enabled=false' \
    'UPDATE projects SET group_runners_enabled=true'
deny_current '394 CI job services' "UPDATE ci_jobs SET services='[{\"name\":\"postgres:17\"}]'" \
    "UPDATE ci_jobs SET services='[]'"
deny_current '395 CI job retry_remaining' 'UPDATE ci_jobs SET retry_remaining=1' 'UPDATE ci_jobs SET retry_remaining=0'

deny_current 'additional project data' \
    "INSERT INTO project_avatars VALUES ('$git_id','image/png','x')" 'DELETE FROM project_avatars'
native_issues=issues
if [[ $fixture_version == 40[89] || $fixture_version == 41[0-5] ]]; then native_issues=forge_issues; fi
deny_current 'additional project data' \
    "INSERT INTO review_work_items(review_id,issue_id,closes) SELECT r.id,i.id,true FROM reviews r JOIN $native_issues i USING(project_id)" \
    'DELETE FROM review_work_items'
link_ref=id
if [[ $fixture_version == 40[6-9] || $fixture_version == 41[0-5] ]]; then link_ref=api_id; fi
deny_current 'additional project data' \
    "INSERT INTO project_group_links(project_id,group_id,group_access)
     SELECT p.$link_ref,n.id,20 FROM $native_projects p CROSS JOIN namespaces n WHERE p.id='$git_id' LIMIT 1" \
    'DELETE FROM project_group_links'
deny_current 'additional project data' \
    "INSERT INTO wiki_activity(seq,slug,actor,action) SELECT seq,slug,'tester','created' FROM wiki_edits" \
    'DELETE FROM wiki_activity'

for table in membership_requests project_repository_health project_avatars review_work_items wiki_activity; do
    deny_current "$table" "ALTER TABLE $table RENAME TO absent" "ALTER TABLE absent RENAME TO $table"
done
for field in projects.remove_source_branch_after_merge namespaces.request_access_enabled projects.request_access_enabled \
        accounts.updated_at projects.skip_branch_pipelines_for_mrs projects.group_runners_enabled \
        ci_jobs.services ci_jobs.retry_remaining project_group_links.created_at; do
    table=${field%.*}
    column=${field#*.}
    deny_current "$column" "ALTER TABLE $table RENAME COLUMN $column TO absent" \
        "ALTER TABLE $table RENAME COLUMN absent TO $column"
done
if [[ $fixture_version == 40[3-9] || $fixture_version == 41[0-5] ]]; then
    deny_current '403 project identity' 'ALTER VIEW forge_projects SET (security_invoker=false)' \
        'ALTER VIEW forge_projects SET (security_invoker=true)'
    if [[ $fixture_version == 40[89] || $fixture_version == 41[0-5] ]]; then
        invalid="Invalid SQLx $fixture_version project references"
        deny_current "$invalid" 'ALTER VIEW forge_issues SET (security_invoker=false)' \
            'ALTER VIEW forge_issues SET (security_invoker=true)'
        deny_current "$invalid" 'ALTER TABLE issues DROP CONSTRAINT issues_project_storage_id_fkey' \
            'ALTER TABLE issues ADD CONSTRAINT issues_project_storage_id_fkey FOREIGN KEY(project_storage_id) REFERENCES projects(storage_id) ON DELETE CASCADE'
        deny_current "$invalid" 'ALTER TABLE issues DROP CONSTRAINT issues_project_pair_fkey' \
            'ALTER TABLE issues ADD CONSTRAINT issues_project_pair_fkey FOREIGN KEY(project_id,project_storage_id) REFERENCES projects(id,storage_id) ON DELETE CASCADE'
    else
        deny_current '403 project identity' 'ALTER TABLE issues DROP CONSTRAINT issues_project_id_fkey' \
            'ALTER TABLE issues ADD CONSTRAINT issues_project_id_fkey FOREIGN KEY(project_id) REFERENCES projects(storage_id) ON DELETE CASCADE'
    fi
    deny_current 'author_id' 'ALTER TABLE issues RENAME COLUMN author_id TO absent' \
        'ALTER TABLE issues RENAME COLUMN absent TO author_id'
    if [[ $fixture_version == 40[4-9] || $fixture_version == 41[0-5] ]]; then
        deny_current '404 populated application_settings' \
            'INSERT INTO application_settings(id,signup_enabled,default_projects_limit) VALUES (9,false,10)' \
            'DELETE FROM application_settings'
        deny_current '404 application_settings shape' \
            'ALTER TABLE application_settings RENAME COLUMN signup_enabled TO absent' \
            'ALTER TABLE application_settings RENAME COLUMN absent TO signup_enabled'
        deny_current '404 application_settings shape' \
            'ALTER TABLE application_settings DROP CONSTRAINT fk_0acf967cd9' \
            'ALTER TABLE application_settings ADD CONSTRAINT fk_0acf967cd9 FOREIGN KEY(duo_template_project_id) REFERENCES projects(id) ON DELETE SET NULL'
        deny_current '404 application_settings shape' \
            'ALTER SEQUENCE application_settings_id_seq OWNED BY NONE' \
            'ALTER SEQUENCE application_settings_id_seq OWNED BY application_settings.id'
    else
        deny_current 'Unexpected application_settings before SQLx 404' \
            'CREATE TABLE application_settings(id bigint)' 'DROP TABLE application_settings'
    fi
    if [[ $fixture_version == 409 || $fixture_version == 41[0-5] ]]; then
        deny_current 'Cannot replay SQLx 409 populated feature_gates' \
            "INSERT INTO feature_gates VALUES(9,'example','boolean','true',now(),now())" \
            'DELETE FROM feature_gates'
        deny_current 'Invalid SQLx 409 feature_gates shape' \
            'ALTER TABLE feature_gates RENAME COLUMN feature_key TO absent' \
            'ALTER TABLE feature_gates RENAME COLUMN absent TO feature_key'
        deny_current 'Invalid SQLx 409 feature_gates shape' \
            'DROP INDEX index_feature_gates_on_feature_key_and_key_and_value' \
            'CREATE UNIQUE INDEX index_feature_gates_on_feature_key_and_key_and_value ON feature_gates(feature_key,key,value)'
        deny_current 'Invalid SQLx 409 feature_gates shape' \
            'ALTER SEQUENCE feature_gates_id_seq OWNED BY NONE' \
            'ALTER SEQUENCE feature_gates_id_seq OWNED BY feature_gates.id'
    fi
    if [[ $fixture_version == 41[0-5] ]]; then
        deny_current 'Invalid SQLx 410 namespace settings' \
            'ALTER TABLE namespace_settings RENAME COLUMN jobs_to_be_done TO absent' \
            'ALTER TABLE namespace_settings RENAME COLUMN absent TO jobs_to_be_done'
        deny_current 'Invalid SQLx 410 namespace settings' \
            'ALTER TABLE namespaces DISABLE TRIGGER sync_namespace_settings' \
            'ALTER TABLE namespaces ENABLE TRIGGER sync_namespace_settings'
        deny_current 'Missing SQLx 410 namespace settings' \
            'DELETE FROM namespace_settings WHERE namespace_id=(SELECT min(id) FROM namespaces)' \
            'INSERT INTO namespace_settings(namespace_id,created_at,updated_at)
             SELECT id,created_at,updated_at FROM namespaces WHERE id=(SELECT min(id) FROM namespaces)'
    fi
    if [[ $fixture_version == 415 ]]; then
        deny_current 'Invalid SQLx 415 issue namespaces' \
            'ALTER TABLE issues DISABLE TRIGGER assign_issue_namespace_guard' \
            'ALTER TABLE issues ENABLE TRIGGER assign_issue_namespace_guard'
        deny_current 'Invalid SQLx 415 issue namespaces' \
            'DROP INDEX index_issues_on_namespace_id_iid_unique' \
            'CREATE UNIQUE INDEX index_issues_on_namespace_id_iid_unique ON issues(namespace_id,iid)'
        deny_current 'Invalid SQLx 415 issue namespaces' \
            'ALTER TABLE issues DROP CONSTRAINT fk_c78fbacd64' \
            'ALTER TABLE issues ADD CONSTRAINT fk_c78fbacd64 FOREIGN KEY(namespace_id) REFERENCES namespaces(id) ON DELETE CASCADE'
        deny_current 'Inconsistent SQLx 415 issue namespace' \
            'ALTER TABLE issues DISABLE TRIGGER assign_issue_project;
             UPDATE issues i SET namespace_id=p.namespace_id FROM projects p WHERE p.id=i.project_id;
             ALTER TABLE issues ENABLE TRIGGER assign_issue_project' \
            'UPDATE issues i SET namespace_id=p.project_namespace_id FROM projects p WHERE p.id=i.project_id'
    fi
    if [[ $fixture_version == 41[45] ]]; then
        deny_current 'Cannot replay SQLx 414 populated features' \
            "INSERT INTO features VALUES(9,'example',now(),now())" \
            'DELETE FROM features'
        deny_current 'Invalid SQLx 414 features shape' \
            'ALTER TABLE features RENAME COLUMN key TO absent' \
            'ALTER TABLE features RENAME COLUMN absent TO key'
        deny_current 'Invalid SQLx 414 features shape' \
            'DROP INDEX index_features_on_key' \
            'CREATE UNIQUE INDEX index_features_on_key ON features(key)'
        deny_current 'Invalid SQLx 414 features shape' \
            'ALTER SEQUENCE features_id_seq OWNED BY NONE' \
            'ALTER SEQUENCE features_id_seq OWNED BY features.id'
    fi
    if [[ $fixture_version == 41[3-5] ]]; then
        deny_current 'Invalid SQLx 413 project namespaces' \
            'ALTER TABLE projects DISABLE TRIGGER "Maintain_project_namespace"' \
            'ALTER TABLE projects ENABLE TRIGGER "Maintain_project_namespace"'
        deny_current 'Invalid SQLx 413 project namespaces' \
            'ALTER TABLE projects DROP CONSTRAINT fk_6ca23af0a3' \
            'ALTER TABLE projects ADD CONSTRAINT fk_6ca23af0a3 FOREIGN KEY(project_namespace_id) REFERENCES namespaces(id) ON DELETE CASCADE'
        deny_current 'Inconsistent SQLx 413 project namespace' \
            "UPDATE namespaces SET name='wrong' WHERE kind='project'" \
            "UPDATE namespaces n SET name=coalesce(p.name,p.path) FROM projects p WHERE p.project_namespace_id=n.id"
    fi
    if [[ $fixture_version == 41[2-5] ]]; then
        deny_current 'Invalid SQLx 412 namespace details' \
            'ALTER TABLE namespaces DISABLE TRIGGER sync_namespace_details' \
            'ALTER TABLE namespaces ENABLE TRIGGER sync_namespace_details'
        deny_current 'Invalid SQLx 412 namespace details' \
            'ALTER TABLE namespace_details RENAME COLUMN description TO absent' \
            'ALTER TABLE namespace_details RENAME COLUMN absent TO description'
        deny_current 'Missing SQLx 412 namespace details' \
            'DELETE FROM namespace_details WHERE namespace_id=(SELECT min(id) FROM namespaces)' \
            'INSERT INTO namespace_details(namespace_id,created_at,updated_at,description,deletion_scheduled_at)
             SELECT id,created_at,updated_at,description,deletion_marked_at FROM namespaces WHERE id=(SELECT min(id) FROM namespaces)'
    fi
    if [[ $fixture_version == 41[1-5] ]]; then
        source_sql <<'SQL'
BEGIN;
INSERT INTO namespaces(kind,path,name) VALUES('group','archive-parent','Parent') RETURNING id AS parent_id \gset
INSERT INTO namespaces(kind,path,name,parent_id) VALUES('group','child','Child',:parent_id) RETURNING id AS child_id \gset
UPDATE namespace_settings SET archived=true WHERE namespace_id=:parent_id;
SELECT true AS inherited WHERE forge_group_archived(:parent_id) AND forge_group_archived(:child_id)
    AND NOT (SELECT archived FROM namespace_settings WHERE namespace_id=:child_id) \gset
UPDATE namespace_settings SET archived=false WHERE namespace_id=:parent_id;
SELECT true AS cleared WHERE NOT forge_group_archived(:parent_id) AND NOT forge_group_archived(:child_id) \gset
ROLLBACK;
SQL
        deny_current 'Invalid SQLx 411 group archive function' \
            'CREATE OR REPLACE FUNCTION public.forge_group_archived(group_id bigint) RETURNS boolean LANGUAGE sql STABLE AS $$ SELECT false $$' \
            "$(<migrations/0411_group_archived.sql)"
    fi
    failed=402
    missing=401
    gap=400
    if [[ $fixture_version == 40[5-9] || $fixture_version == 41[0-5] ]]; then
        references=(badges deploy_tokens pages_deployments snippets)
        if [[ $fixture_version == 40[6-9] || $fixture_version == 41[0-5] ]]; then references+=(project_group_links); fi
        if [[ $fixture_version == 40[7-9] || $fixture_version == 41[0-5] ]]; then references+=(integrations); fi
        if [[ $fixture_version == 40[89] || $fixture_version == 41[0-5] ]]; then references+=(issues); fi
        for table in "${references[@]}"; do
            deny_current "Invalid SQLx $fixture_version project references" \
                "ALTER TABLE $table DROP CONSTRAINT ${table}_project_id_fkey" \
                "ALTER TABLE $table ADD CONSTRAINT ${table}_project_id_fkey FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE"
        done
    fi
    invalid="Invalid SQLx $fixture_version project references"
    deny_current "$invalid" 'ALTER TABLE project_group_links ALTER COLUMN project_id DROP NOT NULL' \
        'ALTER TABLE project_group_links ALTER COLUMN project_id SET NOT NULL'
    deny_current "$invalid" 'ALTER TABLE integrations ALTER COLUMN project_id SET NOT NULL' \
        'ALTER TABLE integrations ALTER COLUMN project_id DROP NOT NULL'
    for table in project_group_links integrations; do
        change="ALTER TABLE $table DROP CONSTRAINT ${table}_project_id_fkey,
            ADD CONSTRAINT ${table}_project_id_fkey FOREIGN KEY(project_id) REFERENCES"
        parent='projects(storage_id)'
        if [[ $fixture_version == 40[7-9] || $fixture_version == 41[0-5] || $fixture_version == 406 && $table == project_group_links ]]; then
            parent='projects(id)'
            deny_current "$invalid" "$change namespaces(id) ON DELETE CASCADE" "$change $parent ON DELETE CASCADE"
        fi
        for clause in '' 'ON DELETE CASCADE NOT VALID' 'ON UPDATE CASCADE ON DELETE CASCADE' \
                      'ON DELETE CASCADE DEFERRABLE' 'MATCH FULL ON DELETE CASCADE'; do
            deny_current "$invalid" "$change $parent $clause" "$change $parent ON DELETE CASCADE"
        done
    done
    future=416
else
    failed=388
    missing=394
    gap=393
    future=401
fi
deny_current 'history does not match' "UPDATE _sqlx_migrations SET success=false WHERE version=$failed" \
    "UPDATE _sqlx_migrations SET success=true WHERE version=$failed"
deny_current 'history does not match' "UPDATE _sqlx_migrations SET version=$gap WHERE version=$missing" \
    "UPDATE _sqlx_migrations SET version=$missing WHERE version=$gap"
if [[ $fixture_version == 400 || $fixture_version == 40[3-9] || $fixture_version == 41[0-5] ]]; then
    for branch in trunk ''; do
        deny_current 'Cannot replay namespaces.default_branch_name on CE' \
            "INSERT INTO namespaces(kind,path,name,default_branch_name) VALUES('group','fixture','Fixture','$branch')" \
            "DELETE FROM namespaces WHERE full_path='fixture'"
    done
    invalid="Invalid SQLx $fixture_version namespaces.default_branch_name column"
    hide='ALTER TABLE namespaces RENAME COLUMN default_branch_name TO absent'
    restore='ALTER TABLE namespaces RENAME COLUMN absent TO default_branch_name'
    deny_current "$invalid" "$hide" "$restore"
    length_check='CHECK (char_length(default_branch_name) <= 255)'
    for definition in 'text' 'text CHECK (char_length(default_branch_name) <= 256)' \
            "varchar $length_check" "text DEFAULT 'main' $length_check" \
            "text NOT NULL DEFAULT 'main' $length_check; ALTER TABLE namespaces ALTER COLUMN default_branch_name DROP DEFAULT"; do
        deny_current "$invalid" "$hide; ALTER TABLE namespaces ADD COLUMN default_branch_name $definition" \
            "ALTER TABLE namespaces DROP COLUMN default_branch_name; $restore"
    done
fi
[[ $(check_schema migrations "$fixture_version" "$git_id" "$wiki_head") == "$fixture_count" ]]
source_sql -c "INSERT INTO _sqlx_migrations(version,description,success,checksum,execution_time)
    VALUES($future,'future',true,sha384('future'::bytea),0)"
if check_schema migrations "$future" "$git_id" "$wiki_head" 2>"$root/error"; then exit 1; fi
grep -Fxq "Unsupported SQLx migration $future" "$root/error"
echo "Verified the restored $fixture_version fixture and rejected unsupported state, missing schema and invalid histories."
