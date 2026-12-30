-- Agrégats triés. Le script de recette ne publie que l'empreinte du résultat.
BEGIN READ ONLY;
SELECT jsonb_build_object(
    'batches', (SELECT count(*) FROM ingestion.batches),
    'published', (SELECT count(*) FROM publish.published_batch),
    'runs', (SELECT count(*) FROM agents.runs),
    'proposals', (SELECT count(*) FROM retention.proposals),
    'decisions', (SELECT count(*) FROM retention.proposal_decisions),
    'tickets', (SELECT count(*) FROM retention.tickets),
    'campaigns', (SELECT count(*) FROM retention.campaigns),
    'exports', (SELECT count(*) FROM ops.exports),
    'audit', (SELECT count(*) FROM ops.audit_events),
    'budget', (
        SELECT jsonb_object_agg(source, engaged)
        FROM (
            SELECT source, sum(cost::numeric) AS engaged
            FROM retention.proposals WHERE budget_engaged GROUP BY source
        ) AS totals
    ),
    'grants', (
        SELECT jsonb_agg(jsonb_build_array(table_schema, table_name, grantee, privilege_type)
                         ORDER BY table_schema, table_name, grantee, privilege_type)
        FROM information_schema.table_privileges
        WHERE table_schema IN ('ingestion', 'publish', 'agents', 'retention', 'ops')
    )
);
COMMIT;
