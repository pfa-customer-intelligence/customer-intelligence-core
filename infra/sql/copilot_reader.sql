-- T20 : vues du Copilot et rôle de lecture à privilèges minimaux (PostgreSQL).
-- Fichier généré par app.agents.copilot.exposure.reader_script() ; un test vérifie qu'il est à jour.
-- Idempotent : à rejouer après chaque modification des colonnes exposées et après la première
-- publication d'une source, dont les vues sont ignorées tant que son Gold n'existe pas.
-- Chaque vue ne montre que le lot publié de sa source, les clients du registre de la source et les
-- colonnes autorisées ; la colonne _source ne sert qu'au filtrage interne.

BEGIN;

CREATE SCHEMA IF NOT EXISTS copilot;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'copilot_reader') THEN
        -- Rôle sans connexion : le compte de COPILOT_DATABASE_URL est créé hors dépôt, par exemple
        -- CREATE ROLE copilot_app LOGIN PASSWORD '<secret>' IN ROLE copilot_reader;
        -- ALTER ROLE copilot_app SET default_transaction_read_only = on;  (réglage non hérité du rôle)
        CREATE ROLE copilot_reader NOLOGIN;
    END IF;
END
$$;

ALTER ROLE copilot_reader SET default_transaction_read_only = on;
REVOKE ALL ON SCHEMA public FROM copilot_reader;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM copilot_reader;
REVOKE ALL ON ALL TABLES IN SCHEMA copilot FROM copilot_reader;
GRANT USAGE ON SCHEMA copilot TO copilot_reader;

-- Publication en cours par source (lue par le backend pour le bloc de contexte, jamais par le SQL du LLM).
CREATE OR REPLACE VIEW copilot.published_batches WITH (security_barrier) AS
    SELECT p.source, p.batch_id, p.published_at, b.origin AS data_origin
        FROM publish.v_published_batches v
        JOIN publish.published_batch p ON p.source=v.source AND p.batch_id=v.batch_id AND p.batch_pk=v.batch_pk
        JOIN ingestion.batches b ON b.batch_pk=v.batch_pk AND b.source=v.source AND b.batch_id=v.batch_id
        WHERE b.status='succeeded';
GRANT SELECT ON copilot.published_batches TO copilot_reader;

DO $source$
BEGIN
IF to_regclass('gold.gold_telco_customers') IS NOT NULL THEN
CREATE OR REPLACE VIEW copilot.gold_telco_customers WITH (security_barrier) AS
    SELECT t."customer_key", t."batch_id", t."contract", t."tenure_in_months", t."monthly_charge", t."total_charges", t."total_revenue", t."total_refunds", t."total_extra_data_charges", t."total_long_distance_charges", t."avg_monthly_gb_download", t."avg_monthly_long_distance_charges", t."internet_type", t."offer", t."payment_method", t."paperless_billing", t."number_of_referrals", t."referred_a_friend", t."satisfaction_score", t."senior_citizen", t."phone_service", t."multiple_lines", t."internet_service", t."online_security", t."online_backup", t."device_protection_plan", t."premium_tech_support", t."streaming_tv", t."streaming_movies", t."streaming_music", t."unlimited_data", t."churn"
    FROM gold.gold_telco_customers t
    JOIN (SELECT p.source, p.batch_id, p.published_at, b.origin AS data_origin
        FROM publish.v_published_batches v
        JOIN publish.published_batch p ON p.source=v.source AND p.batch_id=v.batch_id AND p.batch_pk=v.batch_pk
        JOIN ingestion.batches b ON b.batch_pk=v.batch_pk AND b.source=v.source AND b.batch_id=v.batch_id
        WHERE b.status='succeeded') p ON p.source=t._source AND p.batch_id=t.batch_id
    WHERE t._source='telco';
GRANT SELECT ON copilot.gold_telco_customers TO copilot_reader;
END IF;
END
$source$;

DO $source$
BEGIN
IF to_regclass('gold.gold_kkbox_members') IS NOT NULL AND to_regclass('gold.gold_kkbox_train') IS NOT NULL AND to_regclass('gold.gold_kkbox_transactions') IS NOT NULL AND to_regclass('gold.gold_kkbox_user_logs') IS NOT NULL THEN
CREATE OR REPLACE VIEW copilot.gold_kkbox_members WITH (security_barrier) AS
    SELECT t."customer_key", t."batch_id", t."registered_via", t."registration_init_time"
    FROM gold.gold_kkbox_members t
    JOIN (SELECT p.source, p.batch_id, p.published_at, b.origin AS data_origin
        FROM publish.v_published_batches v
        JOIN publish.published_batch p ON p.source=v.source AND p.batch_id=v.batch_id AND p.batch_pk=v.batch_pk
        JOIN ingestion.batches b ON b.batch_pk=v.batch_pk AND b.source=v.source AND b.batch_id=v.batch_id
        WHERE b.status='succeeded') p ON p.source=t._source AND p.batch_id=t.batch_id
    WHERE t._source='kkbox';
GRANT SELECT ON copilot.gold_kkbox_members TO copilot_reader;
CREATE OR REPLACE VIEW copilot.gold_kkbox_train WITH (security_barrier) AS
    SELECT t."customer_key", t."batch_id", t."is_churn"
    FROM gold.gold_kkbox_train t
    JOIN (SELECT p.source, p.batch_id, p.published_at, b.origin AS data_origin
        FROM publish.v_published_batches v
        JOIN publish.published_batch p ON p.source=v.source AND p.batch_id=v.batch_id AND p.batch_pk=v.batch_pk
        JOIN ingestion.batches b ON b.batch_pk=v.batch_pk AND b.source=v.source AND b.batch_id=v.batch_id
        WHERE b.status='succeeded') p ON p.source=t._source AND p.batch_id=t.batch_id
    WHERE t._source='kkbox'
      AND EXISTS (SELECT 1 FROM gold.gold_kkbox_members c WHERE c.customer_key=t.customer_key AND c._source=t._source AND c.batch_id=t.batch_id);
GRANT SELECT ON copilot.gold_kkbox_train TO copilot_reader;
CREATE OR REPLACE VIEW copilot.gold_kkbox_transactions WITH (security_barrier) AS
    SELECT t."customer_key", t."batch_id", t."payment_method_id", t."payment_plan_days", t."plan_list_price", t."actual_amount_paid", t."is_auto_renew", t."transaction_date", t."membership_expire_date", t."is_cancel"
    FROM gold.gold_kkbox_transactions t
    JOIN (SELECT p.source, p.batch_id, p.published_at, b.origin AS data_origin
        FROM publish.v_published_batches v
        JOIN publish.published_batch p ON p.source=v.source AND p.batch_id=v.batch_id AND p.batch_pk=v.batch_pk
        JOIN ingestion.batches b ON b.batch_pk=v.batch_pk AND b.source=v.source AND b.batch_id=v.batch_id
        WHERE b.status='succeeded') p ON p.source=t._source AND p.batch_id=t.batch_id
    WHERE t._source='kkbox'
      AND EXISTS (SELECT 1 FROM gold.gold_kkbox_members c WHERE c.customer_key=t.customer_key AND c._source=t._source AND c.batch_id=t.batch_id);
GRANT SELECT ON copilot.gold_kkbox_transactions TO copilot_reader;
CREATE OR REPLACE VIEW copilot.gold_kkbox_user_logs WITH (security_barrier) AS
    SELECT t."customer_key", t."batch_id", t."date", t."num_25", t."num_50", t."num_75", t."num_985", t."num_100", t."num_unq", t."total_secs"
    FROM gold.gold_kkbox_user_logs t
    JOIN (SELECT p.source, p.batch_id, p.published_at, b.origin AS data_origin
        FROM publish.v_published_batches v
        JOIN publish.published_batch p ON p.source=v.source AND p.batch_id=v.batch_id AND p.batch_pk=v.batch_pk
        JOIN ingestion.batches b ON b.batch_pk=v.batch_pk AND b.source=v.source AND b.batch_id=v.batch_id
        WHERE b.status='succeeded') p ON p.source=t._source AND p.batch_id=t.batch_id
    WHERE t._source='kkbox'
      AND EXISTS (SELECT 1 FROM gold.gold_kkbox_members c WHERE c.customer_key=t.customer_key AND c._source=t._source AND c.batch_id=t.batch_id);
GRANT SELECT ON copilot.gold_kkbox_user_logs TO copilot_reader;
END IF;
END
$source$;

DO $source$
BEGIN
IF to_regclass('gold.gold_amex_labels') IS NOT NULL AND to_regclass('gold.gold_amex_statements') IS NOT NULL THEN
CREATE OR REPLACE VIEW copilot.gold_amex_labels WITH (security_barrier) AS
    SELECT t."customer_key", t."batch_id", t."target"
    FROM gold.gold_amex_labels t
    JOIN (SELECT p.source, p.batch_id, p.published_at, b.origin AS data_origin
        FROM publish.v_published_batches v
        JOIN publish.published_batch p ON p.source=v.source AND p.batch_id=v.batch_id AND p.batch_pk=v.batch_pk
        JOIN ingestion.batches b ON b.batch_pk=v.batch_pk AND b.source=v.source AND b.batch_id=v.batch_id
        WHERE b.status='succeeded') p ON p.source=t._source AND p.batch_id=t.batch_id
    WHERE t._source='amex';
GRANT SELECT ON copilot.gold_amex_labels TO copilot_reader;
CREATE OR REPLACE VIEW copilot.gold_amex_statements WITH (security_barrier) AS
    SELECT t."customer_key", t."batch_id", t."s_2"
    FROM gold.gold_amex_statements t
    JOIN (SELECT p.source, p.batch_id, p.published_at, b.origin AS data_origin
        FROM publish.v_published_batches v
        JOIN publish.published_batch p ON p.source=v.source AND p.batch_id=v.batch_id AND p.batch_pk=v.batch_pk
        JOIN ingestion.batches b ON b.batch_pk=v.batch_pk AND b.source=v.source AND b.batch_id=v.batch_id
        WHERE b.status='succeeded') p ON p.source=t._source AND p.batch_id=t.batch_id
    WHERE t._source='amex'
      AND EXISTS (SELECT 1 FROM gold.gold_amex_labels c WHERE c.customer_key=t.customer_key AND c._source=t._source AND c.batch_id=t.batch_id);
GRANT SELECT ON copilot.gold_amex_statements TO copilot_reader;
END IF;
END
$source$;

DO $source$
BEGIN
IF to_regclass('gold.gold_bank_customers') IS NOT NULL AND to_regclass('gold.gold_bank_transactions') IS NOT NULL THEN
CREATE OR REPLACE VIEW copilot.gold_bank_customers WITH (security_barrier) AS
    SELECT t."customer_key", t."batch_id"
    FROM gold.gold_bank_customers t
    JOIN (SELECT p.source, p.batch_id, p.published_at, b.origin AS data_origin
        FROM publish.v_published_batches v
        JOIN publish.published_batch p ON p.source=v.source AND p.batch_id=v.batch_id AND p.batch_pk=v.batch_pk
        JOIN ingestion.batches b ON b.batch_pk=v.batch_pk AND b.source=v.source AND b.batch_id=v.batch_id
        WHERE b.status='succeeded') p ON p.source=t._source AND p.batch_id=t.batch_id
    WHERE t._source='bank';
GRANT SELECT ON copilot.gold_bank_customers TO copilot_reader;
CREATE OR REPLACE VIEW copilot.gold_bank_transactions WITH (security_barrier) AS
    SELECT t."customer_key", t."batch_id", t."transaction_date", t."amount_raw", t."currency", t."account_type_code", t."transaction_type_code", t."merchant_type_code", t."merchant_group_code", t."merchant_category_code"
    FROM gold.gold_bank_transactions t
    JOIN (SELECT p.source, p.batch_id, p.published_at, b.origin AS data_origin
        FROM publish.v_published_batches v
        JOIN publish.published_batch p ON p.source=v.source AND p.batch_id=v.batch_id AND p.batch_pk=v.batch_pk
        JOIN ingestion.batches b ON b.batch_pk=v.batch_pk AND b.source=v.source AND b.batch_id=v.batch_id
        WHERE b.status='succeeded') p ON p.source=t._source AND p.batch_id=t.batch_id
    WHERE t._source='bank'
      AND EXISTS (SELECT 1 FROM gold.gold_bank_customers c WHERE c.customer_key=t.customer_key AND c._source=t._source AND c.batch_id=t.batch_id);
GRANT SELECT ON copilot.gold_bank_transactions TO copilot_reader;
END IF;
END
$source$;

-- Une branche par source, jointe à son registre (une ligne par client et par lot) : un OR de EXISTS relisait
-- tout le registre pour chaque score, sans fin sur KKBox.
DO $models$
DECLARE
    branches text := '';
BEGIN
    IF to_regclass('gold.gold_telco_customers') IS NOT NULL THEN
        branches := branches || CASE WHEN branches = '' THEN '' ELSE ' UNION ALL ' END || $sql$
    SELECT m."customer_key", m."source", m."batch_id", m."kind", m."as_of", m."value", m."label", m."unit", m."horizon", m."version", m."data_origin", m."reason"
    FROM app_read.model_metrics m
    JOIN (SELECT p.source, p.batch_id, p.published_at, b.origin AS data_origin
        FROM publish.v_published_batches v
        JOIN publish.published_batch p ON p.source=v.source AND p.batch_id=v.batch_id AND p.batch_pk=v.batch_pk
        JOIN ingestion.batches b ON b.batch_pk=v.batch_pk AND b.source=v.source AND b.batch_id=v.batch_id
        WHERE b.status='succeeded') p ON p.source=m.source AND p.batch_id=m.batch_id AND p.data_origin=m.data_origin
    JOIN gold.gold_telco_customers c ON c.customer_key=m.customer_key AND c._source=m.source AND c.batch_id=m.batch_id
    WHERE m.source='telco'$sql$;
    END IF;
    IF to_regclass('gold.gold_kkbox_members') IS NOT NULL AND to_regclass('gold.gold_kkbox_train') IS NOT NULL AND to_regclass('gold.gold_kkbox_transactions') IS NOT NULL AND to_regclass('gold.gold_kkbox_user_logs') IS NOT NULL THEN
        branches := branches || CASE WHEN branches = '' THEN '' ELSE ' UNION ALL ' END || $sql$
    SELECT m."customer_key", m."source", m."batch_id", m."kind", m."as_of", m."value", m."label", m."unit", m."horizon", m."version", m."data_origin", m."reason"
    FROM app_read.model_metrics m
    JOIN (SELECT p.source, p.batch_id, p.published_at, b.origin AS data_origin
        FROM publish.v_published_batches v
        JOIN publish.published_batch p ON p.source=v.source AND p.batch_id=v.batch_id AND p.batch_pk=v.batch_pk
        JOIN ingestion.batches b ON b.batch_pk=v.batch_pk AND b.source=v.source AND b.batch_id=v.batch_id
        WHERE b.status='succeeded') p ON p.source=m.source AND p.batch_id=m.batch_id AND p.data_origin=m.data_origin
    JOIN gold.gold_kkbox_members c ON c.customer_key=m.customer_key AND c._source=m.source AND c.batch_id=m.batch_id
    WHERE m.source='kkbox'$sql$;
    END IF;
    IF to_regclass('gold.gold_amex_labels') IS NOT NULL AND to_regclass('gold.gold_amex_statements') IS NOT NULL THEN
        branches := branches || CASE WHEN branches = '' THEN '' ELSE ' UNION ALL ' END || $sql$
    SELECT m."customer_key", m."source", m."batch_id", m."kind", m."as_of", m."value", m."label", m."unit", m."horizon", m."version", m."data_origin", m."reason"
    FROM app_read.model_metrics m
    JOIN (SELECT p.source, p.batch_id, p.published_at, b.origin AS data_origin
        FROM publish.v_published_batches v
        JOIN publish.published_batch p ON p.source=v.source AND p.batch_id=v.batch_id AND p.batch_pk=v.batch_pk
        JOIN ingestion.batches b ON b.batch_pk=v.batch_pk AND b.source=v.source AND b.batch_id=v.batch_id
        WHERE b.status='succeeded') p ON p.source=m.source AND p.batch_id=m.batch_id AND p.data_origin=m.data_origin
    JOIN gold.gold_amex_labels c ON c.customer_key=m.customer_key AND c._source=m.source AND c.batch_id=m.batch_id
    WHERE m.source='amex'$sql$;
    END IF;
    IF to_regclass('gold.gold_bank_customers') IS NOT NULL AND to_regclass('gold.gold_bank_transactions') IS NOT NULL THEN
        branches := branches || CASE WHEN branches = '' THEN '' ELSE ' UNION ALL ' END || $sql$
    SELECT m."customer_key", m."source", m."batch_id", m."kind", m."as_of", m."value", m."label", m."unit", m."horizon", m."version", m."data_origin", m."reason"
    FROM app_read.model_metrics m
    JOIN (SELECT p.source, p.batch_id, p.published_at, b.origin AS data_origin
        FROM publish.v_published_batches v
        JOIN publish.published_batch p ON p.source=v.source AND p.batch_id=v.batch_id AND p.batch_pk=v.batch_pk
        JOIN ingestion.batches b ON b.batch_pk=v.batch_pk AND b.source=v.source AND b.batch_id=v.batch_id
        WHERE b.status='succeeded') p ON p.source=m.source AND p.batch_id=m.batch_id AND p.data_origin=m.data_origin
    JOIN gold.gold_bank_customers c ON c.customer_key=m.customer_key AND c._source=m.source AND c.batch_id=m.batch_id
    WHERE m.source='bank'$sql$;
    END IF;
    IF branches = '' THEN
        branches := $sql$SELECT m."customer_key", m."source", m."batch_id", m."kind", m."as_of", m."value", m."label", m."unit", m."horizon", m."version", m."data_origin", m."reason" FROM app_read.model_metrics m WHERE false$sql$;
    END IF;
    EXECUTE 'CREATE OR REPLACE VIEW copilot.model_metrics WITH (security_barrier) AS ' || branches;
END
$models$;
GRANT SELECT ON copilot.model_metrics TO copilot_reader;

-- Noms des indicateurs publiés et de leurs labels, lus de proche en proche dans l'index, sans parcourir les scores.
CREATE OR REPLACE VIEW copilot.published_kinds WITH (security_barrier) AS
    WITH RECURSIVE published AS (
        SELECT p.source, p.batch_id, p.published_at, b.origin AS data_origin
        FROM publish.v_published_batches v
        JOIN publish.published_batch p ON p.source=v.source AND p.batch_id=v.batch_id AND p.batch_pk=v.batch_pk
        JOIN ingestion.batches b ON b.batch_pk=v.batch_pk AND b.source=v.source AND b.batch_id=v.batch_id
        WHERE b.status='succeeded'
    ), kinds AS (
        SELECT p.source, p.batch_id, p.data_origin, (SELECT min(m.kind) FROM app_read.model_metrics m WHERE m.source=p.source AND m.batch_id=p.batch_id AND m.data_origin=p.data_origin) AS kind
        FROM published p
        UNION ALL
        SELECT p.source, p.batch_id, p.data_origin, (SELECT min(m.kind) FROM app_read.model_metrics m WHERE m.source=p.source AND m.batch_id=p.batch_id AND m.data_origin=p.data_origin AND m.kind > p.kind)
        FROM kinds p WHERE p.kind IS NOT NULL
    ), labels AS (
        SELECT p.*, (SELECT min(m.label) FROM app_read.model_metrics m WHERE m.source=p.source AND m.batch_id=p.batch_id AND m.data_origin=p.data_origin AND m.kind = p.kind) AS label
        FROM kinds p WHERE p.kind IS NOT NULL
        UNION ALL
        SELECT p.source, p.batch_id, p.data_origin, p.kind,
               (SELECT min(m.label) FROM app_read.model_metrics m WHERE m.source=p.source AND m.batch_id=p.batch_id AND m.data_origin=p.data_origin AND m.kind = p.kind AND m.label > p.label)
        FROM labels p WHERE p.label IS NOT NULL
    ) SELECT source, kind, label FROM labels;
GRANT SELECT ON copilot.published_kinds TO copilot_reader;

CREATE OR REPLACE VIEW copilot.indicator_dictionary WITH (security_barrier) AS
    SELECT d."indicator_id", d."grain", d."owner_task", d."source", d."title", d."definition", d."unit", d."note" FROM gold.gold_indicator_dictionary d;
GRANT SELECT ON copilot.indicator_dictionary TO copilot_reader;

COMMIT;
