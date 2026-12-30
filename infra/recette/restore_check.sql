-- Contrôle d'une base entière : une ligne JSON [type, objet, valeur] par objet, sans aucune donnée client.
-- Le script de recette compare ces lignes et ne publie que leur empreinte ou le nom des objets différents.
-- Tous les schémas non système sont couverts ; aucune table métier n'est supposée exister.
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL row_security = off;
SET LOCAL search_path = pg_catalog;
-- Représentation des valeurs indépendante des réglages de la base.
SET LOCAL timezone = 'UTC';
SET LOCAL datestyle = 'ISO, YMD';
SET LOCAL intervalstyle = 'postgres';
SET LOCAL bytea_output = 'hex';
SET LOCAL extra_float_digits = 1;

-- Base : propriétaire, encodage, droits et réglages. Son nom n'apparaît pas, il change à la restauration.
SELECT jsonb_build_array('base', 'propriétaire et encodage', jsonb_build_array(
    datdba::regrole, pg_encoding_to_char(encoding), datcollate, datctype, datlocprovider, datconnlimit))
FROM pg_database WHERE datname = current_database();

SELECT jsonb_build_array('droit de la base',
    CASE a.grantee WHEN 0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END || ' ' || a.privilege_type,
    jsonb_agg(jsonb_build_array(pg_get_userbyid(a.grantor), a.is_grantable) ORDER BY pg_get_userbyid(a.grantor)))
FROM pg_database d, aclexplode(coalesce(d.datacl, acldefault('d', d.datdba))) a
WHERE d.datname = current_database()
GROUP BY a.grantee, a.privilege_type ORDER BY 1;

SELECT jsonb_build_array('réglage de la base',
    CASE s.setrole WHEN 0 THEN 'tous' ELSE pg_get_userbyid(s.setrole) END || ' ' || split_part(c, '=', 1), c)
FROM pg_db_role_setting s JOIN pg_database d ON d.oid = s.setdatabase, unnest(s.setconfig) c
WHERE d.datname = current_database() ORDER BY 1;

-- Schémas, tables, vues et séquences : propriétaire et droits (colonnes comprises).
SELECT jsonb_build_array('schéma', nspname, jsonb_build_array(pg_get_userbyid(nspowner), (
    SELECT jsonb_agg(jsonb_build_array(pg_get_userbyid(a.grantor), a.grantee::regrole, a.privilege_type, a.is_grantable)
                     ORDER BY a.grantee::regrole::text, a.privilege_type, pg_get_userbyid(a.grantor))
    FROM aclexplode(coalesce(nspacl, acldefault('n', nspowner))) a)))
FROM pg_namespace WHERE nspname !~ '^pg_' AND nspname <> 'information_schema' ORDER BY nspname;

SELECT jsonb_build_array('propriétaire et droits', format('%I.%I', n.nspname, c.relname),
    jsonb_build_array(c.relkind, pg_get_userbyid(c.relowner), (
        SELECT jsonb_agg(jsonb_build_array(pg_get_userbyid(a.grantor), a.grantee::regrole, a.privilege_type, a.is_grantable)
                         ORDER BY a.grantee::regrole::text, a.privilege_type, pg_get_userbyid(a.grantor))
        FROM aclexplode(coalesce(c.relacl,
            acldefault(CASE c.relkind WHEN 'S' THEN 's' ELSE 'r' END::"char", c.relowner))) a), (
        SELECT jsonb_agg(jsonb_build_array(t.attname, a.grantee::regrole, a.privilege_type, a.is_grantable)
                         ORDER BY t.attname, a.grantee::regrole::text, a.privilege_type)
        FROM pg_attribute t, aclexplode(t.attacl) a WHERE t.attrelid = c.oid AND NOT t.attisdropped)))
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f', 'S') AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
ORDER BY n.nspname, c.relname;

SELECT jsonb_build_array('droits par défaut',
    format('%I %s %s', pg_get_userbyid(p.defaclrole), coalesce(n.nspname, 'tous schémas'), p.defaclobjtype), (
        SELECT jsonb_agg(jsonb_build_array(pg_get_userbyid(a.grantor), a.grantee::regrole, a.privilege_type, a.is_grantable)
                         ORDER BY a.grantee::regrole::text, a.privilege_type, pg_get_userbyid(a.grantor))
        FROM aclexplode(p.defaclacl) a))
FROM pg_default_acl p LEFT JOIN pg_namespace n ON n.oid = p.defaclnamespace ORDER BY 1;

SELECT jsonb_build_array('définition de vue', format('%I.%I', n.nspname, c.relname), md5(pg_get_viewdef(c.oid)))
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('v', 'm') AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
ORDER BY n.nspname, c.relname;

-- Séquences : paramètres et position courante.
SELECT format($q$SELECT jsonb_build_array('séquence', %L, jsonb_build_array(%L, last_value, is_called)) FROM %I.%I$q$,
    format('%I.%I', n.nspname, c.relname),
    concat_ws(' ', s.seqtypid::regtype, s.seqstart, s.seqincrement, s.seqmin, s.seqmax, s.seqcache, s.seqcycle),
    n.nspname, c.relname)
FROM pg_sequence s JOIN pg_class c ON c.oid = s.seqrelid JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
ORDER BY n.nspname, c.relname
\gexec

-- Contenu : nombre de lignes et somme des empreintes de lignes, donc sans dépendre de l'ordre physique.
SELECT format($q$SELECT jsonb_build_array('contenu', %L, jsonb_build_array(count(*),
        coalesce(sum(('x' || left(h, 16))::bit(64)::bigint::numeric), 0),
        coalesce(sum(('x' || right(h, 16))::bit(64)::bigint::numeric), 0)))
    FROM (SELECT md5(ROW(ligne.*)::text) AS h FROM ONLY %I.%I AS ligne) AS lignes$q$,
    format('%I.%I', n.nspname, c.relname), n.nspname, c.relname)
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r', 'm') AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
ORDER BY n.nspname, c.relname
\gexec

-- Budgets engagés par source.
SELECT $q$SELECT jsonb_build_array('budget engagé', source, sum(cost::numeric))
    FROM retention.proposals WHERE budget_engaged GROUP BY source ORDER BY source$q$
WHERE to_regclass('retention.proposals') IS NOT NULL
\gexec
COMMIT;
