"""Publication d'un lot contrôlé : une ligne de journal, en une transaction et une seule fois.

Les vues gold lisent `publish.v_published_batches`, le dernier lot publié de chaque source.
Publier un lot, c'est l'inscrire dans `publish.published_batch` : le Gold bascule sur ce lot
au moment du COMMIT, et pas avant. Un lot déjà publié n'est jamais réinscrit, et un lot dont
la publication échoue n'est pas inscrit, donc la reprise repart d'un état valide.
"""

from __future__ import annotations

import sys
from pathlib import Path

import psycopg

INGESTION_PROJECT = Path(__file__).resolve().parents[1] / "ingestion"
if str(INGESTION_PROJECT) not in sys.path:
    sys.path.insert(0, str(INGESTION_PROJECT))

from importer import dsn_from_environment  # noqa: E402

SCHEMA_SQL = Path(__file__).resolve().parent / "schema.sql"
COPILOT_SQL = Path(__file__).resolve().parents[2] / "infra" / "sql" / "copilot_reader.sql"


def candidate_batch_pk(value) -> int:
    """Vérifie que `value` est un batch_pk entier positif, avant de le passer à dbt."""
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"batch_pk invalide : {value!r} (entier positif attendu).")
    return value


def apply_schema(dsn: str | None = None) -> None:
    """Crée le schéma `publish` s'il manque (script idempotent)."""
    with psycopg.connect(dsn or dsn_from_environment(), autocommit=True) as connection:
        with connection.transaction():
            connection.execute("SELECT pg_advisory_xact_lock(hashtext('t09:schema'))")
            connection.execute(SCHEMA_SQL.read_text(encoding="utf-8"))


def restore_copilot_views(dsn: str | None = None) -> bool:
    """Recrée les vues du Copilot, que dbt supprime en recréant le Gold ; sans effet si le Copilot n'est pas activé."""
    with psycopg.connect(dsn or dsn_from_environment(), autocommit=True) as connection:
        if connection.execute("SELECT to_regnamespace('copilot')").fetchone()[0] is None:
            return False
        connection.execute(COPILOT_SQL.read_text(encoding="utf-8"))
    return True


def publish_batch(batch_pk: int, dsn: str | None = None) -> bool:
    """Publie le lot `batch_pk`. Retourne True s'il vient d'être inscrit, False s'il l'était déjà.

    (source, batch_id) sont lus dans `ingestion.batches` : un `skipped_duplicate` jumeau de T06
    renvoie le batch_pk d'un autre identifiant, et c'est ce lot réel qui est inscrit.
    Lève ValueError si le lot n'existe pas ou n'a pas réussi l'import.
    """
    batch_pk = candidate_batch_pk(batch_pk)
    with psycopg.connect(dsn or dsn_from_environment()) as connection:
        with connection.transaction():
            row = connection.execute(
                "SELECT source, batch_id FROM ingestion.batches WHERE batch_pk = %s AND status = 'succeeded'",
                (batch_pk,),
            ).fetchone()
            if row is None:
                raise ValueError(f"Lot {batch_pk} absent du registre T06 ou non réussi : rien n'est publié.")
            inserted = connection.execute(
                "INSERT INTO publish.published_batch (source, batch_id, batch_pk, published_at) "
                "VALUES (%s, %s, %s, now()) ON CONFLICT (source, batch_id) DO NOTHING",
                (row[0], row[1], batch_pk),
            ).rowcount
    return inserted == 1
