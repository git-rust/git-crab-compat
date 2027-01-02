-- Only the GitCrab side of the synthetic exchange has an empty CE settings table.
BEGIN READ ONLY;
SET LOCAL search_path = pg_catalog, public;
DO $$
DECLARE
    settings regclass := to_regclass('public.application_settings');
    gates regclass := to_regclass('public.feature_gates');
    ns regclass := to_regclass('public.namespace_settings');
    frameworks regclass := to_regclass('public.compliance_management_frameworks');
    details regclass := to_regclass('public.namespace_details');
    columns_sha256 text;
BEGIN
    IF NOT EXISTS (SELECT FROM public._sqlx_migrations WHERE success HAVING max(version) BETWEEN 404 AND 412) THEN
        IF settings IS NOT NULL THEN
            RAISE EXCEPTION 'Unexpected application_settings before SQLx 404';
        END IF;
        RETURN;
    END IF;
    IF settings IS NULL OR NOT EXISTS (SELECT FROM pg_class WHERE oid=settings
                                        AND relkind='r' AND NOT relrowsecurity) THEN
        RAISE EXCEPTION 'Invalid SQLx 404 application_settings shape';
    END IF;
    IF EXISTS (SELECT FROM public.application_settings) THEN
        RAISE EXCEPTION 'Cannot replay SQLx 404 populated application_settings';
    END IF;
    -- The ordered 607 columns of 0404, including typmods, nullability and default presence.
    SELECT encode(sha256(convert_to(string_agg(concat_ws(':',attname,format_type(atttypid,atttypmod),
                  attnotnull,atthasdef),',' ORDER BY attnum),'UTF8')),'hex')
    INTO columns_sha256 FROM pg_attribute WHERE attrelid=settings AND attnum>0 AND NOT attisdropped;
    IF columns_sha256 IS DISTINCT FROM '5e0953849780ff216c3bf0716279cffd63373e9573b1c4a282a16cd409f8c80d'
       OR pg_get_serial_sequence('public.application_settings','id') IS DISTINCT FROM 'public.application_settings_id_seq'
       OR (SELECT count(*) FROM pg_index WHERE indrelid=settings AND indisvalid)<>9
       OR (SELECT count(*) FROM pg_constraint WHERE conrelid=settings AND contype='c' AND convalidated)<>103
       OR NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid=settings AND NOT convalidated
                      AND conname='default_branch_protection_defaults_size_constraint')
       OR NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid=settings AND contype='p' AND conkey=ARRAY[1]::smallint[])
       OR (SELECT count(*) FROM pg_constraint c JOIN pg_attribute a ON a.attrelid=settings AND c.conkey=ARRAY[a.attnum]
           WHERE c.conrelid=settings AND c.contype='f' AND c.convalidated AND c.confdeltype='n'
             AND ((a.attname='duo_template_project_id' AND c.confrelid='public.projects'::regclass)
               OR (a.attname IN ('o11y_oauth_application_id','workspaces_oauth_application_id','web_ide_oauth_application_id')
                   AND c.confrelid='public.oauth_applications'::regclass)))<>4 THEN
        RAISE EXCEPTION 'Invalid SQLx 404 application_settings shape';
    END IF;
    IF EXISTS (SELECT FROM public._sqlx_migrations WHERE success HAVING max(version) BETWEEN 409 AND 412) THEN
        IF NOT EXISTS (SELECT FROM pg_class WHERE oid=gates AND relkind='r' AND NOT relrowsecurity)
           OR (SELECT array_agg(concat_ws(':',attname,format_type(atttypid,atttypmod),attnotnull,atthasdef)
                               ORDER BY attnum)
               FROM pg_attribute WHERE attrelid=gates AND attnum>0 AND NOT attisdropped)
               IS DISTINCT FROM ARRAY['id:bigint:t:t','feature_key:character varying:t:f','key:character varying:t:f',
                   'value:character varying:f:f','created_at:timestamp without time zone:t:f',
                   'updated_at:timestamp without time zone:t:f']
           OR pg_get_serial_sequence('public.feature_gates','id') IS DISTINCT FROM 'public.feature_gates_id_seq'
           OR (SELECT pg_get_expr(adbin,adrelid) FROM pg_attrdef WHERE adrelid=gates AND adnum=1)
               IS DISTINCT FROM 'nextval(''feature_gates_id_seq''::regclass)'
           OR NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid=gates AND contype='p' AND conkey=ARRAY[1]::smallint[])
           OR NOT EXISTS (SELECT FROM pg_index WHERE indrelid=gates AND indisvalid AND indisunique
                          AND indexrelid=to_regclass('public.index_feature_gates_on_feature_key_and_key_and_value')
                          AND indkey='2 3 4'::int2vector AND indnkeyatts=3 AND indpred IS NULL) THEN
            RAISE EXCEPTION 'Invalid SQLx 409 feature_gates shape';
        END IF;
        IF EXISTS (SELECT FROM public.feature_gates) THEN
            RAISE EXCEPTION 'Cannot replay SQLx 409 populated feature_gates';
        END IF;
    END IF;
    IF EXISTS (SELECT FROM public._sqlx_migrations WHERE success HAVING max(version) BETWEEN 410 AND 412) THEN
        IF (SELECT count(*) FROM pg_class WHERE oid IN (ns,frameworks) AND relkind='r' AND NOT relrowsecurity)<>2
           OR NOT EXISTS (SELECT FROM pg_trigger WHERE tgrelid='public.namespaces'::regclass
                          AND tgname='sync_namespace_settings' AND tgenabled IN ('O','A')
                          AND tgfoid=to_regprocedure('public.forge_sync_namespace_settings()'))
           OR NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid=ns AND contype='p' AND conkey=ARRAY[3]::smallint[])
           OR NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid=ns AND contype='f' AND convalidated
                          AND confrelid='public.namespaces'::regclass AND confdeltype='c'
                          AND conkey=ARRAY[3]::smallint[] AND confkey=ARRAY[1]::smallint[])
           OR NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid=ns AND contype='f' AND convalidated
                          AND confrelid=frameworks AND confdeltype='n'
                          AND conkey=ARRAY[25]::smallint[] AND confkey=ARRAY[1]::smallint[])
           OR (SELECT count(*) FROM pg_index WHERE indrelid=ns AND indisvalid)<>7 THEN
            RAISE EXCEPTION 'Invalid SQLx 410 namespace settings';
        END IF;
        IF EXISTS (
            SELECT FROM pg_attribute WHERE attrelid IN (ns,frameworks) AND attnum>0 AND NOT attisdropped
            GROUP BY attrelid
            HAVING encode(sha256(convert_to(string_agg(concat_ws(':',attname,format_type(atttypid,atttypmod),
                   attnotnull,atthasdef),',' ORDER BY attnum),'UTF8')),'hex') IS DISTINCT FROM
                   CASE attrelid WHEN ns THEN 'b570d2dc678a9aa14cc13444a8f0a80230c297af6d89a6385682b2eec4cfb070'
                   ELSE '75b36b46e6cf913eb6399d2e56a48b5f691357a924a8bfd08165afb909af9d25' END
        ) THEN
            RAISE EXCEPTION 'Invalid SQLx 410 namespace settings';
        END IF;
        IF EXISTS (SELECT FROM public.namespaces n LEFT JOIN public.namespace_settings s ON s.namespace_id=n.id
                   WHERE s.namespace_id IS NULL) THEN
            RAISE EXCEPTION 'Missing SQLx 410 namespace settings';
        END IF;
        IF EXISTS (SELECT FROM public.compliance_management_frameworks) THEN
            RAISE EXCEPTION 'Cannot replay SQLx 410 compliance frameworks';
        END IF;
    END IF;
    IF EXISTS (SELECT FROM public._sqlx_migrations WHERE success HAVING max(version) BETWEEN 411 AND 412)
       AND NOT EXISTS (
           SELECT FROM pg_proc p JOIN pg_language l ON l.oid=p.prolang
           WHERE p.oid=to_regprocedure('public.forge_group_archived(bigint)')
             AND p.prokind='f' AND l.lanname='sql' AND p.provolatile='s' AND p.prorettype='boolean'::regtype
             AND NOT p.proretset AND NOT p.prosecdef AND NOT p.proisstrict AND p.proconfig IS NULL
             AND p.proargnames=ARRAY['group_id']
             AND encode(sha256(convert_to(btrim(regexp_replace(p.prosrc,'[[:space:]]+',' ','g')),'UTF8')),'hex')
                 = '93a5f56c77e476860f88c959953c4d389850e7fb7b90d4cca6dac69851087f07'
       ) THEN
        RAISE EXCEPTION 'Invalid SQLx 411 group archive function';
    END IF;
    IF EXISTS (SELECT FROM public._sqlx_migrations WHERE success HAVING max(version)=412) THEN
        SELECT encode(sha256(convert_to(string_agg(concat_ws(':',attname,format_type(atttypid,atttypmod),
                      attnotnull,atthasdef),',' ORDER BY attnum),'UTF8')),'hex')
        INTO columns_sha256 FROM pg_attribute WHERE attrelid=details AND attnum>0 AND NOT attisdropped;
        IF columns_sha256 IS DISTINCT FROM '430ba123ba703c0faffba8eac80742f0563f62ebdc8b5c325d2d3c9058810b95'
           OR NOT EXISTS (SELECT FROM pg_class WHERE oid=details AND relkind='r' AND NOT relrowsecurity)
           OR (SELECT count(*) FROM pg_index WHERE indrelid=details AND indisvalid)<>4
           OR NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid=details AND contype='p' AND conkey=ARRAY[1]::smallint[])
           OR NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid=details AND contype='f' AND convalidated
                          AND confrelid='public.namespaces'::regclass AND confdeltype='c'
                          AND conkey=ARRAY[1]::smallint[] AND confkey=ARRAY[1]::smallint[])
           OR NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid=details AND contype='c' AND convalidated
                          AND pg_get_constraintdef(oid)='CHECK ((jsonb_typeof(state_metadata) = ''object''::text))')
           OR NOT EXISTS (SELECT FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid
                          WHERE t.tgrelid='public.namespaces'::regclass AND t.tgname='sync_namespace_details'
                          AND t.tgenabled IN ('O','A') AND t.tgtype=21 AND t.tgattr='20 21'::int2vector
                          AND p.oid=to_regprocedure('public.forge_sync_namespace_details()')
                          AND encode(sha256(convert_to(btrim(regexp_replace(p.prosrc,'[[:space:]]+',' ','g')),'UTF8')),'hex')
                              = '61e5f03a3c9142abea434a61e204f2168122561d36fba66b2994a4b49337fe04') THEN
            RAISE EXCEPTION 'Invalid SQLx 412 namespace details';
        END IF;
        IF EXISTS (SELECT FROM public.namespaces n LEFT JOIN public.namespace_details d ON d.namespace_id=n.id
                   WHERE d.namespace_id IS NULL) THEN
            RAISE EXCEPTION 'Missing SQLx 412 namespace details';
        END IF;
    END IF;
END $$;
ROLLBACK;
