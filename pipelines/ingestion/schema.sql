-- T06 — Registre des lots d'import (schéma `ingestion`) et zone de dépôt (schéma `staging`).
-- Le script est idempotent : il peut être rejoué sans effet sur les données existantes.

CREATE SCHEMA IF NOT EXISTS ingestion;
CREATE SCHEMA IF NOT EXISTS staging;

-- Un lot = les fichiers Parquet Silver d'une remise (source + identifiant de lot).
CREATE TABLE IF NOT EXISTS ingestion.batches (
    batch_pk            bigserial PRIMARY KEY,
    source              text        NOT NULL CHECK (source IN ('telco', 'kkbox', 'amex', 'bank')),
    batch_id            text        NOT NULL,
    origin              text        NOT NULL CHECK (origin IN ('observed', 'synthetic', 'replayed')),
    input_fingerprint   text        NOT NULL,
    contract_version    text        NOT NULL,
    processing_version  text        NOT NULL,
    status              text        NOT NULL CHECK (status IN ('running', 'succeeded', 'failed', 'purged')),
    files_total         integer,
    rows_read           bigint,
    rows_loaded         bigint,
    rows_rejected       bigint,
    max_reject_ratio    double precision,
    error               text,
    started_at          timestamptz NOT NULL DEFAULT now(),
    finished_at         timestamptz,
    UNIQUE (source, batch_id)
);

-- Les mêmes fichiers ne peuvent être importés avec succès qu'une seule fois par source,
-- quel que soit l'identifiant de lot choisi.
CREATE UNIQUE INDEX IF NOT EXISTS batches_one_success_per_input
    ON ingestion.batches (source, input_fingerprint) WHERE status = 'succeeded';

-- Un enregistrement par fichier de données du lot.
CREATE TABLE IF NOT EXISTS ingestion.batch_files (
    batch_pk        bigint  NOT NULL REFERENCES ingestion.batches ON DELETE CASCADE,
    table_name      text    NOT NULL,
    file_name       text    NOT NULL,
    object_key      text    NOT NULL,
    sha256          text    NOT NULL,
    size_bytes      bigint  NOT NULL,
    rows_expected   bigint,
    rows_read       bigint,
    rows_loaded     bigint,
    rows_rejected   bigint,
    reject_summary  jsonb,
    status          text    NOT NULL CHECK (status IN ('pending', 'loaded', 'failed')),
    error           text,
    PRIMARY KEY (batch_pk, table_name)
);

-- Lignes rejetées (échantillon borné par fichier ; le compte exact est dans batch_files).
CREATE TABLE IF NOT EXISTS ingestion.rejects (
    reject_id   bigserial PRIMARY KEY,
    batch_pk    bigint  NOT NULL REFERENCES ingestion.batches ON DELETE CASCADE,
    table_name  text    NOT NULL,
    row_number  bigint,
    reason      text    NOT NULL,
    column_name text,
    value       text
);
CREATE INDEX IF NOT EXISTS rejects_by_batch ON ingestion.rejects (batch_pk, table_name);

-- Contrôles de clés et de relations réalisés après chargement.
CREATE TABLE IF NOT EXISTS ingestion.batch_checks (
    batch_pk    bigint  NOT NULL REFERENCES ingestion.batches ON DELETE CASCADE,
    check_name  text    NOT NULL,
    severity    text    NOT NULL CHECK (severity IN ('block', 'warn')),
    violations  bigint  NOT NULL,
    PRIMARY KEY (batch_pk, check_name)
);

-- Chaque exécution de l'import, y compris les répétitions et les refus.
CREATE TABLE IF NOT EXISTS ingestion.attempts (
    attempt_id          bigserial PRIMARY KEY,
    source              text        NOT NULL,
    batch_id            text        NOT NULL,
    input_fingerprint   text,
    outcome             text        NOT NULL
        CHECK (outcome IN ('loaded', 'skipped_duplicate', 'conflict', 'blocked', 'failed')),
    batch_pk            bigint REFERENCES ingestion.batches ON DELETE SET NULL,
    detail              text,
    attempted_at        timestamptz NOT NULL DEFAULT now()
);

-- Dernier lot réussi de chaque source : point d'entrée recommandé pour T08.
CREATE OR REPLACE VIEW ingestion.v_current_batches AS
SELECT DISTINCT ON (source)
       source, batch_pk, batch_id, origin, input_fingerprint, contract_version,
       processing_version, rows_loaded, rows_rejected, finished_at
FROM ingestion.batches
WHERE status = 'succeeded'
ORDER BY source, finished_at DESC, batch_pk DESC;

-- Erreurs consultables : lots en échec, fichiers en échec, contrôles bloquants, refus.
CREATE OR REPLACE VIEW ingestion.v_errors AS
SELECT b.source, b.batch_id, NULL::text AS table_name, 'batch'::text AS kind,
       b.error AS detail, b.finished_at AS at
FROM ingestion.batches b WHERE b.status = 'failed'
UNION ALL
SELECT b.source, b.batch_id, f.table_name, 'file', f.error, b.finished_at
FROM ingestion.batch_files f JOIN ingestion.batches b USING (batch_pk) WHERE f.status = 'failed'
UNION ALL
SELECT b.source, b.batch_id, NULL, 'check:' || c.check_name,
       c.violations || ' violation(s), gravité ' || c.severity, b.finished_at
FROM ingestion.batch_checks c JOIN ingestion.batches b USING (batch_pk) WHERE c.violations > 0
UNION ALL
SELECT source, batch_id, NULL, 'attempt:' || outcome, detail, attempted_at
FROM ingestion.attempts WHERE outcome IN ('conflict', 'blocked', 'failed');
