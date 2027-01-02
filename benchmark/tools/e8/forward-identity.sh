# shellcheck shell=bash
# Capture only the four synthetic principals and their direct grants from the frozen CE database.
capture_forward_identity() {
    local users projects
    users=$(jq -ce '[.[]|{id,username}]|select(length==4)' "$E7_CE_CREDS") || return 1
    projects=$(jq -ce '.projects' "$manifest") || return 1
    ce -v users="$users" -v projects="$projects" -v g="$(<"$source/group")" -v label="$E7_LABEL" \
        -v features="${5:-false}" -v project_namespaces="${4:-false}" -v current="$1" -v branches="${2:-false}" -v gates="${3:-false}" <<'SQL'
BEGIN READ ONLY;
SET LOCAL TIME ZONE 'UTC';
\if :gates
SET LOCAL row_security=off;
\endif
WITH people AS (
    SELECT u.id,u.username,n.id AS parent,u.current_sign_in_at,u.last_sign_in_at,u.confirmed_at,
           u.last_activity_on,u.color_scheme_id
\if :current
           ,u.updated_at AT TIME ZONE 'UTC' AS updated_at
\endif
    FROM jsonb_to_recordset(:'users'::jsonb) m(id bigint,username text)
    JOIN users u ON u.id=m.id AND u.username=m.username
    JOIN namespaces n ON n.owner_id=u.id AND n.type='User' AND n.parent_id IS NULL AND n.path=u.username
    WHERE u.state='active' AND NOT u.admin AND u.external IS NOT TRUE AND coalesce(u.user_type,0)=0
      AND u.color_scheme_id BETWEEN 1 AND 7 AND n.shared_runners_enabled
      AND NOT n.allow_descendants_override_disabled_shared_runners
\if :current
      AND n.request_access_enabled AND isfinite(u.updated_at)
\endif
      AND (u.last_sign_in_at IS NULL OR (u.current_sign_in_at IS NOT NULL AND u.last_sign_in_at<=u.current_sign_in_at))
), repos AS (
    SELECT p.id,p.path,p.project_namespace_id AS own,a.username AS owner
\if :project_namespaces
           ,p.description
\endif
    FROM jsonb_each_text(:'projects'::jsonb) m
    JOIN projects p ON p.id=m.value::bigint AND p.path=:'label'||'-'||m.key AND p.shared_runners_enabled
    JOIN people a ON a.parent=p.namespace_id AND a.id=p.creator_id
    JOIN namespaces child ON child.id=p.project_namespace_id AND child.parent_id=p.namespace_id
         AND child.type='Project' AND child.path=p.path
\if :current
    JOIN project_ci_cd_settings ci ON ci.project_id=p.id
    WHERE p.request_access_enabled AND p.remove_source_branch_after_merge
      AND ci.group_runners_enabled AND NOT ci.skip_branch_pipelines_for_mrs
\endif
), grants AS (
    SELECT m.id,m.source_id,m.user_id,m.created_by_id,m.created_at,m.access_level
    FROM members m JOIN repos p ON p.id=m.source_id AND m.member_namespace_id=p.own
    JOIN people u ON u.id=m.user_id LEFT JOIN people creator ON creator.id=m.created_by_id
    WHERE m.source_type='Project' AND m.type='ProjectMember' AND m.state=0 AND m.expires_at IS NULL
      AND m.created_at IS NOT NULL AND m.access_level IN (20,30)
      AND (m.created_by_id IS NULL OR creator.id IS NOT NULL)
)
SELECT jsonb_build_object('users',(SELECT jsonb_agg(u ORDER BY id) FROM people u),
    'projects',(SELECT jsonb_agg(p ORDER BY id) FROM repos p),
    'members',(SELECT jsonb_agg(m ORDER BY id) FROM grants m),'group',n.id,'path',n.path)
\if :branches
    || jsonb_build_object('group_default_branch_unset', NOT EXISTS (
        SELECT FROM namespace_settings WHERE namespace_id=n.id AND default_branch_name IS NOT NULL))
\endif
\if :gates
    || jsonb_build_object('feature_gates_empty', NOT EXISTS (SELECT FROM public.feature_gates))
\endif
\if :features
    || jsonb_build_object('features_empty', NOT EXISTS (SELECT FROM public.features))
\endif
FROM namespaces n WHERE n.type='Group' AND n.parent_id IS NULL AND n.state=2 AND n.id=(:'g'::jsonb->>'id')::bigint
  AND n.path=:'g'::jsonb->>'full_path' AND n.path=:'label'||'-team-deletion_scheduled-'||n.id
  AND n.shared_runners_enabled AND NOT n.allow_descendants_override_disabled_shared_runners
\if :current
  AND n.request_access_enabled
  AND NOT EXISTS (SELECT FROM members WHERE requested_at IS NOT NULL AND
      ((source_type='Namespace' AND source_id=n.id) OR (source_type='Project' AND source_id IN (SELECT id FROM repos))))
\endif
  AND (SELECT shared_runners_enabled AND default_syntax_highlighting_theme=1 FROM application_settings)
  AND (SELECT count(*)=4 AND count(DISTINCT id)=4 FROM people)
  AND (SELECT count(*)=4 AND count(DISTINCT id)=4 FROM repos)
  AND (SELECT count(*)=4 AND count(DISTINCT (source_id,user_id))=4 FROM grants)
  AND (SELECT count(*) FROM members WHERE source_type='Project' AND source_id IN (SELECT id FROM repos))=4;
COMMIT;
SQL
}

# Checking a manifest only verifies the lines that are still present.
check_forward_receipts() {
    local schema
    schema=$(target_db -c 'SELECT max(version) FROM _sqlx_migrations WHERE success') || return 1
    [[ $schema == 387 || $schema == 395 || $schema == 399 || $schema == 400 || $schema == 40[3-9] || $schema == 41[0-5] ]] || return 0
    [[ $(grep -Exc '^[0-9a-f]{64}  identity[.]json$' "$work/SHA256SUMS") == 1 &&
       $(grep -Exc '^[0-9a-f]{64}  queues/fetches$' "$work/ci/SHA256SUMS") == 1 ]] || {
        echo 'Missing or duplicate E8 identity or daily fetch checksum.' >&2
        return 1
    }
}

forward_identity() {
    local native_projects=projects project_namespaces=false mapping
    local schema snapshot current branches=false gates=false features=false fresh=false file=${work:?}/identity.json
    [[ $# == 1 && ( $1 == import || $1 == verify ) ]] || return 2
    schema=$(target_db -c 'SELECT max(version) FROM _sqlx_migrations WHERE success') || return 1
    case $schema in
        28[4-9]|29[0-9]|30[0-9]|31[01]|31[5-9]|320) [[ ! -e $file ]]; return ;;
        387) current=false ;;
        395|399) current=true ;;
        400) current=true; branches=true ;;
        40[3-9]|41[0-5]) current=true; branches=true; native_projects=forge_projects ;;
        *) echo 'Unsupported target schema for CE identity recovery.' >&2; return 1 ;;
    esac
    if [[ $schema == 40[3-9] || $schema == 41[0-5] ]]; then
        target_db -f tools/e8/application-settings.sql -f tools/e8/project-references.sql || return 1
    fi
    if [[ $schema == 409 || $schema == 41[0-5] ]]; then gates=true; fi
    if [[ $schema == 41[3-5] ]]; then project_namespaces=true; fi
    if [[ $schema == 41[45] ]]; then features=true; fi
    if [[ -e $file ]]; then
        [[ -s $file ]] || return 1
        snapshot=$(<"$file")
    else
        [[ $1 == import && ! -e $work/SHA256SUMS ]] || return 1
        snapshot=$(capture_forward_identity "$current" "$branches" "$gates" "$project_namespaces" "$features") || return 1
        [[ -n $snapshot ]] || { echo 'Missing CE identity or unsupported source policy.' >&2; return 1; }
        fresh=true
    fi
    if [[ $branches == true ]]; then
        jq -e '.group_default_branch_unset == true' <<<"$snapshot" >/dev/null || {
            echo 'Missing proof of an unset CE group default branch.' >&2
            return 1
        }
    fi
    if [[ $gates == true ]]; then
        jq -e '.feature_gates_empty == true' <<<"$snapshot" >/dev/null || {
            echo 'Missing proof of empty CE feature_gates.' >&2
            return 1
        }
    fi
    if [[ $features == true ]]; then
        jq -e '.features_empty == true' <<<"$snapshot" >/dev/null || {
            echo 'Missing proof of empty CE features.' >&2
            return 1
        }
    fi
    if [[ $schema == 41[0-5] ]]; then
        target_db -v schema="$schema" -v ce=false <tools/e8/namespace-settings.sql || return 1
        if [[ $fresh == true ]]; then
            ce -v schema="$schema" -v ce=true -v snapshot="$snapshot" <tools/e8/namespace-settings.sql || return 1
            snapshot=$(jq -ce --arg version "$schema" '.namespace_settings_default=true | .project_settings_absent=true
                | if $version>="412" then .namespace_details_checked=true else . end
                | if $version=="415" then .issue_namespaces_checked=true else . end' <<<"$snapshot") || return 1
        fi
        if [[ $schema == 415 ]]; then
            jq -e '.issue_namespaces_checked == true' <<<"$snapshot" >/dev/null || return 1
        fi
        if [[ $schema == 41[2-5] ]]; then
            jq -e '.namespace_details_checked == true and (.users | length) == 4 and (.projects | length) == 4
                and ([.group, .users[].parent, .projects[].own] |
                    all(.[]; type == "number" and . > 0 and . == floor and . <= 9223372036854775807)
                    and (unique | length) == 9)' <<<"$snapshot" >/dev/null || {
                echo 'Missing proof of CE namespace details.' >&2
                return 1
            }
        fi
        jq -e '.namespace_settings_default == true and .project_settings_absent == true' <<<"$snapshot" >/dev/null || {
            echo 'Missing proof of CE namespace defaults or absent project settings.' >&2
            return 1
        }
    fi
    if [[ $project_namespaces == true ]]; then
        jq -e 'all(.projects[]; has("description") and (.description == null or (.description|type) == "string"))' \
            <<<"$snapshot" >/dev/null || return 1
        mapping=$(target_db -v snap="$snapshot" <<'SQL'
SELECT jsonb_object_agg(p.id,jsonb_build_array(r.own,p.project_namespace_id))
FROM jsonb_to_recordset(:'snap'::jsonb->'projects') r(id bigint,owner text,path text,own bigint)
JOIN public.projects p ON p.id=r.id AND p.path=r.path AND p.owner=r.owner
HAVING count(DISTINCT p.project_namespace_id)=4;
SQL
        ) || return 1
        [[ -n $mapping ]] || return 1
        if [[ $fresh == true ]]; then
            snapshot=$(jq -ce --argjson map "$mapping" '.project_namespaces=$map' <<<"$snapshot") || return 1
        fi
        jq -e --argjson map "$mapping" '.project_namespaces==$map' <<<"$snapshot" >/dev/null || {
            echo 'Missing or changed SQLx 413 project namespace mapping.' >&2
            return 1
        }
    fi
    if [[ $fresh == true ]]; then
        # The driver seals this private file in SHA256SUMS before restart.
        (set -o noclobber; printf '%s\n' "$snapshot" > "$file") || return 1
    fi
    target_db -v project_namespaces="$project_namespaces" -v snap="$snapshot" -v label="$E7_LABEL" -v fresh="$fresh" -v current="$current" -v branches="$branches" <<SQL
\if :fresh
BEGIN ISOLATION LEVEL REPEATABLE READ;
\else
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
\endif
SET LOCAL TIME ZONE 'UTC';
SET LOCAL e8.snapshot = :'snap';
SET LOCAL e8.label = :'label';
SET LOCAL e8.fresh = :'fresh';
SET LOCAL e8.current = :'current';
\if :project_namespaces
\if :fresh
-- Repository import leaves a blank description. Never overwrite an independent edit.
UPDATE public.projects p SET description=coalesce(r.description,''),description_is_null=r.description IS NULL
FROM jsonb_to_recordset(:'snap'::jsonb->'projects') r(id bigint,description text)
WHERE p.id=r.id AND p.description='' AND NOT p.description_is_null AND r.description IS DISTINCT FROM '';
\endif
DO \$\$ BEGIN
    IF (SELECT count(*) FROM jsonb_to_recordset(current_setting('e8.snapshot')::jsonb->'projects') r(id bigint,description text)
        JOIN public.projects p ON p.id=r.id
        JOIN public.namespace_details d ON d.namespace_id=p.project_namespace_id
        WHERE p.description=coalesce(r.description,'') AND p.description_is_null=(r.description IS NULL)
            AND d.description IS NOT DISTINCT FROM r.description)<>4 THEN
        RAISE EXCEPTION 'Divergent SQLx 413 project descriptions';
    END IF;
END \$\$;
\endif
\if :branches
DO \$\$ BEGIN
    IF EXISTS (SELECT FROM namespaces WHERE default_branch_name IS NOT NULL)
    THEN RAISE EXCEPTION 'Unsupported target group default branch'; END IF;
END \$\$;
\endif
DO \$\$
DECLARE
    snapshot jsonb := current_setting('e8.snapshot')::jsonb;
    label text := current_setting('e8.label');
    fresh boolean := current_setting('e8.fresh')::boolean;
    check_updates boolean := current_setting('e8.current')::boolean;
    u record;
    m record;
    actor bigint;
    target uuid;
    principal text;
BEGIN
    IF (SELECT default_syntax_highlighting_theme FROM instance_settings WHERE singleton) IS DISTINCT FROM 1
       OR NOT EXISTS (SELECT FROM namespaces WHERE kind='group' AND id=(snapshot->>'group')::bigint
          AND full_path=snapshot->>'path' AND deletion_marked_at IS NOT NULL AND parent_id IS NULL
          AND shared_runners_enabled AND NOT allow_descendants_override_disabled_shared_runners)
       OR (SELECT count(*) FROM jsonb_to_recordset(snapshot->'projects') r(id bigint,owner text,path text)
            JOIN gitlab_repository_import_projects i ON i.source_id=r.id AND i.source_instance=label
            JOIN $native_projects p ON p.id=i.target_project AND p.api_id=i.source_id AND p.name=r.path
               AND p.owner=r.owner AND p.shared_runners_enabled
            JOIN namespaces n ON n.id=p.namespace_id AND n.kind='user' AND n.personal_owner=p.owner)<>4
       OR (SELECT count(DISTINCT id) FROM jsonb_to_recordset(snapshot->'users') a(id bigint))<>4
       OR (SELECT count(DISTINCT id) FROM jsonb_to_recordset(snapshot->'members') a(id bigint))<>4
       OR (SELECT count(*) FROM members)<>4
    THEN RAISE EXCEPTION 'Missing target identity, project parent or default policy'; END IF;

    IF check_updates THEN
        IF EXISTS (SELECT FROM namespaces WHERE request_access_enabled IS NOT TRUE)
           OR EXISTS (SELECT FROM membership_requests)
           OR EXISTS (SELECT FROM projects WHERE request_access_enabled IS NOT TRUE
                OR remove_source_branch_after_merge IS NOT TRUE OR group_runners_enabled IS NOT TRUE
                OR skip_branch_pipelines_for_mrs IS NOT FALSE)
        THEN RAISE EXCEPTION 'Unsupported target access, merge or runner policy'; END IF;
    END IF;

    FOR u IN SELECT * FROM jsonb_to_recordset(snapshot->'users') x(id bigint,username text,
        current_sign_in_at timestamptz,last_sign_in_at timestamptz,confirmed_at timestamptz,
        color_scheme_id bigint,last_activity_on date,updated_at timestamptz)
    LOOP
        SELECT a.username INTO STRICT principal FROM gitlab_account_imports i JOIN accounts a USING(username)
        JOIN namespaces n ON n.kind='user' AND n.personal_owner=a.username AND n.full_path=a.username
            AND n.parent_id IS NULL AND n.shared_runners_enabled AND NOT n.allow_descendants_override_disabled_shared_runners
        WHERE i.source_instance=label AND i.source_user=u.id AND i.username=u.username AND NOT i.restricted
          AND NOT a.blocked AND NOT a.instance_admin AND NOT a.resource_bot AND NOT a.external
          AND (a.primary_email IS NOT NULL)=(u.confirmed_at IS NOT NULL);
        IF fresh THEN
            UPDATE accounts SET current_sign_in_at=u.current_sign_in_at,last_sign_in_at=u.last_sign_in_at,
                account_confirmed_at=u.confirmed_at,last_activity_on=u.last_activity_on,color_scheme_id=u.color_scheme_id,
                sign_ins_tracked_from_creation=false
            WHERE username=principal AND current_sign_in_at IS NULL AND last_sign_in_at IS NULL
               AND account_confirmed_at IS NULL AND last_activity_on IS NULL AND color_scheme_id IS NULL;
            IF NOT FOUND THEN RAISE EXCEPTION 'Account history was already populated'; END IF;
        END IF;
        IF check_updates THEN
            IF isfinite(u.updated_at) IS NOT TRUE THEN RAISE EXCEPTION 'Invalid CE account update time'; END IF;
            IF fresh THEN
                -- The profile update fires account_updated_at even if the original timestamps match.
                UPDATE accounts SET updated_at=u.updated_at
                WHERE username=principal AND updated_at IS DISTINCT FROM u.updated_at;
            END IF;
            IF NOT EXISTS (SELECT FROM accounts WHERE username=principal AND updated_at=u.updated_at)
            THEN RAISE EXCEPTION 'Divergent CE account update time'; END IF;
        END IF;
        IF NOT EXISTS (SELECT FROM accounts WHERE username=principal AND NOT sign_ins_tracked_from_creation
          AND (current_sign_in_at,last_sign_in_at,account_confirmed_at,last_activity_on,color_scheme_id)
          IS NOT DISTINCT FROM (u.current_sign_in_at,u.last_sign_in_at,u.confirmed_at,u.last_activity_on,u.color_scheme_id))
        THEN RAISE EXCEPTION 'Divergent CE account history'; END IF;
    END LOOP;

    FOR m IN SELECT * FROM jsonb_to_recordset(snapshot->'members') x(id bigint,source_id bigint,user_id bigint,
        created_by_id bigint,created_at timestamptz,access_level integer)
    LOOP
        SELECT p.id,i.username,creator.api_id INTO STRICT target,principal,actor
        FROM gitlab_member_imports i JOIN $native_projects p ON p.id=i.project_id AND p.api_id=i.source_container
        JOIN gitlab_account_imports a ON a.source_instance=label AND a.source_user=i.source_user AND a.username=i.username
        LEFT JOIN gitlab_account_imports g ON g.source_instance=label AND g.source_user=m.created_by_id AND NOT g.restricted
        LEFT JOIN accounts creator ON creator.username=g.username
        JOIN members t ON t.project_id=p.id AND t.username=i.username AND t.created_at=i.source_created_at
            AND t.expires_at IS NULL AND t.role=CASE m.access_level WHEN 20 THEN 'reader' WHEN 30 THEN 'writer' END
        WHERE i.source_member=m.id AND i.source_container=m.source_id AND i.source_user=m.user_id
            AND i.access_level=m.access_level AND i.expires_at IS NULL AND i.source_created_at=m.created_at
            AND (m.created_by_id IS NULL OR creator.api_id IS NOT NULL);
        IF fresh THEN
            UPDATE members SET created_by_id=actor WHERE project_id=target AND username=principal AND created_by_id IS NULL;
            IF NOT FOUND THEN RAISE EXCEPTION 'Member creator was already populated'; END IF;
        END IF;
        IF NOT EXISTS (SELECT FROM members WHERE project_id=target AND username=principal
            AND created_by_id IS NOT DISTINCT FROM actor)
        THEN RAISE EXCEPTION 'Divergent member creator'; END IF;
    END LOOP;
END \$\$;
COMMIT;
SQL
}
