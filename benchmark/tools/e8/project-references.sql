-- Resolve numeric references to the storage UUID used by the E8 map.
SELECT CASE WHEN max(version) BETWEEN 403 AND 407 THEN 'forge_projects' ELSE 'projects' END AS native_projects,
       CASE WHEN max(version) BETWEEN 405 AND 407 THEN 'api_id' ELSE 'id' END AS snippet_ref,
       CASE WHEN max(version)=407 THEN 'api_id' ELSE 'id' END AS integration_ref
FROM public._sqlx_migrations WHERE success \gset

DO $$
DECLARE
    version bigint := (SELECT max(version) FROM public._sqlx_migrations WHERE success);
BEGIN
    IF version BETWEEN 403 AND 407 AND (
        SELECT count(*)
        FROM pg_catalog.pg_constraint c
        JOIN pg_catalog.pg_class t ON t.oid=c.conrelid
        JOIN (VALUES ('badges',405,false), ('deploy_tokens',405,false),
                     ('pages_deployments',405,true), ('snippets',405,false),
                     ('project_group_links',406,true), ('integrations',407,false)) AS spec(name,numeric_since,required)
          ON t.relname=spec.name
        JOIN pg_catalog.pg_attribute a ON a.attrelid=t.oid AND c.conkey=ARRAY[a.attnum]
        JOIN pg_catalog.pg_attribute p ON p.attrelid=c.confrelid AND c.confkey=ARRAY[p.attnum]
        WHERE t.relnamespace='public'::regnamespace
          AND c.conname=t.relname||'_project_id_fkey'
          AND c.contype='f' AND c.convalidated AND c.confdeltype='c'
          AND c.confupdtype='a' AND NOT c.condeferrable AND c.confmatchtype='s'
          AND a.attname='project_id' AND a.attnotnull=spec.required
          AND c.confrelid='public.projects'::regclass
          AND p.attname=CASE WHEN version>=spec.numeric_since THEN 'id' ELSE 'storage_id' END
          AND a.atttypid=CASE WHEN version>=spec.numeric_since THEN 'bigint'::regtype ELSE 'uuid'::regtype END
          AND p.atttypid=a.atttypid
    ) <> 6 THEN
        RAISE EXCEPTION 'Invalid SQLx % project references', version;
    END IF;
END $$;
