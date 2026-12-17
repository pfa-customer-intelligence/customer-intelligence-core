"""Contrats d'entrée et de sortie du modèle de défaut AmEx (T14).

Trois entrées, séparées et versionnées :

- **relevés** : ``statements.parquet`` de T03 (ou ``gold_amex_statements``), une ligne par
  relevé mensuel : ``source``, ``customer_ID``, ``S_2`` (date), les variables anonymisées
  ``B_*``, ``D_*``, ``P_*``, ``R_*``, ``S_*``.
- **labels** : ``labels.parquet`` de T03 (ou ``gold_amex_labels``), une ligne par client :
  ``source``, ``customer_ID``, ``target`` (1 = défaut de paiement 120 jours après le dernier
  relevé). Le label est rattaché au **dernier** relevé de la cohorte, pas au relevé courant.
- **manifeste** : ``manifest.json`` de T03 ; empreintes, lignes, colonnes et prévalence.

La clé client est ``amex:<identifiant>``. La jointure entre relevés et labels est
**strictement AmEx** : ``source = 'amex'`` des deux côtés, ``customer_ID`` de part et
d'autre, et aucun identifiant d'une autre source n'entre dans les variables.

Le contrat de sortie des variables est ``amex_statements_v0`` (``features.py``) : une ligne
par client et par date de référence, le dernier relevé connu au plus tard à cette date,
le nombre de relevés et trois variables ``p_2_last``, ``b_1_last``, ``d_39_last``. Le
contrat du jeu d'entraînement (``dataset.py``) ajoute les 179 autres variables du dernier
relevé, le label et le motif des lignes sans score.
"""

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

#: Version du contrat des variables produites par ``features.py``.
FEATURE_VERSION = "amex_statements_v0"
#: Version du contrat du jeu d'entraînement et des scores (``dataset.py``).
DATASET_VERSION = "amex_default_dataset_v1"
#: Version de la décision (seuil), distincte de la version du modèle.
DECISION_VERSION = "amex_default_decision_v1"
SOURCE = "amex"
ID_COLUMN = "customer_ID"
DATE_COLUMN = "S_2"
LABEL_COLUMN = "target"
KEY_PREFIX = "amex:"
#: Colonnes du relevé qui ne sont pas des variables du modèle.
NON_FEATURE_COLUMNS = {"source", "is_synthetic", ID_COLUMN, DATE_COLUMN, "customer_key"}
#: Familles anonymisées du relevé (préfixe de T03).
FAMILIES = ("B", "D", "P", "R", "S")
#: Seuil de manquants au-delà duquel une variable est documentée comme « presque vide »
#: (dictionnaire T03 : 13 colonnes à plus de 95 % de NULL). Elles restent des variables :
#: aucune colonne n'est supprimée.
NEARLY_EMPTY_THRESHOLD = 0.95
#: Origine imposée par la source T03 : données observées, non synthétiques.
DATA_ORIGIN = "observed"
#: Motifs de ligne sans score, par ordre de priorité (``eligibility_reason``).
ELIGIBILITY_REASONS = ("no_statement", "future_statement_only", "no_label", "no_features")


def file_digest(path):
    """SHA-256 d'un fichier, lu par blocs."""
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def output_outside_repo(path):
    """Refuse toute écriture de donnée ou de modèle dans le dépôt public."""
    resolved = path.resolve()
    if resolved.is_relative_to(Path(__file__).resolve().parents[2]):
        raise ValueError("Les données et artefacts AmEx restent hors du dépôt.")
    return resolved


@dataclass
class Manifest:
    """Résumé du manifeste T03 contrôlé avant lecture des Parquet."""

    source_sha256: dict = field(default_factory=dict)
    lines: dict = field(default_factory=dict)
    prevalence: float | None = None
    commit: str | None = None
    date_execution: str | None = None
    path: str | None = None


def check_manifest(manifest_path, statements_path, labels_path):
    """Contrôle ``manifest.json`` de T03 : empreintes, lignes et prévalence si présentes.

    Le manifeste n'est pas réécrit. Les champs absents (selon la version du manifeste)
    ne sont pas inventés ; les empreintes et lignes présentes doivent correspondre aux
    fichiers lus.
    """
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    summary = Manifest(path=str(manifest_path), date_execution=manifest.get("date_execution"),
                       commit=(manifest.get("git") or {}).get("commit_head"))
    outputs = {item["fichier"]: item for item in manifest.get("sorties", [])}
    for name, path in (("statements.parquet", statements_path), ("labels.parquet", labels_path)):
        item = outputs.get(name)
        if item is None:
            continue
        digest = file_digest(path)
        if item.get("sha256") and item["sha256"] != digest:
            raise ValueError(f"Empreinte de {name} différente du manifeste T03.")
        if item.get("lignes") is not None:
            summary.lines[name] = int(item["lignes"])
        summary.source_sha256[name] = digest
    if manifest.get("prevalence_target") is not None:
        summary.prevalence = float(manifest["prevalence_target"])
    return summary


def check_columns(columns, expected, table):
    """Vérifie qu'un schéma porte exactement les colonnes attendues."""
    missing = [name for name in expected if name not in columns]
    if missing:
        raise ValueError(f"{table} : colonnes manquantes {missing}.")
    return columns


def validate_labels(frame):
    """Contrôle les labels : clés uniques, source AmEx, cible 0/1 sans valeur nulle."""
    required = {"source", "customer_ID", "target"}
    missing = required - set(frame.columns)
    if missing:
        raise ValueError(f"labels : colonnes manquantes {sorted(missing)}.")
    if frame.empty:
        raise ValueError("labels : fichier vide.")
    if not frame["source"].eq(SOURCE).all():
        raise ValueError("labels : source différente de 'amex'.")
    ids = frame["customer_ID"]
    if ids.isna().any() or not ids.map(lambda value: isinstance(value, str) and value.strip()).all():
        raise ValueError("labels : customer_ID manquant ou vide.")
    if ids.isna().any() or not frame["target"].isin([0, 1]).all():
        raise ValueError("labels : target hors {0, 1} ou manquant.")
    if ids.duplicated().any():
        raise ValueError("labels : plusieurs lignes pour un même client.")
    return frame


def customer_key(identifier):
    """Clé client ``amex:<identifiant>``."""
    return KEY_PREFIX + identifier


def from_customer_key(key):
    """Identifiant AmEx d'une clé ``amex:<identifiant>`` ; refuse toute autre source."""
    if not isinstance(key, str) or not key.startswith(KEY_PREFIX) or not key[len(KEY_PREFIX):].strip():
        raise ValueError(f"Clé AmEx invalide : {key!r}.")
    return key[len(KEY_PREFIX):]
