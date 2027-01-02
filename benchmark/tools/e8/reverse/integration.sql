SELECT json_build_object('uuid',p.id,'id',i.id,'encrypted',encode(i.properties,'hex'),
                         'fingerprint',encode(k.fingerprint,'hex'))
FROM integrations i JOIN :"native_projects" p ON p.:"integration_ref"=i.project_id
CROSS JOIN ci_variable_key_state k
WHERE p.id=:'project'::uuid AND i.slug='external-wiki' AND i.group_id IS NULL AND i.active AND NOT i.inherited;
