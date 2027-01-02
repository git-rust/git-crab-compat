-- Resolve numeric references to the storage UUID used by the E8 map.
SELECT max(version) BETWEEN 413 AND 415 AS project_namespaces,
       CASE WHEN max(version) BETWEEN 403 AND 415 THEN 'forge_projects' ELSE 'projects' END AS native_projects,
       CASE WHEN max(version) BETWEEN 405 AND 415 THEN 'api_id' ELSE 'id' END AS snippet_ref,
       CASE WHEN max(version) BETWEEN 407 AND 415 THEN 'api_id' ELSE 'id' END AS integration_ref,
       CASE WHEN max(version) BETWEEN 408 AND 415 THEN 'api_id' ELSE 'id' END AS issue_ref,
       CASE WHEN max(version) BETWEEN 408 AND 415 THEN 'forge_issues' ELSE 'issues' END AS native_issues
FROM public._sqlx_migrations WHERE success \gset

DO $$
DECLARE
    version bigint := (SELECT max(version) FROM public._sqlx_migrations WHERE success);
BEGIN
    IF version BETWEEN 403 AND 415 AND (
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
    IF version BETWEEN 408 AND 415 AND (
        NOT EXISTS (SELECT FROM pg_catalog.pg_class v JOIN pg_catalog.pg_attribute a ON a.attrelid=v.oid
                    WHERE v.oid=to_regclass('public.forge_issues') AND v.relkind='v'
                      AND v.reloptions @> ARRAY['security_invoker=true']
                      AND a.attname='project_id' AND a.atttypid='uuid'::regtype)
        OR (SELECT count(*) FROM pg_catalog.pg_constraint c
            JOIN pg_catalog.pg_attribute i ON i.attrelid=c.conrelid AND i.attname='project_id'
            JOIN pg_catalog.pg_attribute s ON s.attrelid=c.conrelid AND s.attname='project_storage_id'
            JOIN pg_catalog.pg_attribute p ON p.attrelid=c.confrelid AND p.attname='id'
            JOIN pg_catalog.pg_attribute u ON u.attrelid=c.confrelid AND u.attname='storage_id'
            WHERE c.conrelid=to_regclass('public.issues') AND c.confrelid=to_regclass('public.projects')
              AND i.attnotnull AND s.attnotnull AND i.atttypid='bigint'::regtype AND s.atttypid='uuid'::regtype
              AND p.atttypid=i.atttypid AND u.atttypid=s.atttypid
              AND c.contype='f' AND c.convalidated AND c.confdeltype='c'
              AND c.confupdtype='a' AND NOT c.condeferrable AND c.confmatchtype='s'
              AND (c.conname,c.conkey,c.confkey) IN (
                ('issues_project_id_fkey',ARRAY[i.attnum],ARRAY[p.attnum]),
                ('issues_project_storage_id_fkey',ARRAY[s.attnum],ARRAY[u.attnum]),
                ('issues_project_pair_fkey',ARRAY[i.attnum,s.attnum],ARRAY[p.attnum,u.attnum])))
           <> 3
    ) THEN
        RAISE EXCEPTION 'Invalid SQLx % project references', version;
    END IF;
END $$;
