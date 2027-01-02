-- Preserve the storage UUID used by the E8 map when a snippet stores the project number.
SELECT CASE WHEN max(version) BETWEEN 403 AND 405 THEN 'forge_projects' ELSE 'projects' END AS native_projects,
       CASE WHEN max(version)=405 THEN 'api_id' ELSE 'id' END AS snippet_ref
FROM public._sqlx_migrations WHERE success \gset

DO $$
DECLARE
    version bigint := (SELECT max(version) FROM public._sqlx_migrations WHERE success);
BEGIN
    IF version BETWEEN 403 AND 405 AND (
        SELECT count(*)
        FROM pg_catalog.pg_constraint c
        JOIN pg_catalog.pg_class t ON t.oid=c.conrelid
        JOIN pg_catalog.pg_attribute a ON a.attrelid=t.oid AND c.conkey=ARRAY[a.attnum]
        JOIN pg_catalog.pg_attribute p ON p.attrelid=c.confrelid AND c.confkey=ARRAY[p.attnum]
        WHERE t.relnamespace='public'::regnamespace
          AND t.relname IN ('badges','deploy_tokens','pages_deployments','snippets')
          AND c.conname=t.relname||'_project_id_fkey'
          AND c.contype='f' AND c.convalidated AND c.confdeltype='c'
          AND a.attname='project_id' AND a.attnotnull=(t.relname='pages_deployments')
          AND c.confrelid='public.projects'::regclass
          AND p.attname=CASE WHEN version=405 THEN 'id' ELSE 'storage_id' END
          AND a.atttypid=CASE WHEN version=405 THEN 'bigint'::regtype ELSE 'uuid'::regtype END
    ) <> 4 THEN
        RAISE EXCEPTION 'Invalid SQLx % project references', version;
    END IF;
END $$;
