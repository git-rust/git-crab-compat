# shellcheck shell=bash
check_schema_version() {
    local version=$1
    case $version in
        28[4-9]|29[0-9]|30[0-9]|31[01]|31[5-9]|320|387|395|399|400|40[3-9]|41[0-5]) ;;
        *)
            if [[ $version =~ ^[0-9]+$ ]]; then
                echo "Unsupported SQLx migration $version" >&2
            else
                echo 'No valid SQLx migration version found.' >&2
            fi
            echo 'Reverse conversion requires a complete SQLx history ending at 284-311 or 315-320, or a pinned tree at 387, 395, 399, 400, 403, 404, 405, 406, 407, 408, 409, 410, 411, 412, 413, 414 or 415.' >&2
            return 1 ;;
    esac
}

# The server embeds migrations from its own revision. A separate driver
# checkout can be newer, or lack a previously built candidate's history.
check_candidate_schema() {
    local revision=$1 files version versions
    [[ $revision =~ ^[0-9a-f]{40}$ ]] || { echo 'Invalid E8_FORGE_SHA' >&2; return 1; }
    if ! files=$(GIT_NO_LAZY_FETCH=1 git -C server ls-tree --name-only "$revision:migrations" 2>/dev/null); then
        if [[ ${2:-} == --require-local || -f migrations/0403_defaults.sql ]]; then
            echo 'Candidate migrations unavailable locally. Fetch the server revision in the GitCrab checkout before preparing the lab.' >&2
            return 1
        fi
        echo 'Candidate migrations unavailable locally. Schema check deferred to the restored checkpoint.' >&2
        return 0
    fi
    versions=$(awk -F_ '/^[0-9]+_.*[.]sql$/ {print $1+0}' <<<"$files") || return 1
    version=$(awk '$1>v {v=$1} END {print v}' <<<"$versions") || return 1
    check_schema_version "$version" || return 1
    if (( version > 320 )); then
        local tree
        tree=$(GIT_NO_LAZY_FETCH=1 git -C server rev-parse --verify "$revision:migrations") || return 1
        case "$version:$tree" in
            387:ac2d6c7823aaf7635c90c0a35fd047b5ffbeafc2) ;;
            395:a3f1e6bbc79dba8e37b0745b9ad778d13217ea35) ;;
            399:2f00e67e3423e67d8c10a8269d0050c4f15f7163) ;;
            400:03f7786c88ff1463ac928dc6d852d6fbcb25ecd8) ;;
            403:fb6855a40b1f622d3c50633dc36ef0bbc6c74310) ;;
            404:2dc0b3ea3bdfc0d3661920e51be94a96e2b2678b) ;;
            405:5fa135940b874bc389755656e416f7d4195d403f) ;;
            406:fbbbdcc4f4269f13752cfee28a851ecf93cda779) ;;
            407:9d9b06ab373bef0d2e33207cd01dd34d6983d949) ;;
            408:cd371aa2db9b626e58c253fc5b471fa23dad568b) ;;
            409:d3e440e36f71fab4c2491fc5fbef6e639c9c46b9) ;;
            410:aef57ac2e21dcac82afc26001db35b08d8da8290) ;;
            411:2ca1b5cc25c16656393f9994d40f5ae7c2e62f7f) ;;
            412:40ad21b61498a74a0638ad953facac65d03185a7) ;;
            413:8bc5588684e35d4dfe7450502793a1c19d34acd1) ;;
            414:12c322df7120804769ee2ad1c75f28f19ffe4c06) ;;
            415:0666ccd293902eb9553d5ab124f0a80b3ad08476) ;;
            *) echo "Unexpected SQLx $version migration tree" >&2; return 1 ;;
        esac
    fi
    check_sqlx_prefix "$version" <<<"$versions" || {
        echo "SQLx migration history does not match the supported GitCrab schema through $version." >&2
        return 1
    }
}

check_sqlx_prefix() {
    local version=$1
    if [[ $version == 40[3-9] || $version == 41[0-5] ]]; then
        awk -v end="$version" '$1 !~ /^(40[1-9]|41[0-5])$/ || $1 != 400 + NR { bad=1 }
             END { if (bad || NR != end-400) {
                 printf "Expected SQLx migrations 401"
                 for (n=402; n<=end; ++n) printf ", %d", n
                 print "."
                 exit 1
             } }' >&2
        return
    fi
    # Pin the complete historical prefix even if both copies omit a file.
    # Integrity checks include the current dump even when replay is unsupported.
    local prefix=$((version < 311 ? version : 311))
    awk -v count="$((258 + prefix - 284))" -v prefix="$prefix" -v end="$version" '
        BEGIN {
            gaps = "95 103 147 149 150 152 155 156 157 160 162 166 167 168 171 172 173 175 177 180 181 182 227 278 282 283"
            gaps = gaps " 312 313 314 329 333 334 335 336 337 342 343 344 345 346 347 348 349 352 353 354 358 359 375 379 380 393"
            split(gaps, missing)
            for (i in missing) absent[missing[i]]=1
            later=311
        }
        $1<=311 {
            n++
            expected++
            while (expected in absent) expected++
            if ($1!=expected && !mismatch) {
                printf "Expected SQLx migration %d, found %d.\n", expected, $1
                mismatch=1
            }
        }
        $1>311 {
            later++
            while (later in absent) later++
            if ($1!=later) {
                printf "Expected SQLx migration %d, found %d.\n", later, $1
                exit 1
            }
            # The suffix must start only after the complete prefix through 311.
            if (n!=count) exit 1
        }
        END {
            if (n!=count) {
                printf "Expected %d migrations through %d, found %d.\n", count, prefix, n
                exit 1
            }
            if (mismatch || later!=(end>311 ? end : 311)) exit 1
        }' >&2
}

# SQLx stores a SHA-384 digest of the SQL bytes. Check the entire applied
# prefix before using a version number to interpret an offline checkpoint.
check_schema() {
    local dir=$1 version=$2 count empty
    check_schema_version "$version" || return 1
    count=$(check_sqlx_history "$dir" "$version") || return 1
    if (( version < 400 )); then
        empty=$(source_sql -c "SELECT NOT EXISTS (
            SELECT FROM pg_attribute WHERE attrelid=to_regclass('public.namespaces')
                AND attname='default_branch_name' AND NOT attisdropped)") || return 1
        [[ $empty == t ]] || { echo 'Unexpected namespaces.default_branch_name before SQLx 400' >&2; return 1; }
    fi
    if (( version >= 302 )); then
        # The inventory only lists populated tables. Require both new tables
        # to exist, but never transfer a migration run or its resume state.
        empty=$(source_sql -c 'SELECT NOT EXISTS (SELECT FROM public.migration_runs)
            AND NOT EXISTS (SELECT FROM public.migration_checkpoints)') || return 1
        [[ $empty == t ]] || { echo 'Cannot replay migration state on CE' >&2; return 1; }
    fi
    if (( version >= 303 )); then
        # These E7 relations have no reverse mapping. Check the columns added
        # to existing tables and only reference new tables once they exist.
        local -a unmapped=(
            [303]='SELECT restricted FROM public.gitlab_account_imports'
            [304]='SELECT thread_id, updated_at FROM public.commit_comments'
            [305]='SELECT resolved_by, resolved_at FROM public.issue_notes'
            [306]='SELECT FROM public.snippet_notes'
            [307]='SELECT FROM public.review_note_awards'
            [308]='SELECT FROM public.resource_events'
            [309]='SELECT FROM public.review_context_commits'
            [310]='SELECT FROM public.label_subscriptions'
            [311]='SELECT FROM public.release_milestones'
            [315]='SELECT FROM public.ci_pipelines WHERE name IS NOT NULL'
            [316]='SELECT FROM public.ci_jobs WHERE erased_at IS NOT NULL'
            [317]='SELECT 1 FROM public.ci_resource_groups
                   UNION ALL SELECT 1 FROM public.ci_jobs WHERE resource_group_id IS NOT NULL'
            [318]='SELECT last_edited_by FROM public.wiki_notes'
            [320]='SELECT starred_since FROM public.project_stars'
            [396]='SELECT FROM public.project_avatars'
            [397]='SELECT FROM public.review_work_items'
            [398]='SELECT created_at FROM public.project_group_links'
            [399]='SELECT FROM public.wiki_activity'
        )
        local i query='SELECT true'
        for i in "${!unmapped[@]}"; do
            (( i <= version )) || continue
            query+=" AND NOT EXISTS (${unmapped[i]})"
        done
        empty=$(source_sql -c "$query") || return 1
        [[ $empty == t ]] || { echo 'Cannot replay additional project data on CE' >&2; return 1; }
    fi
    if (( version >= 319 )); then
        # Migration 319 repairs slugs in place, leaving the table counts unchanged.
        local page
        [[ -n ${3:-} ]] || { echo 'Missing Git project ID for wiki verification' >&2; return 1; }
        [[ ${4:-} =~ ^[0-9a-f]{40}$ ]] || { echo 'Missing wiki commit for verification' >&2; return 1; }
        page=$(source_sql -v project="$3" -v head="$4" <<'SQL'
SELECT (SELECT count(*) FROM public.wiki_commits)=1
   AND (SELECT count(*) FROM public.wiki_edits)=1
   AND EXISTS (
       SELECT FROM public.wiki_edits e JOIN public.wiki_commits c USING (seq,project_id)
       WHERE e.project_id=:'project'::uuid AND c.sha=:'head' AND e.file_path='Guide.md'
           AND e.slug='Guide' AND e.title='Guide' AND NOT e.removed
           AND e.format='markdown' AND e.content='Review steps' AND e.front_matter='{}'::jsonb
   );
SQL
        ) || return 1
        [[ $page == t ]] || { echo 'Cannot replay unexpected wiki page on CE' >&2; return 1; }
    fi
    if (( version > 320 )); then
        check_early_state "$version" || return 1
        check_late_state || return 1
        if [[ $version == 395 || $version == 399 || $version == 400 || $version == 40[3-9] || $version == 41[0-5] ]]; then
            check_current_state || return 1
        fi
    fi
    if [[ $version == 400 || $version == 40[3-9] || $version == 41[0-5] ]]; then
        local valid
        valid=$(source_sql <<'SQL'
SELECT EXISTS (
    SELECT FROM pg_attribute a JOIN pg_constraint c ON c.conrelid=a.attrelid AND c.conkey=ARRAY[a.attnum]
    WHERE a.attrelid='public.namespaces'::regclass AND a.attname='default_branch_name'
      AND NOT a.attisdropped AND a.atttypid='text'::regtype AND NOT a.attnotnull AND NOT a.atthasdef
      AND c.contype='c' AND c.convalidated
      AND pg_get_expr(c.conbin,c.conrelid)='(char_length(default_branch_name) <= 255)'
);
SQL
        ) || return 1
        [[ $valid == t ]] || { echo "Invalid SQLx $version namespaces.default_branch_name column" >&2; return 1; }
        empty=$(source_sql -c 'SELECT NOT EXISTS (
            SELECT FROM public.namespaces WHERE default_branch_name IS NOT NULL)') || return 1
        [[ $empty == t ]] || { echo 'Cannot replay namespaces.default_branch_name on CE' >&2; return 1; }
    fi
    echo "$count"
}

# Every recorded migration counts, including failures above the last success.
check_sqlx_history() {
    local dir=$1 version=$2 expected actual
    if [[ $version == 40[3-9] || $version == 41[0-5] ]]; then
        local file files=("$dir"/*.sql)
        local names=(0401_schema.sql 0402_integrity.sql 0403_defaults.sql
                     0404_application_settings.sql 0405_project_references.sql 0406_project_group_links.sql
                     0407_integration_project_id.sql 0408_issue_projects.sql 0409_feature_gates.sql
                     0410_namespace_settings.sql 0411_group_archived.sql 0412_namespace_details.sql
                     0413_project_namespaces.sql 0414_features.sql 0415_issue_namespaces.sql)
        [[ ${#files[@]} == "$((version-400))" ]] || return 1
        for file in "${names[@]:0:version-400}"; do
            [[ -f $dir/$file && ! -L $dir/$file ]] || return 1
        done
    fi
    expected=$(cd "$dir" && LC_ALL=C sha384sum [0-9][0-9][0-9][0-9]_*.sql |
        awk -v end="$version" '
            {v=substr($2,1,4)+0}
            v<=end {print v, $1; last=v}
            END {if (last!=end) exit 1}') || return 1
    actual=$(source_sql -F ' ' -c "SELECT version,CASE WHEN success THEN encode(checksum,'hex') END
        FROM _sqlx_migrations ORDER BY version") || return 1
    if [[ -z $expected || $actual != "$expected" ]] || ! check_sqlx_prefix "$version" <<<"$expected"; then
        echo "SQLx migration history does not match the supported GitCrab schema through $version." >&2
        return 1
    fi
    if [[ $version == 387 || $version == 395 || $version == 399 || $version == 400 || $version == 40[3-9] || $version == 41[0-5] ]]; then
        local digest
        digest=$(sha256sum <<<"$expected") || return 1
        case "$version:${digest%% *}" in
            387:691dbc21ebea6e404b96a982adfdac44072db8c7fc2c9b3b2f79e9f25e5419e1) ;;
            395:d2c643c5049b1d94ddfe8277c70128fbd1a8581538ebe27a176d7f8133909996) ;;
            399:f7c67ce52e931e20be50aabb83c5bfb151e4f82c333917a31659651387723ef3) ;;
            400:521509d4d9bf557cef223b682b8793aac2b464c3808779277169083bfee3ebde) ;;
            403:b401787677da964f9ba24fa33981a0edfab038b8acfc237c6a5e9d1830af25a0) ;;
            404:095c69c6f9104fc7e85a7a3e4d7f44e8652f98379e80ee8c65d12df0b12d40a7) ;;
            405:8314a30cb6c5ec8f6bd07ebe5e91f4139d8516f9926ee968070a5f10440fb2af) ;;
            406:c06f0546829da29bd4a741d5241aa2b8a762041d7b760c5ed4f5d23fca6a3c03) ;;
            407:f4ef9cc34535b32e27a627a511d677d98fda3f1bd45766762043935269df0587) ;;
            408:9a16f45b167cd17bc3b2663cc7c22ac287bb81bc0f1f20ee63eb232e984de475) ;;
            409:460f53cba6ace32350f80cdc05391b354a4298d4bc781ec84c38cdaea9e42545) ;;
            410:472653f12a4a3adaf89bd296c35478a86fb03e9c519ebb3c7a82f1444175059e) ;;
            411:bcbefc10db53803190b7bfc2722d27596257b012b151f03eceea1596b75848c2) ;;
            412:d176c739e2dda920ab9bd4f431138b9dece30a7dbc8eb081791fb4c69131876e) ;;
            413:8fc305c80c7cc2cdd5680dbbb2aaeade5783259c98d5add591413dec7fde333a) ;;
            414:55e7d6f1392f1c224ac72f65542f2fa6a373a87604df39e969c1a8a74aeb3fdc) ;;
            415:2d694a7c35f95771aa95f37cbc5999eedd2846c8e82e9990f2ce6a954fde4ea6) ;;
            *) echo "Unexpected SQLx $version checksums" >&2; return 1 ;;
        esac
    fi
    wc -l <<<"$expected"
}

# Include every populated table, even if the recorded migration version is older.
source_inventory() {
    source_sql <<'SQL'
SELECT format('select %L, count(*) from %I.%I having count(*)>0', relname,schemaname,relname)
FROM pg_stat_user_tables WHERE schemaname='public' ORDER BY relname COLLATE "C"
\gexec
SQL
}

# Migration 294 added group visits. Older checkpoints store only project visits.
visit_table() {
    if (( $1 >= 294 )); then echo navigation_namespace_visits; else echo navigation_project_visits; fi
}
