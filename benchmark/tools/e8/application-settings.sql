-- Only the GitCrab side of the synthetic exchange has an empty CE settings table.
BEGIN READ ONLY;
SET LOCAL search_path = pg_catalog, public;
DO $$
DECLARE
    settings regclass := to_regclass('public.application_settings');
    gates regclass := to_regclass('public.feature_gates');
    features regclass := to_regclass('public.features');
    ns regclass := to_regclass('public.namespace_settings');
    frameworks regclass := to_regclass('public.compliance_management_frameworks');
    details regclass := to_regclass('public.namespace_details');
    columns_sha256 text;
    latest bigint := (SELECT max(version) FROM public._sqlx_migrations WHERE success);
    project_namespaces boolean := latest BETWEEN 413 AND 415;
BEGIN
    IF (latest IS NULL OR latest NOT IN (414,415)) AND features IS NOT NULL THEN
        RAISE EXCEPTION 'Unexpected features before SQLx 414';
    END IF;
    IF latest IS NULL OR latest NOT BETWEEN 404 AND 415 THEN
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
    IF latest BETWEEN 409 AND 415 THEN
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
    IF latest IN (414,415) THEN
        IF NOT EXISTS (SELECT FROM pg_class WHERE oid=features AND relkind='r' AND NOT relrowsecurity)
           OR (SELECT array_agg(concat_ws(':',attname,format_type(atttypid,atttypmod),attnotnull,atthasdef)
                               ORDER BY attnum)
               FROM pg_attribute WHERE attrelid=features AND attnum>0 AND NOT attisdropped)
               IS DISTINCT FROM ARRAY['id:bigint:t:t','key:character varying:t:f',
                   'created_at:timestamp without time zone:t:f','updated_at:timestamp without time zone:t:f']
           OR pg_get_serial_sequence('public.features','id') IS DISTINCT FROM 'public.features_id_seq'
           OR (SELECT pg_get_expr(adbin,adrelid) FROM pg_attrdef WHERE adrelid=features AND adnum=1)
               IS DISTINCT FROM 'nextval(''features_id_seq''::regclass)'
           OR NOT EXISTS (SELECT FROM pg_sequence WHERE seqrelid=to_regclass('public.features_id_seq')
                          AND seqtypid='bigint'::regtype AND seqstart=1 AND seqincrement=1 AND seqmin=1
                          AND seqmax=9223372036854775807 AND seqcache=1 AND NOT seqcycle)
           OR NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid=features AND contype='p' AND conkey=ARRAY[1]::smallint[])
           OR NOT EXISTS (SELECT FROM pg_index WHERE indrelid=features AND indisvalid AND indisunique
                          AND indexrelid=to_regclass('public.index_features_on_key')
                          AND indkey='2'::int2vector AND indnkeyatts=1 AND indpred IS NULL) THEN
            RAISE EXCEPTION 'Invalid SQLx 414 features shape';
        END IF;
        IF EXISTS (SELECT FROM public.features) THEN
            RAISE EXCEPTION 'Cannot replay SQLx 414 populated features';
        END IF;
    END IF;
    IF latest BETWEEN 410 AND 415 THEN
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
                   WHERE s.namespace_id IS NULL AND (NOT project_namespaces OR n.kind<>'project')) THEN
            RAISE EXCEPTION 'Missing SQLx 410 namespace settings';
        END IF;
        IF EXISTS (SELECT FROM public.compliance_management_frameworks) THEN
            RAISE EXCEPTION 'Cannot replay SQLx 410 compliance frameworks';
        END IF;
    END IF;
    IF latest BETWEEN 411 AND 415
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
    IF latest BETWEEN 412 AND 415 THEN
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
    IF project_namespaces THEN
        IF NOT EXISTS (
            SELECT FROM pg_attribute a
            JOIN pg_constraint c ON c.conrelid=a.attrelid AND c.conkey=ARRAY[a.attnum]
            JOIN pg_index i ON i.indrelid=a.attrelid AND i.indkey[0]=a.attnum
            WHERE a.attrelid='public.projects'::regclass AND a.attname='project_namespace_id'
                AND a.atttypid='bigint'::regtype AND NOT a.attisdropped
                AND c.conname='fk_6ca23af0a3' AND c.contype='f' AND c.convalidated
                AND c.confrelid='public.namespaces'::regclass AND c.confdeltype='c'
                AND c.confkey=ARRAY[1]::smallint[] AND NOT c.condeferrable
                AND i.indisvalid AND i.indisunique AND i.indnkeyatts=1 AND i.indpred IS NULL
                AND i.indexrelid=to_regclass('public.index_projects_on_project_namespace_id')
        ) OR NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid='public.projects'::regclass
            AND conname='check_fa75869cb1' AND contype='c' AND convalidated
            AND pg_get_constraintdef(oid)='CHECK ((project_namespace_id IS NOT NULL))')
        OR (SELECT count(*) FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid
            WHERE t.tgrelid='public.projects'::regclass AND t.tgenabled IN ('O','A')
              AND (t.tgname,t.tgtype,encode(sha256(convert_to(btrim(regexp_replace(p.prosrc,'[[:space:]]+',' ','g')),'UTF8')),'hex')) IN (
                ('reserve_project_namespace',7,'9127621653a1a4efc970cf1a3f42c342e33335952c971ec6c52dbfffd6e6c0b6'),
                ('Maintain_project_namespace',21,'f4e6f5864c901b427a9129d8d6e1803939d4d88741103e6db5fb70cec5052b7f'),
                ('trigger_delete_project_namespace_on_project_delete',9,'84316e3fdc5816430e52b9e3a1290d9dfe339d40615bceadf01a700b17b7fc83')
              ))<>3 THEN
            RAISE EXCEPTION 'Invalid SQLx 413 project namespaces';
        END IF;
        IF EXISTS (
            SELECT FROM public.projects p
            FULL JOIN (SELECT * FROM public.namespaces WHERE kind='project') n ON n.id=p.project_namespace_id
            LEFT JOIN public.namespaces parent ON parent.id=p.namespace_id AND parent.kind IN ('user','group')
            LEFT JOIN public.namespace_details d ON d.namespace_id=n.id
            LEFT JOIN public.namespace_routes r ON r.project_id=p.storage_id
            WHERE (p.id IS NOT NULL AND parent.full_path=p.owner AND n.parent_id=parent.id
                AND n.path=p.path AND n.full_path=p.owner||'/'||p.path AND n.name=coalesce(p.name,p.path)
                AND n.traversal_ids=parent.traversal_ids||n.id AND n.visibility=p.visibility
                AND n.description IS NOT DISTINCT FROM CASE WHEN NOT p.description_is_null THEN p.description END
                AND d.description IS NOT DISTINCT FROM n.description AND r.full_path=n.full_path
                AND NOT EXISTS (SELECT FROM public.namespace_routes WHERE namespace_id=n.id)
                AND NOT EXISTS (SELECT FROM public.namespace_settings WHERE namespace_id=n.id)) IS NOT TRUE
        ) THEN
            RAISE EXCEPTION 'Inconsistent SQLx 413 project namespace';
        END IF;
    ELSIF EXISTS (SELECT FROM pg_attribute WHERE attrelid='public.projects'::regclass
                    AND attname='project_namespace_id' AND NOT attisdropped) THEN
        RAISE EXCEPTION 'Unexpected project namespaces before SQLx 413';
    END IF;
    IF latest=415 THEN
        IF NOT EXISTS (
            SELECT FROM pg_attribute a
            JOIN pg_constraint c ON c.conrelid=a.attrelid AND c.conkey=ARRAY[a.attnum]
            JOIN pg_index i ON i.indrelid=a.attrelid
            JOIN pg_attribute iid ON iid.attrelid=a.attrelid AND iid.attname='iid'
            WHERE a.attrelid='public.issues'::regclass AND a.attname='namespace_id'
              AND a.atttypid='bigint'::regtype AND NOT a.attnotnull AND NOT a.atthasdef
              AND c.conname='fk_c78fbacd64' AND c.contype='f' AND c.convalidated
              AND c.confrelid='public.namespaces'::regclass AND c.confdeltype='c'
              AND c.confkey=ARRAY[1]::smallint[] AND NOT c.condeferrable
              AND i.indexrelid=to_regclass('public.index_issues_on_namespace_id_iid_unique')
              AND i.indisvalid AND i.indisunique AND i.indnkeyatts=2 AND i.indpred IS NULL
              AND i.indkey[0]=a.attnum AND i.indkey[1]=iid.attnum
        ) OR NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid='public.issues'::regclass
            AND conname='check_c33362cd43' AND contype='c' AND convalidated
            AND pg_get_constraintdef(oid)='CHECK ((namespace_id IS NOT NULL))')
        OR (SELECT count(*) FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid
            WHERE t.tgrelid='public.issues'::regclass AND t.tgenabled IN ('O','A')
              AND p.oid=to_regprocedure('public.issue_project_pair()')
              AND encode(sha256(convert_to(btrim(regexp_replace(p.prosrc,'[[:space:]]+',' ','g')),'UTF8')),'hex')
                  ='87be74f8b279abe829cb8c9b6264767cb068f189dc0869d2bd4efd33504bfd3d'
              AND pg_get_triggerdef(t.oid) IN (
                  'CREATE TRIGGER assign_issue_namespace_guard BEFORE UPDATE OF namespace_id ON public.issues '
                  'FOR EACH ROW WHEN (((new.namespace_id = old.namespace_id) AND (new.project_id <> old.project_id))) '
                  'EXECUTE FUNCTION issue_project_pair(''mismatch'')',
                  'CREATE TRIGGER assign_issue_project BEFORE INSERT OR UPDATE OF project_id, project_storage_id, '
                  'namespace_id ON public.issues FOR EACH ROW EXECUTE FUNCTION issue_project_pair()'
              ))<>2 THEN
            RAISE EXCEPTION 'Invalid SQLx 415 issue namespaces';
        END IF;
        IF EXISTS (SELECT FROM public.issues i LEFT JOIN public.projects p
                   ON p.id=i.project_id AND p.storage_id=i.project_storage_id
                   WHERE p.project_namespace_id IS NULL OR i.namespace_id IS DISTINCT FROM p.project_namespace_id) THEN
            RAISE EXCEPTION 'Inconsistent SQLx 415 issue namespace';
        END IF;
    ELSIF EXISTS (SELECT FROM pg_attribute WHERE attrelid='public.issues'::regclass
                    AND attname='namespace_id' AND NOT attisdropped) THEN
        RAISE EXCEPTION 'Unexpected issue namespaces before SQLx 415';
    END IF;
END $$;
ROLLBACK;
