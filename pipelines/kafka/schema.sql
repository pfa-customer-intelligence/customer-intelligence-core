-- T07 : événements rejoués, progression du consommateur et rejets.
-- Le script est idempotent.

CREATE SCHEMA IF NOT EXISTS events;

CREATE TABLE IF NOT EXISTS events.customer_events (
    event_id        uuid PRIMARY KEY,
    source          text NOT NULL CHECK (source IN ('telco', 'kkbox', 'amex', 'bank')),
    customer_id     text NOT NULL,
    event_type      text NOT NULL,
    event_time      timestamptz NOT NULL,
    ingested_at     timestamptz NOT NULL,
    consumed_at     timestamptz NOT NULL DEFAULT now(),
    schema_version  text NOT NULL,
    origin          text NOT NULL CHECK (origin IN ('replayed', 'synthetic')),
    is_simulated    boolean NOT NULL,
    is_late         boolean NOT NULL,
    batch_id        text,
    payload         jsonb NOT NULL,
    topic           text NOT NULL,
    kafka_partition integer NOT NULL,
    kafka_offset    bigint NOT NULL,
    repaired_from   bigint
);
CREATE INDEX IF NOT EXISTS customer_events_source_time ON events.customer_events (source, event_time);
CREATE INDEX IF NOT EXISTS customer_events_customer_time ON events.customer_events (customer_id, event_time);

-- Progression : mise à jour dans la même transaction que les effets des messages lus.
CREATE TABLE IF NOT EXISTS events.consumer_offsets (
    consumer_group  text NOT NULL,
    topic           text NOT NULL,
    kafka_partition integer NOT NULL,
    next_offset     bigint NOT NULL,
    duplicates      bigint NOT NULL DEFAULT 0,
    updated_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (consumer_group, topic, kafka_partition)
);

-- Plus grand event_time vu par partition : sert à repérer les événements tardifs. Les événements d'un client
-- restent dans une même partition, dont l'ordre d'arrivée est celui du rejeu.
CREATE TABLE IF NOT EXISTS events.watermarks (
    topic           text NOT NULL,
    kafka_partition integer NOT NULL,
    max_event_time  timestamptz NOT NULL,
    PRIMARY KEY (topic, kafka_partition)
);

-- Messages refusés : message d'origine conservé tel quel, motif, état de reprise.
CREATE TABLE IF NOT EXISTS events.rejected_events (
    reject_id       bigserial PRIMARY KEY,
    topic           text NOT NULL,
    kafka_partition integer NOT NULL,
    kafka_offset    bigint NOT NULL,
    rule            text NOT NULL,
    detail          text NOT NULL,
    raw_value       bytea NOT NULL,
    rejected_at     timestamptz NOT NULL DEFAULT now(),
    resolved_at     timestamptz,
    resolution      text CHECK (resolution IN ('reprocessed', 'repaired')),
    UNIQUE (topic, kafka_partition, kafka_offset)
);
