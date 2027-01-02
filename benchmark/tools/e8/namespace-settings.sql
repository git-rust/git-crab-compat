-- Only the 410 SQL defaults can be reproduced without transferring the settings.
BEGIN READ ONLY;
SET LOCAL search_path=pg_catalog,public;
SET LOCAL row_security=off;
SELECT :'schema' IN ('412','413','414','415') AS details, :'schema' IN ('413','414','415') AS project_namespaces,
       :'schema'='415' AND :'ce'::boolean AS issue_namespaces \gset
WITH selected AS (
\if :ce
    SELECT n.id,n.type,n.type='Project' AS is_project,true AS supported
    FROM public.namespaces n JOIN (
        SELECT parent AS id,'User' AS kind FROM jsonb_to_recordset(:'snapshot'::jsonb->'users') u(parent bigint)
        UNION ALL
        SELECT coalesce(:'snapshot'::jsonb#>>'{group,target}',:'snapshot'::jsonb->>'group')::bigint,'Group'
        UNION ALL
        SELECT own,'Project' FROM jsonb_to_recordset(:'snapshot'::jsonb->'projects') p(own bigint)
    ) fixture ON fixture.id=n.id AND fixture.kind=n.type
\else
    SELECT id,description,deletion_marked_at,created_at,kind='project' AS is_project,
           (kind IN ('user','group') OR (:'project_namespaces'::boolean AND kind='project')) AND NOT archived AND default_branch_name IS NULL AND allow_mfa_for_subgroups
           AND setup_for_company IS NULL AND jobs_to_be_done IS NULL AS supported
    FROM public.namespaces
\endif
)
SELECT
\if :ce
    count(*)=9 AND count(DISTINCT n.id)=9
\else
    count(*)=CASE WHEN :'project_namespaces'::boolean THEN 9 ELSE 5 END AND count(DISTINCT n.id)=count(*)
    AND count(*) FILTER (WHERE n.is_project)=CASE WHEN :'project_namespaces'::boolean THEN 4 ELSE 0 END
    AND (SELECT count(*) FROM public.namespace_settings)=5
    AND (SELECT count(*) FROM public.namespaces WHERE kind='group')=1
\endif
    AND bool_and(n.supported IS TRUE AND NOT EXISTS (
        SELECT FROM public.compliance_management_frameworks WHERE namespace_id=n.id)
        AND ((n.is_project AND s.namespace_id IS NULL) OR
             (NOT n.is_project AND s.namespace_id IS NOT NULL
              AND isfinite(s.created_at) IS TRUE AND isfinite(s.updated_at) IS TRUE
              AND encode(sha256(convert_to((to_jsonb(s) - ARRAY['namespace_id','created_at','updated_at'])::text,
                                           'UTF8')),'hex')='a7ac93212d26e84044c6dd2ed6d5cc06005cf22158af88c17f2c3db264d8330f'))) AS supported
\if :details
    ,count(d.namespace_id)=count(*) AND bool_and((
        isfinite(d.created_at) AND isfinite(d.updated_at)
\if :ce
        AND CASE n.type
            WHEN 'Project' THEN p.id IS NOT NULL AND d.state_metadata='{}' AND d.creator_id IS NULL AND d.deletion_scheduled_at IS NULL
                AND d.description IS NOT DISTINCT FROM p.description
                AND d.description_html IS NOT DISTINCT FROM p.description_html
                AND d.cached_markdown_version IS NOT DISTINCT FROM p.cached_markdown_version
            WHEN 'User' THEN d.state_metadata='{}' AND d.creator_id IS NULL AND d.deletion_scheduled_at IS NULL
                AND d.description IS NULL AND d.description_html IS NULL AND d.cached_markdown_version IS NULL
            WHEN 'Group' THEN d.description IS NULL AND d.description_html IS NULL AND d.cached_markdown_version IS NULL
                AND d.creator_id=g.user_id AND (d.deletion_scheduled_at AT TIME ZONE 'UTC')::date=g.marked_for_deletion_on
                AND g.user_id IN (
                    SELECT coalesce(u.uid,u.id) FROM jsonb_to_recordset(:'snapshot'::jsonb->'users') u(uid bigint,id bigint,parent bigint)
                    JOIN public.projects owned ON owned.namespace_id=u.parent
                    JOIN jsonb_to_recordset(:'snapshot'::jsonb->'projects') r(own bigint) ON r.own=owned.project_namespace_id
                )
                AND d.state_metadata->'deletion_scheduled_by_user_id'=to_jsonb(g.user_id)
                AND (NOT d.state_metadata ? 'last_changed_by_user_id' OR d.state_metadata->'last_changed_by_user_id'=to_jsonb(g.user_id))
                AND d.state_metadata->>'last_error' IS NULL
                AND (NOT d.state_metadata ? 'last_updated_at' OR (
                    jsonb_typeof(d.state_metadata->'last_updated_at')='string'
                    AND pg_input_is_valid(d.state_metadata->>'last_updated_at','timestamptz')
                ))
                AND d.state_metadata - ARRAY['deletion_scheduled_by_user_id','last_changed_by_user_id','last_error','last_updated_at']='{}'
        END
\else
        AND (SELECT count(*) FROM public.namespace_details)=CASE WHEN :'project_namespaces'::boolean THEN 9 ELSE 5 END
        AND d.created_at=n.created_at AND d.description IS NOT DISTINCT FROM n.description AND d.description_html IS NULL
\if :project_namespaces
        AND CASE WHEN n.is_project THEN p.id IS NOT NULL AND n.deletion_marked_at IS NULL
                 AND n.description IS NOT DISTINCT FROM CASE WHEN NOT p.description_is_null THEN p.description END
                 ELSE n.description IS NULL END
\else
        AND n.description IS NULL
\endif
        AND d.cached_markdown_version IS NULL AND d.creator_id IS NULL AND d.state_metadata='{}'
        AND d.deletion_scheduled_at IS NOT DISTINCT FROM n.deletion_marked_at
\endif
    ) IS TRUE) AS details_supported
\endif
\if :issue_namespaces
    ,bool_and(NOT EXISTS (SELECT FROM public.issues i WHERE i.project_id=p.id
                          AND i.namespace_id IS DISTINCT FROM n.id)) AS issue_namespaces_supported
\endif
FROM selected n LEFT JOIN public.namespace_settings s ON s.namespace_id=n.id
\if :details
LEFT JOIN public.namespace_details d ON d.namespace_id=n.id
\if :ce
LEFT JOIN public.projects p ON p.project_namespace_id=n.id
LEFT JOIN public.group_deletion_schedules g ON g.group_id=n.id
\elif :project_namespaces
LEFT JOIN public.projects p ON p.project_namespace_id=n.id
\endif
\endif
\gset
\if :supported
\else
DO $$ BEGIN RAISE EXCEPTION 'Unsupported SQLx 410 namespace settings'; END $$;
\endif
\if :details
\if :details_supported
\else
DO $$ BEGIN RAISE EXCEPTION 'Unsupported SQLx 412 namespace details'; END $$;
\endif
\endif
\if :issue_namespaces
\if :issue_namespaces_supported
\else
DO $$ BEGIN RAISE EXCEPTION 'Unsupported SQLx 415 CE issue namespace'; END $$;
\endif
\endif
ROLLBACK;
