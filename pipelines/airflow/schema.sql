-- T09 — Journal des publications (schéma `publish`).
-- Le script est idempotent : il peut être rejoué sans effet sur les données existantes.

CREATE SCHEMA IF NOT EXISTS publish;

-- Un lot T06 est identifié par (source, batch_id) ; batch_pk renvoie à ingestion.batches.
CREATE TABLE IF NOT EXISTS publish.published_batch (
    source       text        NOT NULL,
    batch_id     text        NOT NULL,
    batch_pk     bigint      NOT NULL,
    published_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (source, batch_id)
);

-- Dernier lot publié de chaque source : c'est le lot que lisent les vues gold.
CREATE OR REPLACE VIEW publish.v_published_batches AS
SELECT DISTINCT ON (source)
       source, batch_id, batch_pk
FROM publish.published_batch
ORDER BY source, published_at DESC, batch_pk DESC;
