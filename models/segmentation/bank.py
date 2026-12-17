"""Segmentation comportementale TTRS : affectations reproductibles et traçables.

Le module lit le registre ``bank_customers`` et les opérations ``bank_transactions`` de
la remise TTRS (T04, ``source = 'bank'``, clés ``bank:ttrs:<party_rk>``) et affecte
chaque client éligible à ``as_of`` à un segment selon la règle versionnée
``bank_activity_v1`` (``registry.py``) :

- fenêtre ``[as_of - 30 jours, as_of)`` : ``as_of`` exclu ;
- ``frequent`` : au moins ``frequent_count`` opérations dans la fenêtre (seuil 5 retenu) ;
- ``occasional`` : une à ``frequent_count - 1`` opérations ;
- ``no_recent_activity`` : historique connu avant ``as_of``, aucune opération récente ;
- ``no_history`` : aucun historique avant ``as_of`` (mesures nulles) ;
- hors population (``eligible = false``) : client observé seulement à ou après ``as_of``
  (``observed_after_as_of``), sans aucune observation (``no_observation``), ou clé
  inconnue (``unknown_customer``).

**Population éligible à `as_of`** : clients du registre observés avant ``as_of`` — au
moins une opération datée ``< as_of`` dans le lot, ou ``first_seen_date < as_of`` si la
colonne ``first_seen_date`` (ou ``first_observation_date``) est fournie par le registre.
Un client vu pour la première fois à ou après ``as_of`` n'est **pas** compté dans les
segments : il est rendu avec ``eligible = false`` et son motif, jamais classé
``no_history``.

Chaque ligne d'affectation porte : ``source``, ``customer_key``, ``data_origin``
(``observed``), ``batch_id``, ``origin`` (provenance du lot), ``as_of``, ``rule_version``,
``frequent_count``, ``rule_fingerprint``, les mesures (récence, opérations 30 j, jours
actifs, catégories distinctes, historique), ``segment``, ``segment_reason`` et
``eligible``.

La devise et l'unité monétaire de TTRS sont inconnues : la règle n'utilise que le
comportement (dates, nombre d'opérations, jours actifs, catégories), jamais les montants.

Si le registre porte une date de première observation (``first_seen_date``), un client
sans opération dans le lot mais observé avant ``as_of`` est éligible (``no_history``) ;
sans cette colonne, le registre est réputé complet et un client sans opération est
signalé ``no_observation`` (hors population), faute d'historique vérifiable.
"""

import argparse
import json
from datetime import date, datetime
from pathlib import Path

import duckdb

from .registry import (
    BEHAVIOR_RULE, BehaviorRule, DEFAULT_THRESHOLD, RULE_VERSION, SEGMENTS, WINDOW_DAYS,
)

#: Colonnes du registre ``bank_customers`` (contrat bank-ttrs-0.1) ; ``first_seen_date``
#: est optionnelle et documentée comme extension.
CUSTOMERS_REQUIRED = {"source", "customer_id"}
CUSTOMERS_FIRST_SEEN = ("first_seen_date", "first_observation_date")
#: Colonnes d'opérations utilisées (contrat bank-ttrs-0.1).
TRANSACTIONS_REQUIRED = {"source", "customer_id", "transaction_date", "merchant_category_code"}
#: Préfixe des clés TTRS (toute autre provenance est rejetée).
KEY_PREFIX = "bank:ttrs:"
#: Source et origine des données TTRS (T04).
SOURCE = "bank"
DATA_ORIGIN = "observed"
#: Lot local de la remise utilisée par défaut (documentation, pas de lecture de données).
DEFAULT_BATCH_ID = "ttrs-654843a-run2"
DEFAULT_ORIGIN = "silver/ttrs-654843a-run2"


def _quote(path):
    return str(path).replace("'", "''")


def _columns(db, view):
    return [row[0] for row in db.execute(f"DESCRIBE {view}").fetchall()]


def load_views(db, transactions, customers):
    """Crée les vues DuckDB ``bank_transactions`` et ``bank_customers`` (Parquet T04)."""
    db.read_parquet(_quote(transactions)).create_view("bank_transactions", replace=True)
    db.read_parquet(_quote(customers)).create_view("bank_customers", replace=True)
    transaction_columns = set(_columns(db, "bank_transactions"))
    customer_columns = set(_columns(db, "bank_customers"))
    missing = TRANSACTIONS_REQUIRED - transaction_columns
    if missing:
        raise ValueError(f"bank_transactions : colonnes manquantes {sorted(missing)}.")
    missing = CUSTOMERS_REQUIRED - customer_columns
    if missing:
        raise ValueError(f"bank_customers : colonnes manquantes {sorted(missing)}.")
    return customer_columns, transaction_columns


def first_seen_column(customer_columns):
    """Colonne de première observation fournie par le registre, ou ``None``."""
    for name in CUSTOMERS_FIRST_SEEN:
        if name in customer_columns:
            return name
    return None


def _validate_customer_keys(db):
    """Rejette toute clé qui n'est pas TTRS : source ``bank`` et préfixe ``bank:ttrs:``."""
    invalid = db.execute("""
        SELECT count(*) FROM bank_customers
        WHERE source IS DISTINCT FROM 'bank' OR customer_id IS NULL
           OR NOT starts_with(customer_id, 'bank:ttrs:') OR trim(substr(customer_id, 11)) = ''
    """).fetchone()[0]
    if invalid:
        raise ValueError(f"{invalid} clients du registre ne portent pas une clé TTRS valide.")
    invalid = db.execute("""
        SELECT count(*) FROM bank_transactions
        WHERE source IS DISTINCT FROM 'bank' OR customer_id IS NULL
           OR NOT starts_with(customer_id, 'bank:ttrs:') OR transaction_date IS NULL
    """).fetchone()[0]
    if invalid:
        raise ValueError(f"{invalid} opérations ne portent pas une clé TTRS valide ou une date.")
    duplicate = db.execute("""
        SELECT 1 FROM bank_customers GROUP BY customer_id HAVING count(*) > 1 LIMIT 1
    """).fetchone()
    if duplicate:
        raise ValueError("bank_customers : plusieurs lignes pour une même clé client.")


def _validate_duplicates(db):
    """Rejette les doublons d'opérations attestés par identifiant ou numéro de ligne.

    ``transaction_id`` et ``source_row_number`` sont la clé technique de T04 (contrat
    bank-ttrs-0.1) : leur présence déclenche le contrôle d'unicité. Un jeu sans aucune
    colonne technique (saisie T15 minimale) n'est pas rejeté ici : la remise réelle les
    porte, et ``verify_ttrs`` contrôle le schéma complet.
    """
    columns = set(_columns(db, "bank_transactions"))
    checked = []
    for name in ("transaction_id", "source_row_number"):
        if name not in columns:
            continue
        duplicate = db.execute(f"""
            SELECT {name} FROM bank_transactions GROUP BY {name}
            HAVING count(*) > 1 LIMIT 1
        """).fetchone()
        if duplicate:
            raise ValueError(f"bank_transactions : {name} dupliqué.")
        checked.append(name)
    return checked


def check_window(db, as_of, rule: BehaviorRule):
    """Vérifie que le lot couvre la fenêtre ``[as_of - window, as_of)``.

    La fenêtre doit être entièrement couverte par les dates du lot : la première date
    observée du lot est ``<= as_of - window`` et la dernière est ``>= as_of - 1``. Sinon
    l'extraction au début de l'historique (2019-01-01 pour TTRS) verrait une fenêtre
    incomplète comme une absence d'activité.
    """
    minimum, maximum = db.execute(
        "SELECT min(transaction_date), max(transaction_date) FROM bank_transactions"
    ).fetchone()
    if minimum is None:
        raise ValueError("bank_transactions est vide.")
    start = date.fromordinal(as_of.toordinal() - rule.window_days)
    end = date.fromordinal(as_of.toordinal() - 1)
    if start < minimum or end > maximum:
        raise ValueError(
            f"La fenêtre de {rule.window_days} jours [{start}, {end}] n'est pas couverte par le "
            f"lot TTRS (dates du lot {minimum} à {maximum}).")
    return {"window_start": start.isoformat(), "window_end": end.isoformat(),
            "lot_first_date": minimum.isoformat(), "lot_last_date": maximum.isoformat()}


def segment_bank(db, transactions, customers, as_of, batch_id=DEFAULT_BATCH_ID,
                 origin=DEFAULT_ORIGIN, rule: BehaviorRule = BEHAVIOR_RULE,
                 require_window_coverage=True):
    """Affecte chaque client TTRS éligible à ``as_of`` à un segment comportemental.

    Retourne un tableau Arrow, une ligne par client du registre TTRS, triée par
    ``customer_key``. Chaque ligne porte la traçabilité (source, origine, lot, date
    d'observation, version de règle, seuil, empreinte) et le motif d'affectation.
    """
    if not isinstance(as_of, date) or isinstance(as_of, datetime):
        raise ValueError("as_of doit être une date (sans heure).")
    customer_columns, _ = load_views(db, transactions, customers)
    _validate_customer_keys(db)
    _validate_duplicates(db)
    window = check_window(db, as_of, rule) if require_window_coverage else None
    first_seen = first_seen_column(customer_columns)
    first_seen_sql = f"c.{first_seen}" if first_seen else "NULL::DATE"

    # Activité connue avant as_of, par client : dernière opération, compteurs de fenêtre.
    # Une opération datée >= as_of n'entre ni dans la fenêtre ni dans la récence.
    query = f"""
        WITH config AS (
            SELECT ?::DATE AS as_of, ?::INTEGER AS window_days, ?::INTEGER AS frequent_count
        ), activity AS (
            SELECT t.customer_id,
                   max(t.transaction_date) AS last_transaction_date,
                   min(t.transaction_date) AS first_transaction_date,
                   count(*) FILTER (WHERE t.transaction_date >= p.as_of - p.window_days) AS operations_window,
                   count(DISTINCT t.transaction_date)
                       FILTER (WHERE t.transaction_date >= p.as_of - p.window_days) AS active_days_window,
                   count(DISTINCT t.merchant_category_code)
                       FILTER (WHERE t.transaction_date >= p.as_of - p.window_days
                                  AND t.merchant_category_code IS NOT NULL) AS categories_window
            FROM bank_transactions t CROSS JOIN config p
            WHERE t.source = 'bank' AND starts_with(t.customer_id, 'bank:ttrs:')
              AND t.transaction_date < p.as_of
            GROUP BY t.customer_id
        ), all_activity AS (
            SELECT t.customer_id, min(t.transaction_date) AS first_transaction_any
            FROM bank_transactions t
            WHERE t.source = 'bank' AND starts_with(t.customer_id, 'bank:ttrs:')
            GROUP BY t.customer_id
        ), customers AS (
            SELECT c.customer_id, {first_seen_sql} AS first_seen_date
            FROM bank_customers c CROSS JOIN config p
            WHERE c.source = 'bank' AND starts_with(c.customer_id, 'bank:ttrs:')
        ), measured AS (
            SELECT cu.customer_id, cu.first_seen_date,
                   a.last_transaction_date,
                   coalesce(a.first_transaction_date, cu.first_seen_date) AS first_known_date,
                   CASE WHEN a.last_transaction_date IS NOT NULL
                        THEN (p.as_of - a.last_transaction_date) END AS recency_days,
                   CASE WHEN a.last_transaction_date IS NOT NULL
                        THEN p.as_of - coalesce(a.first_transaction_date, cu.first_seen_date) END
                       AS history_days,
                   a.operations_window, a.active_days_window, a.categories_window,
                   (a.last_transaction_date IS NOT NULL OR cu.first_seen_date IS NOT NULL) AS has_history,
                   -- Éligible à as_of : historique connu strictement avant as_of (opération ou
                   -- date de première observation du registre strictement antérieure).
                   (a.last_transaction_date IS NOT NULL
                    OR (cu.first_seen_date IS NOT NULL AND cu.first_seen_date < p.as_of)) AS eligible,
                   CASE
                       WHEN a.last_transaction_date IS NOT NULL
                         OR (cu.first_seen_date IS NOT NULL AND cu.first_seen_date < p.as_of) THEN NULL
                       WHEN (cu.first_seen_date IS NOT NULL AND cu.first_seen_date >= p.as_of)
                         OR (aa.first_transaction_any IS NOT NULL AND aa.first_transaction_any >= p.as_of)
                         THEN 'observed_after_as_of'
                       ELSE 'no_observation'
                   END AS ineligibility_reason
            FROM customers cu CROSS JOIN config p
            LEFT JOIN activity a ON a.customer_id = cu.customer_id
            LEFT JOIN all_activity aa ON aa.customer_id = cu.customer_id
        )
        SELECT 'bank' AS source,
               m.customer_id AS customer_key,
               '{DATA_ORIGIN}' AS data_origin,
               ? AS batch_id,
               ? AS origin,
               p.as_of AS as_of,
               ? AS rule_version,
               ?::INTEGER AS frequent_count,
               ? AS rule_fingerprint,
               m.first_seen_date,
               m.last_transaction_date,
               m.recency_days,
               CASE WHEN m.eligible THEN m.operations_window END AS operations_30d,
               CASE WHEN m.eligible THEN m.active_days_window END AS active_days_30d,
               CASE WHEN m.eligible THEN m.categories_window END AS categories_30d,
               CASE WHEN m.eligible THEN m.history_days END AS history_days,
               m.eligible,
               CASE
                   WHEN NOT m.eligible THEN NULL
                   WHEN m.last_transaction_date IS NULL THEN 'no_history'
                   WHEN m.operations_window = 0 THEN 'no_recent_activity'
                   WHEN m.operations_window >= p.frequent_count THEN 'frequent'
                   ELSE 'occasional'
               END AS segment,
               CASE
                   WHEN NOT m.eligible THEN m.ineligibility_reason
                   WHEN m.last_transaction_date IS NULL THEN 'no_history_before_as_of'
                   WHEN m.operations_window = 0 THEN 'no_operation_in_window'
                   WHEN m.operations_window >= p.frequent_count THEN 'operations_at_least_threshold'
                   ELSE 'operations_below_threshold'
               END AS segment_reason,
               ? AS segment_reason_rule
        FROM measured m CROSS JOIN config p
        ORDER BY customer_key
    """
    params = [as_of, rule.window_days, rule.frequent_count, batch_id, origin, rule.rule_version,
              rule.frequent_count, rule.fingerprint(), rule.threshold_comparison]
    result = db.execute(query, params).fetch_arrow_table()
    return result


def aggregate_report(assignments, rule: BehaviorRule = BEHAVIOR_RULE, batch_id=DEFAULT_BATCH_ID,
                     origin=DEFAULT_ORIGIN):
    """Rapport agrégé par segment : effectifs, parts, profils, couverture (sans identifiant).

    ``assignments`` : table DuckDB ou cadre issu de ``segment_bank``. Le rapport donne,
    par segment : effectif, part parmi les éligibles, part des éligibles couverte,
    profil médian (récence, opérations 30 j, jours actifs, catégories), taux de clients
    sans activité récente ; et hors population : effectif et motifs.
    """
    if isinstance(assignments, duckdb.DuckDBPyRelation):
        frame = assignments.to_arrow_table()
    else:
        frame = assignments
    db = duckdb.connect()
    db.register("assignments", frame)
    rows = db.execute("""
        SELECT segment, count(*) AS clients,
               median(recency_days) AS median_recency_days,
               median(operations_30d) AS median_operations_30d,
               median(active_days_30d) AS median_active_days_30d,
               median(categories_30d) AS median_categories_30d,
               avg(operations_30d) AS mean_operations_30d,
               avg(categories_30d) AS mean_categories_30d,
               avg(CASE WHEN operations_30d >= 1 THEN 1.0 ELSE 0.0 END) AS share_active,
               avg(CASE WHEN categories_30d >= 2 THEN 1.0 ELSE 0.0 END) AS share_multi_category
        FROM assignments WHERE eligible GROUP BY segment
    """).fetchall()
    columns = [d[0] for d in db.description]
    by_segment = [dict(zip(columns, row)) for row in rows]
    eligible = int(db.execute("SELECT count(*) FROM assignments WHERE eligible").fetchone()[0])
    total = int(db.execute("SELECT count(*) FROM assignments").fetchone()[0])
    reasons = dict(db.execute("""
        SELECT coalesce(segment_reason, 'none'), count(*) FROM assignments GROUP BY 1 ORDER BY 1
    """).fetchall())
    for item in by_segment:
        item["share_of_eligible"] = item["clients"] / eligible if eligible else None
        item["share_of_population"] = item["clients"] / total if total else None
        for key in ("median_recency_days", "median_operations_30d", "median_active_days_30d",
                    "median_categories_30d", "mean_operations_30d", "mean_categories_30d",
                    "share_active", "share_multi_category"):
            item[key] = None if item[key] is None else float(item[key])
    not_eligible_reasons = {str(key): int(value) for key, value in db.execute("""
        SELECT coalesce(segment_reason, 'none'), count(*)
        FROM assignments WHERE NOT eligible GROUP BY 1 ORDER BY 1
    """).fetchall()}
    db.close()
    return {
        "rule": rule.as_dict(),
        "source": SOURCE,
        "data_origin": DATA_ORIGIN,
        "batch_id": batch_id,
        "origin": origin,
        "population_total": total,
        "population_eligible": eligible,
        "coverage": eligible / total if total else None,
        "segments": {
            **{segment: next((item for item in by_segment if item["segment"] == segment),
                             {"segment": segment, "clients": 0, "share_of_eligible": 0.0,
                              "share_of_population": 0.0, "median_recency_days": None,
                              "median_operations_30d": None, "median_active_days_30d": None,
                              "median_categories_30d": None, "mean_operations_30d": None,
                              "mean_categories_30d": None, "share_active": None,
                              "share_multi_category": None})
               for segment in SEGMENTS if segment != "not_eligible"},
            "not_eligible": {
                "segment": "not_eligible", "clients": total - eligible,
                "share_of_eligible": 0.0 if eligible else None,
                "share_of_population": (total - eligible) / total if total else None,
                "reasons": not_eligible_reasons,
            },
        },
        "reasons": reasons,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--transactions", type=Path, required=True)
    parser.add_argument("--customers", type=Path, required=True)
    parser.add_argument("--as-of", type=date.fromisoformat, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--batch-id", default=DEFAULT_BATCH_ID)
    parser.add_argument("--origin", default=DEFAULT_ORIGIN)
    parser.add_argument("--frequent-count", type=int, default=DEFAULT_THRESHOLD,
                        help="Seuil frequent (défaut 5) : opérations_30d >= seuil.")
    parser.add_argument("--report", type=Path, help="Rapport agrégé JSON (sans identifiant).")
    args = parser.parse_args()
    if args.frequent_count < 2:
        parser.error("Le seuil frequent doit valoir au moins 2 (sinon le segment occasional est vide).")
    output = args.output.resolve()
    if output.is_relative_to(Path(__file__).resolve().parents[2]) or output.exists():
        parser.error("Choisir un nouveau fichier de sortie hors du dépôt.")
    report_path = None
    if args.report is not None:
        report_path = args.report.resolve()
        if report_path.is_relative_to(Path(__file__).resolve().parents[2]) or report_path.exists():
            parser.error("Choisir un nouveau fichier de rapport hors du dépôt.")
    rule = BEHAVIOR_RULE.with_threshold(args.frequent_count)
    with duckdb.connect(config={"memory_limit": "2GB", "threads": 2}) as db:
        result = segment_bank(db, args.transactions, args.customers, args.as_of,
                              batch_id=args.batch_id, origin=args.origin, rule=rule)
        assignments = db.from_arrow(result)
        assignments.write_parquet(str(output))
        report = aggregate_report(result, rule=rule, batch_id=args.batch_id, origin=args.origin)
        if report_path is not None:
            report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n",
                                   encoding="utf-8")
        for segment in SEGMENTS:
            item = report["segments"][segment]
            print(f"{segment} {item['clients']}")
        print(f"{result.num_rows} clients, {report['population_eligible']} éligibles. "
              f"Règle {rule.rule_version}, seuil {rule.frequent_count}.")


if __name__ == "__main__":
    main()
