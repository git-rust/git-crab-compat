-- Only the 410 SQL defaults can be reproduced without transferring the settings.
BEGIN READ ONLY;
SET LOCAL search_path=pg_catalog,public;
SET LOCAL row_security=off;
WITH selected AS (
\if :ce
    SELECT n.id,n.type='Project' AS is_project,true AS supported
    FROM public.namespaces n JOIN (
        SELECT parent AS id,'User' AS kind FROM jsonb_to_recordset(:'snapshot'::jsonb->'users') u(parent bigint)
        UNION ALL
        SELECT coalesce(:'snapshot'::jsonb#>>'{group,target}',:'snapshot'::jsonb->>'group')::bigint,'Group'
        UNION ALL
        SELECT own,'Project' FROM jsonb_to_recordset(:'snapshot'::jsonb->'projects') p(own bigint)
    ) fixture ON fixture.id=n.id AND fixture.kind=n.type
\else
    SELECT id,false AS is_project,
           kind IN ('user','group') AND NOT archived AND default_branch_name IS NULL AND allow_mfa_for_subgroups
           AND setup_for_company IS NULL AND jobs_to_be_done IS NULL AS supported
    FROM public.namespaces
\endif
)
SELECT
\if :ce
    count(*)=9 AND count(DISTINCT n.id)=9
\else
    count(*)=5 AND count(DISTINCT n.id)=5 AND (SELECT count(*) FROM public.namespace_settings)=5
    AND (SELECT count(*) FROM public.namespaces WHERE kind='group')=1
\endif
    AND bool_and(n.supported IS TRUE AND NOT EXISTS (
        SELECT FROM public.compliance_management_frameworks WHERE namespace_id=n.id)
        AND ((n.is_project AND s.namespace_id IS NULL) OR
             (NOT n.is_project AND s.namespace_id IS NOT NULL
              AND isfinite(s.created_at) IS TRUE AND isfinite(s.updated_at) IS TRUE
              AND encode(sha256(convert_to((to_jsonb(s) - ARRAY['namespace_id','created_at','updated_at'])::text,
                                           'UTF8')),'hex')='a7ac93212d26e84044c6dd2ed6d5cc06005cf22158af88c17f2c3db264d8330f'))) AS supported
FROM selected n LEFT JOIN public.namespace_settings s ON s.namespace_id=n.id
\gset
\if :supported
\else
DO $$ BEGIN RAISE EXCEPTION 'Unsupported SQLx 410 namespace settings'; END $$;
\endif
ROLLBACK;
