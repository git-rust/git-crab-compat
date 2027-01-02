-- Only the GitCrab side of the synthetic exchange has an empty CE settings table.
BEGIN READ ONLY;
SET LOCAL search_path = pg_catalog, public;
DO $$
DECLARE
    settings regclass := to_regclass('public.application_settings');
    gates regclass := to_regclass('public.feature_gates');
    columns_sha256 text;
BEGIN
    IF NOT EXISTS (SELECT FROM public._sqlx_migrations WHERE success HAVING max(version) BETWEEN 404 AND 409) THEN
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
    IF EXISTS (SELECT FROM public._sqlx_migrations WHERE success HAVING max(version)=409) THEN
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
END $$;
ROLLBACK;
