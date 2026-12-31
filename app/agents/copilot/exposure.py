"""Objets exposés au Copilot : noms, colonnes autorisées et CTE filtrées construites par le backend.

Le SQL du LLM ne voit que des CTE nommées comme les tables Gold métier (plus ``model_metrics`` et
``indicator_dictionary``), limitées à la source traitée, au lot publié, aux clients du registre de la
source et aux colonnes autorisées. Toute autre colonne (données sensibles, colonnes techniques) est
inconnue. Le filtrage reprend ``table_selection`` et ``model_selection`` du dashboard T19.
"""

from dataclasses import dataclass, field

from app.dashboard_read import model_selection, period_clause, table_selection
from app.gold import CUSTOMER_TABLES

MODEL_METRICS = "model_metrics"
DICTIONARY = "indicator_dictionary"
KINDS_VIEW = "published_kinds"  # lue par le backend seulement, jamais par le SQL du LLM
KEYS = ("customer_key", "batch_id")

# Colonnes métier autorisées (noms snake_case des contrats d'ingestion, repris tels quels en Gold).
# Toute colonne absente de ces listes est inconnue du Copilot, en particulier les colonnes de SENSITIVE.
TABLES: dict[str, dict[str, tuple[tuple[str, ...], str | None]]] = {
    "telco": {
        "gold_telco_customers": ((
            "contract", "tenure_in_months", "monthly_charge", "total_charges", "total_revenue", "total_refunds",
            "total_extra_data_charges", "total_long_distance_charges", "avg_monthly_gb_download",
            "avg_monthly_long_distance_charges", "internet_type", "offer", "payment_method", "paperless_billing",
            "number_of_referrals", "referred_a_friend", "satisfaction_score", "senior_citizen", "phone_service",
            "multiple_lines", "internet_service", "online_security", "online_backup", "device_protection_plan",
            "premium_tech_support", "streaming_tv", "streaming_movies", "streaming_music", "unlimited_data", "churn",
        ), None),
    },
    "kkbox": {
        "gold_kkbox_members": (("registered_via", "registration_init_time"), None),
        "gold_kkbox_train": (("is_churn",), None),
        "gold_kkbox_transactions": (("payment_method_id", "payment_plan_days", "plan_list_price", "actual_amount_paid",
                                     "is_auto_renew", "transaction_date", "membership_expire_date", "is_cancel"),
                                    "transaction_date"),
        "gold_kkbox_user_logs": (("date", "num_25", "num_50", "num_75", "num_985", "num_100", "num_unq", "total_secs"), "date"),
    },
    "amex": {
        "gold_amex_labels": (("target",), None),
        "gold_amex_statements": (("s_2",), "s_2"),
    },
    "bank": {
        "gold_bank_customers": ((), None),
        "gold_bank_transactions": (("transaction_date", "amount_raw", "currency", "account_type_code", "transaction_type_code",
                                    "merchant_type_code", "merchant_group_code", "merchant_category_code"), "transaction_date"),
    },
}
MODEL_COLUMNS = ("customer_key", "source", "batch_id", "kind", "as_of", "value", "label", "unit", "horizon", "version",
                 "data_origin", "reason")
DICTIONARY_COLUMNS = ("indicator_id", "grain", "owner_task", "source", "title", "definition", "unit", "note")

# Colonnes jamais exposées (documentées dans le contrat, vérifiées par les tests).
SENSITIVE = {
    "gold_telco_customers": ("age", "gender", "city", "latitude", "longitude", "zip_code", "population", "married",
                             "partner", "dependents", "number_of_dependents", "under_30"),
    "gold_kkbox_members": ("city", "bd", "gender"),
}
TECHNICAL = ("_batch_pk", "_row_number", "_source", "_origin")

SOURCE_LABELS = {"telco": "Telco", "kkbox": "KKBox", "amex": "AmEx", "bank": "Banque (TTRS)"}
SOURCE_NOTES = {
    "amex": "AmEx : target = défaut de paiement à 120 jours (jamais un churn).",
    "telco": "Telco : churn = résiliation observée (instantané, sans date d'observation).",
    "kkbox": "KKBox : is_churn = churn observé (instantané, sans date d'observation).",
}


def object_names(source: str) -> tuple[str, ...]:
    return (*TABLES[source], MODEL_METRICS, DICTIONARY)


def all_object_names() -> set[str]:
    return {name for source in TABLES for name in object_names(source)}


def allowed_columns(name: str) -> tuple[str, ...]:
    if name == MODEL_METRICS:
        return MODEL_COLUMNS
    if name == DICTIONARY:
        return DICTIONARY_COLUMNS
    for tables in TABLES.values():
        if name in tables:
            return (*KEYS, *tables[name][0])
    raise KeyError(name)


def date_column(name: str) -> str | None:
    if name == MODEL_METRICS:
        return "as_of"
    for tables in TABLES.values():
        if name in tables:
            return tables[name][1]
    return None


@dataclass
class Exposure:
    """Objets visibles pour une source : colonnes réellement présentes (et autorisées), types, publication."""

    source: str
    info: dict
    columns: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    via_views: bool = False
    # Kinds publiés de ``model_metrics`` et leurs labels ; valeurs des colonnes à peu de modalités.
    kinds: dict[str, list[str]] = field(default_factory=dict)
    values: dict[str, list[str]] = field(default_factory=dict)
    # Kinds imposés par la question : aucune autre ligne de ``model_metrics`` n'est lisible.
    only_kinds: tuple[str, ...] = ()

    def names(self) -> set[str]:
        return set(self.columns)

    def column_names(self, name: str) -> set[str]:
        return {column for column, _ in self.columns[name]}

    def cte(self, name: str, period) -> tuple[str, list]:
        """Corps de la CTE ``name`` et ses paramètres ; la période est ajoutée aux objets datés, les kinds imposés à
        ``model_metrics``."""
        body, params = self._body(name, period)
        if name == MODEL_METRICS and self.only_kinds:
            return (f"SELECT * FROM ({body}) AS scores WHERE kind IN ({','.join('?' for _ in self.only_kinds)})",
                    [*params, *self.only_kinds])
        return body, params

    def _body(self, name: str, period) -> tuple[str, list]:
        columns = ", ".join(f'"{column}"' for column, _ in self.columns[name])
        dated = date_column(name)
        applied = period if dated else None
        if self.via_views:
            condition, params = period_clause(f'"{dated}"', applied) if dated else ("", [])
            if name in (MODEL_METRICS, DICTIONARY):
                if name == DICTIONARY:
                    return f"SELECT {columns} FROM copilot.{name} WHERE source=?{condition}", [self.source, *params]
                # Lot et origine déjà connus : l'index se lit sans attendre la jointure avec la publication.
                return (f"SELECT {columns} FROM copilot.{name} WHERE source=? AND batch_id=? AND data_origin=?{condition}",
                        [self.source, self.info["batch_id"], self.info["data_origin"], *params])
            return f"SELECT {columns} FROM copilot.{name} WHERE true{condition}", params
        if name == MODEL_METRICS:
            query, params = model_selection(self.source, self.info, applied)
        elif name == DICTIONARY:
            query, params = "SELECT * FROM gold.gold_indicator_dictionary WHERE source=?", [self.source]
        else:
            query, params = table_selection(self.source, self.info, name, dated, applied)
        return f"SELECT {columns} FROM ({query}) AS selected", params


#: Colonnes de texte dont les modalités sont données au LLM et contrôlées dans les filtres.
VALUE_COLUMNS = {"telco": ("gold_telco_customers", ("contract", "internet_type", "offer", "payment_method"))}
MAX_VALUES = 12


def published_values(db, exposure: Exposure) -> None:
    """Complète ``exposure`` : kinds publiés avec leurs labels, et modalités des colonnes de ``VALUE_COLUMNS``."""
    if MODEL_METRICS in exposure.columns:
        if exposure.via_views:
            query, params = f"SELECT kind, label FROM copilot.{KINDS_VIEW} WHERE source=? ORDER BY kind, label", [exposure.source]
        else:
            body, params = exposure.cte(MODEL_METRICS, None)
            query = f"SELECT DISTINCT kind, label FROM ({body}) AS scores ORDER BY kind, label"
        for row in db.rows(query, params):
            labels = exposure.kinds.setdefault(row["kind"], [])
            if row["label"] is not None:
                labels.append(row["label"])
    table, names = VALUE_COLUMNS.get(exposure.source, (None, ()))
    for name in names:
        if table not in exposure.columns or name not in exposure.column_names(table):
            continue
        body, params = exposure.cte(table, None)
        rows = db.rows(f'SELECT DISTINCT "{name}" AS item FROM ({body}) AS data WHERE "{name}" IS NOT NULL ORDER BY 1 LIMIT {MAX_VALUES + 1}',
                       params)
        if len(rows) <= MAX_VALUES:
            exposure.values[name] = [str(row["item"]) for row in rows]


def introspect(db, source: str, info: dict, *, via_views: bool) -> Exposure:
    """Colonnes autorisées réellement présentes, en une requête sur ``information_schema``."""
    names = object_names(source)
    if via_views:
        rows = db.rows(f"""SELECT table_name, column_name, data_type FROM information_schema.columns
            WHERE table_schema='copilot' AND table_name IN ({','.join('?' for _ in names)})
            ORDER BY table_name, ordinal_position""", list(names))
    else:
        gold_names = [name for name in names if name not in (MODEL_METRICS, DICTIONARY)] + ["gold_indicator_dictionary"]
        rows = db.rows(f"""SELECT CASE WHEN table_schema='app_read' THEN 'model_metrics'
                WHEN table_name='gold_indicator_dictionary' THEN 'indicator_dictionary' ELSE table_name END AS table_name,
                column_name, data_type FROM information_schema.columns
            WHERE (table_schema='gold' AND table_name IN ({','.join('?' for _ in gold_names)}))
               OR (table_schema='app_read' AND table_name='model_metrics')
            ORDER BY table_schema, table_name, ordinal_position""", gold_names)
    present: dict[str, dict[str, str]] = {}
    for row in rows:
        present.setdefault(row["table_name"], {})[row["column_name"].lower()] = str(row["data_type"]).lower()
    exposure = Exposure(source=source, info=info, via_views=via_views)
    for name in names:
        if name not in present:
            continue
        exposure.columns[name] = [(column, present[name][column]) for column in allowed_columns(name) if column in present[name]]
    return exposure


def customer_table(source: str) -> str:
    return CUSTOMER_TABLES[source]


# --- Script PostgreSQL du rôle copilot_reader (infra/sql/copilot_reader.sql) ----------------------

PUBLISHED = """SELECT p.source, p.batch_id, p.published_at, b.origin AS data_origin
        FROM publish.v_published_batches v
        JOIN publish.published_batch p ON p.source=v.source AND p.batch_id=v.batch_id AND p.batch_pk=v.batch_pk
        JOIN ingestion.batches b ON b.batch_pk=v.batch_pk AND b.source=v.source AND b.batch_id=v.batch_id
        WHERE b.status='succeeded'"""


def _registry(source: str, alias: str, source_expression: str) -> str:
    return (f"EXISTS (SELECT 1 FROM gold.{CUSTOMER_TABLES[source]} c WHERE c.customer_key={alias}.customer_key "
            f"AND c._source={source_expression} AND c.batch_id={alias}.batch_id)")


def _tables_present(source: str) -> str:
    """Vrai si tous les objets Gold de la source existent (tables ou vues dbt)."""
    return " AND ".join(f"to_regclass('gold.{name}') IS NOT NULL" for name in TABLES[source])


def reader_script() -> str:
    """Script idempotent : schéma ``copilot``, une vue par objet exposé, rôle ``copilot_reader``."""
    lines = [
        "-- T20 : vues du Copilot et rôle de lecture à privilèges minimaux (PostgreSQL).",
        "-- Fichier généré par app.agents.copilot.exposure.reader_script() ; un test vérifie qu'il est à jour.",
        "-- Idempotent : à rejouer après chaque modification des colonnes exposées et après la première",
        "-- publication d'une source, dont les vues sont ignorées tant que son Gold n'existe pas.",
        "-- Chaque vue ne montre que le lot publié de sa source, les clients du registre de la source et les",
        "-- colonnes autorisées ; la colonne _source ne sert qu'au filtrage interne.",
        "",
        "BEGIN;",
        "",
        "CREATE SCHEMA IF NOT EXISTS copilot;",
        "",
        "DO $$",
        "BEGIN",
        "    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'copilot_reader') THEN",
        "        -- Rôle sans connexion : le compte de COPILOT_DATABASE_URL est créé hors dépôt, par exemple",
        "        -- CREATE ROLE copilot_app LOGIN PASSWORD '<secret>' IN ROLE copilot_reader;",
        "        -- ALTER ROLE copilot_app SET default_transaction_read_only = on;  (réglage non hérité du rôle)",
        "        CREATE ROLE copilot_reader NOLOGIN;",
        "    END IF;",
        "END",
        "$$;",
        "",
        "ALTER ROLE copilot_reader SET default_transaction_read_only = on;",
        "REVOKE ALL ON SCHEMA public FROM copilot_reader;",
        "REVOKE ALL ON ALL TABLES IN SCHEMA public FROM copilot_reader;",
        "REVOKE ALL ON ALL TABLES IN SCHEMA copilot FROM copilot_reader;",
        "GRANT USAGE ON SCHEMA copilot TO copilot_reader;",
        "",
        "-- Publication en cours par source (lue par le backend pour le bloc de contexte, jamais par le SQL du LLM).",
        "CREATE OR REPLACE VIEW copilot.published_batches WITH (security_barrier) AS",
        f"    {PUBLISHED};",
        "GRANT SELECT ON copilot.published_batches TO copilot_reader;",
        "",
    ]
    for source, tables in TABLES.items():
        lines += ["DO $source$", "BEGIN", f"IF {_tables_present(source)} THEN"]
        for name, (columns, _) in tables.items():
            selected = ", ".join(f't."{column}"' for column in (*KEYS, *columns))
            registry = "" if name == CUSTOMER_TABLES[source] else f"\n      AND {_registry(source, 't', 't._source')}"
            lines += [
                f"CREATE OR REPLACE VIEW copilot.{name} WITH (security_barrier) AS",
                f"    SELECT {selected}",
                f"    FROM gold.{name} t",
                f"    JOIN ({PUBLISHED}) p ON p.source=t._source AND p.batch_id=t.batch_id",
                f"    WHERE t._source='{source}'{registry};",
                f"GRANT SELECT ON copilot.{name} TO copilot_reader;",
            ]
        lines += ["END IF;", "END", "$source$;", ""]
    model_columns = ", ".join(f'm."{column}"' for column in MODEL_COLUMNS)
    same = "m.source=p.source AND m.batch_id=p.batch_id AND m.data_origin=p.data_origin"
    dictionary_columns = ", ".join(f'd."{column}"' for column in DICTIONARY_COLUMNS)
    lines += [
        "-- registered : le client du score a une fiche dans le registre. Rempli à la publication des scores",
        "-- (app.model_metrics) ; ici, une seule fois, pour les scores publiés avant l'ajout de la colonne.",
        "DO $registered$", "BEGIN",
        "    IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='app_read'",
        f"            AND table_name='{MODEL_METRICS}' AND column_name='registered') THEN",
        f"        ALTER TABLE app_read.{MODEL_METRICS} ADD COLUMN registered boolean NOT NULL DEFAULT true;",
        "        SET LOCAL enable_nestloop = off;"]
    for source in TABLES:
        lines += [f"        IF to_regclass('gold.{CUSTOMER_TABLES[source]}') IS NOT NULL THEN",
                  f"            UPDATE app_read.{MODEL_METRICS} m SET registered=false WHERE m.source='{source}' AND NOT EXISTS (SELECT 1",
                  f"                FROM gold.{CUSTOMER_TABLES[source]} c WHERE c.customer_key=m.customer_key AND c.batch_id=m.batch_id);",
                  "        ELSE",
                  f"            UPDATE app_read.{MODEL_METRICS} SET registered=false WHERE source='{source}';",
                  "        END IF;"]
    lines += [
        "        SET LOCAL enable_nestloop = on;",
        "    END IF;", "END", "$registered$;", "",
        f"CREATE OR REPLACE VIEW copilot.{MODEL_METRICS} WITH (security_barrier) AS",
        f"    SELECT {model_columns}",
        f"    FROM app_read.{MODEL_METRICS} m",
        f"    JOIN ({PUBLISHED}) p ON p.source=m.source AND p.batch_id=m.batch_id AND p.data_origin=m.data_origin",
        "    WHERE m.registered;",
        f"GRANT SELECT ON copilot.{MODEL_METRICS} TO copilot_reader;",
        "",
        "-- Noms des indicateurs publiés et de leurs labels, lus de proche en proche dans l'index, sans parcourir les scores.",
        f"CREATE OR REPLACE VIEW copilot.{KINDS_VIEW} WITH (security_barrier) AS",
        "    WITH RECURSIVE published AS (",
        f"        {PUBLISHED}",
        "    ), kinds AS (",
        f"        SELECT p.source, p.batch_id, p.data_origin, (SELECT min(m.kind) FROM app_read.model_metrics m WHERE {same}) AS kind",
        "        FROM published p",
        "        UNION ALL",
        f"        SELECT p.source, p.batch_id, p.data_origin, (SELECT min(m.kind) FROM app_read.model_metrics m WHERE {same} AND m.kind > p.kind)",
        "        FROM kinds p WHERE p.kind IS NOT NULL",
        "    ), labels AS (",
        f"        SELECT p.*, (SELECT min(m.label) FROM app_read.model_metrics m WHERE {same} AND m.kind = p.kind) AS label",
        "        FROM kinds p WHERE p.kind IS NOT NULL",
        "        UNION ALL",
        "        SELECT p.source, p.batch_id, p.data_origin, p.kind,",
        f"               (SELECT min(m.label) FROM app_read.model_metrics m WHERE {same} AND m.kind = p.kind AND m.label > p.label)",
        "        FROM labels p WHERE p.label IS NOT NULL",
        "    ) SELECT source, kind, label FROM labels;",
        f"GRANT SELECT ON copilot.{KINDS_VIEW} TO copilot_reader;",
        "",
        f"CREATE OR REPLACE VIEW copilot.{DICTIONARY} WITH (security_barrier) AS",
        f"    SELECT {dictionary_columns} FROM gold.gold_indicator_dictionary d;",
        f"GRANT SELECT ON copilot.{DICTIONARY} TO copilot_reader;",
        "",
        "COMMIT;",
        "",
    ]
    return "\n".join(lines)
