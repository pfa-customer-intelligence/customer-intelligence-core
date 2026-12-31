"""Questions simples : le code construit la requête, sans le LLM (T34).

Une question est « simple » quand **tous** ses mots sont compris : une mesure (moyenne, médiane, maximum,
minimum, nombre, taux), un seul indicateur, au plus un seuil et une répartition. Un seul mot inconnu, une
période, une négation ou deux mesures, et la question suit le chemin habituel avec le LLM : rien n'est deviné.

La requête construite passe les mêmes contrôles que celle du LLM (``check_sql`` puis ``check_meaning``).
"""

import re
from dataclasses import dataclass

from app.agents.copilot.exposure import MODEL_METRICS, Exposure, date_column
from app.agents.copilot.semantics import (CATEGORICAL, DEFINITION, HORIZON, LISTED, Requirement, _expected_labels, mentions_period,
                                          requested_scores)
from app.agents.copilot.text import MENTIONS, cell_text
from app.agents.retention.text import plain

MAX_COMMENT_ROWS = 12

# Répartitions reconnues, de la plus précise à la plus courte : attribut du client ou segment publié.
GROUPS = (
    (r"(?:segments? )?(?:de )?risques? ?(?:/|et|x) ?valeurs?", "risk_value_segment"),
    (r"segments?(?: comportementa(?:l|ux))?", "segment"),
    (r"(?:types? de |types? d')?contrats?", "contract"),
    (r"(?:moyens?|modes?|types?) de paiement", "payment_method"),
    (r"types? d'internet|types? de connexion(?: internet)?", "internet_type"),
    (r"offres?(?: commerciales?)?", "offer"),
    (r"cana(?:l|ux)(?: d'inscription)?", "registered_via"),
)
SPLIT = r"(?:(?:la )?repartition (?:des (?:clients|abonnes|membres) )?)?(?:par|selon(?: le| la)?|(?:dans|pour|de) chaque)"
# « par carte bancaire ou par un autre moyen de paiement » couvre tous les moyens : aucun filtre.
ANY_PAYMENT = re.compile(r"\bpaient par [a-z ]+? ou par un autre moyen de paiement\b")

THRESHOLD = re.compile(
    r"(?P<word>superieure?s?|inferieure?s?|plus de|moins de|au moins|au plus|au[- ]?dessus de|(?:au|en)[- ]?dessous de)"
    r"(?P<equal> ou egale?s?)?(?: a)? (?P<number>\d+(?:[.,]\d+)?) ?(?P<unit>%|pour ?cent|mois)?(?![\w.,%])")
MEASURE_WORDS = {
    "avg": r"\bmoyen(?:ne)?s?\b", "median": r"\bmedianes?\b|\bmedians?\b", "max": r"\bmaxim(?:um|ale?s?|aux)\b|\bla plus (?:elevee|haute|grande)\b",
    "min": r"\bminim(?:um|ale?s?|aux)\b|\bla plus (?:basse|faible|petite)\b", "count": r"\bcombien\b|\bnombre(?: total)?\b|\brepartition\b",
    "rate": r"\btaux\b",
}
LEFT = r"(?:de |d')?(?:churn|departs?|resiliation|attrition)"
LEVELS = r"(?:forte?s?|elevee?s?|hauts?|hautes?|faibles?|basse?s?)"
# Noms de l'indicateur, retirés une fois la mesure, le seuil et la répartition lus.
SCORES = {
    "churn_probability": rf"(?:probabilites?|scores?|risques?) {LEFT}(?: (?:predite?s?|estimee?s?|prevue?s?))?(?: par le modele)?",
    "survival": r"\bsurvie\b(?: estimee)?|probabilites? de rester (?:clients?|abonnes?)",
    "revenue_clv": r"\bclv\b|\bvaleurs? clients?\b|\bvaleurs? (?:a )?vie(?: clients?)?\b",
    "risk_value_segment": rf"\brisques? {LEVELS}|{LEVELS} risques?|\bvaleurs? {LEVELS}|{LEVELS} valeurs?|segments? risques? ?(?:/|et) ?valeurs?",
    "segment": r"\bsegments?(?: comportementa(?:l|ux))?\b",
}
# Données observées : colonne et mots exacts.
OBSERVED = (
    ("churn", rf"\bchurn(?: observe)?\b|\bresiliation(?: observee)?\b|\battrition\b"),
    ("monthly_charge", r"\b(?:charges?|montants?|frais|factures?) mensuel(?:le)?s?(?: facturee?s?)?\b"),
    ("tenure_in_months", r"\banciennete\b"),
)
LEFT_CUSTOMERS = re.compile(r"\b(?:ont|sont) (?:quitte(?: l'operateur| le service)?|resilie|churne|partis?)\b")
FILLER = {"quel", "quelle", "quels", "quelles", "est", "sont", "le", "la", "les", "l", "un", "une", "des", "de", "du", "d", "a", "au",
          "chez", "pour", "dans", "ont", "avec", "et", "client", "clients", "abonne", "abonnes", "membre", "membres", "compare", "donne",
          "affiche", "moi"}
CHURN_COLUMNS = ("churn", "is_churn")


@dataclass(frozen=True)
class Plan:
    """Question entièrement comprise ; ``column`` vaut pour une donnée observée, ``requirement`` pour un score."""

    measure: str
    requirement: Requirement
    column: str | None = None
    group: str | None = None
    operator: str | None = None
    number: float | None = None
    departed: bool = False


def _take(pattern, text: str) -> tuple[bool, str]:
    found = re.search(pattern, text) is not None
    return found, re.sub(r"\s+", " ", re.sub(pattern, " ", text)) if found else text


def _operator(match: re.Match) -> str:
    word, equal = match["word"], bool(match["equal"])
    if word in ("au moins", "au plus"):
        return ">=" if word == "au moins" else "<="
    above = word.startswith(("superieur", "plus")) or "dessus" in word
    return (">" if above else "<") + ("=" if equal else "")


def parse(question: str, source: str) -> Plan | None:
    """Plan de la requête, ou ``None`` au premier mot non compris."""
    if mentions_period(question):
        return None
    text = re.sub(r"\s+", " ", plain(question).replace("’", "'").replace(" ", " ")).strip()
    if DEFINITION.search(text) or LISTED.search(text):  # « quel client » attend un client, pas une valeur
        return None
    requirement = requested_scores(question)
    _, rest = _take(MENTIONS[source], text)
    group = None
    every, rest = _take(ANY_PAYMENT, rest)
    for pattern, name in GROUPS:
        found, rest = _take(rf"\b{SPLIT} (?:{pattern})(?![\w'])", rest)
        if found and group is not None:
            return None
        group = name if found else group
        if found and "repartition" in text:
            rest += " repartition"
    if every and group != "payment_method":
        return None
    thresholds = list(THRESHOLD.finditer(rest))
    if len(thresholds) > 1:
        return None
    threshold = thresholds[0] if thresholds else None
    if threshold:
        rest = rest[:threshold.start()] + " " + rest[threshold.end():]
    measures = set()
    for name, pattern in MEASURE_WORDS.items():
        found, rest = _take(pattern, rest)
        measures |= {name} if found else set()
    if len(measures) != 1:
        return None
    measure = measures.pop()
    column, departed = None, False
    kinds = requirement.kinds
    if requirement.groups:
        by_segment = group in CATEGORICAL
        if by_segment and set(kinds) != {group}:
            return None  # un score par segment croise deux scores : laissé au LLM
        survival = all(kind.startswith("survival") for kind in kinds)
        if survival:
            rest = HORIZON.sub(" ", rest)
        elif len(requirement.groups) != 1:
            return None
        name = "survival" if survival else kinds[0]
        if name not in SCORES:
            return None
        if not by_segment:
            count = 0
            while (taken := _take(SCORES[name], rest))[0]:
                rest, count = taken[1], count + 1
                if count > 3:
                    return None
            if not count:
                return None
        if name in CATEGORICAL:
            if measure != "count" or threshold or not (by_segment or name == "risk_value_segment"):
                return None
        elif measure == "rate" or (measure == "count" and threshold is None):
            return None
    else:
        departed, rest = _take(LEFT_CUSTOMERS, rest)
        named = [name for name, pattern in OBSERVED if re.search(pattern, rest)]
        if len(named) + departed > 1 or group in CATEGORICAL:
            return None
        if named:
            column = named[0]
            rest = _take(dict(OBSERVED)[column], rest)[1]
        churn = column == "churn"
        if churn != (measure == "rate") or (measure not in ("count", "rate") and column is None) or (departed and measure != "count"):
            return None
        if measure == "count" and bool(column) != bool(threshold):
            return None
        if not (column or departed or group):
            return None
    number = None
    if threshold:
        if measure != "count":
            return None
        number, percent = float(threshold["number"].replace(",", ".")), threshold["unit"] not in (None, "mois")
        ratio = bool(kinds) and kinds[0] != "revenue_clv"
        if (threshold["unit"] == "mois") != (column == "tenure_in_months") or (percent and not ratio):
            return None
        number = number / 100 if percent else number
        if ratio and not 0 <= number <= 1:
            return None
    if len(kinds) > 1 and (group or threshold):
        return None
    if set(re.findall(r"[^\W_]+", rest)) - FILLER or re.search(r"[^\w\s,.;:?!'’()-]", rest):
        return None
    return Plan(measure, requirement, column, group, _operator(threshold) if threshold else None, number, departed)


def _table(exposure: Exposure, column: str) -> str | None:
    """Objet non daté (une ligne par client) qui porte la colonne ; un objet daté compterait des événements."""
    return next((name for name in sorted(exposure.columns) if name != MODEL_METRICS and date_column(name) is None
                 and column in exposure.column_names(name)), None)


def build(question: str, plan: Plan, exposure: Exposure) -> str | None:
    """SQL du plan pour les colonnes réellement publiées, ou ``None``."""
    score, group = bool(plan.requirement.groups), plan.group
    attribute = group if group and group not in CATEGORICAL else None
    selected, where, order = [], [], []
    if score:
        kinds = [kind for kind in plan.requirement.kinds if kind in exposure.kinds]
        if not kinds or MODEL_METRICS not in exposure.columns:
            return None
        source, value = f"{MODEL_METRICS} m", "m.value"
        where.append(f"m.kind = '{kinds[0]}'" if len(kinds) == 1 else f"m.kind IN ({', '.join(repr(kind) for kind in kinds)})")
        if attribute:
            table = _table(exposure, attribute)
            if table is None:
                return None
            source += f" JOIN {table} g ON m.customer_key = g.customer_key"
            order.append(f"g.{attribute}")
        elif group:
            order.append("m.label")
        elif len(kinds) > 1:
            order.append("m.kind")
        if kinds[0] == "risk_value_segment" and not group:
            published = exposure.kinds[kinds[0]]
            labels = _expected_labels(plain(question), published)
            if not labels or labels == published:
                return None
            where.append(f"m.label IN ({', '.join(repr(label) for label in labels)})")
        counted = "count(*)" if kinds[0] in CATEGORICAL else "count(m.value)"
    else:
        column = plan.column
        if column == "churn" or plan.departed:
            column = next((name for name in CHURN_COLUMNS if _table(exposure, name)), None)
        table = _table(exposure, column or attribute or "")
        if table is None or column is None and (plan.departed or plan.column):
            return None
        if attribute and attribute not in exposure.column_names(table):
            return None
        source, value, counted = f"{table} g", f"g.{column}", "count(*)"  # une ligne par client
        if attribute:
            order.append(f"g.{attribute}")
        if plan.departed:
            where.append(f"{value} = 1")
    if plan.operator:
        where.append(f"{value} {plan.operator} {plan.number:g}" if plan.number < 1e5 else f"{value} {plan.operator} {plan.number:.0f}")
    measure = {"avg": f"avg({value}) AS moyenne", "rate": f"avg({value}) AS taux", "max": f"max({value}) AS maximum",
               "min": f"min({value}) AS minimum", "count": f"{counted} AS clients",
               "median": f"percentile_cont(0.5) WITHIN GROUP (ORDER BY {value}) AS mediane"}[plan.measure]
    selected = [*order, measure]
    return (f"SELECT {', '.join(selected)} FROM {source}" + (f" WHERE {' AND '.join(where)}" if where else "")
            + (f" GROUP BY {order[0]} ORDER BY {order[0]}" if order else ""))


def comment(columns: list[str], rows: list[list]) -> str | None:
    """Phrase écrite par le code : les valeurs du tableau, sans interprétation."""
    if len(rows) > MAX_COMMENT_ROWS:
        return None
    written = [[("non disponible" if value is None else str(cell_text(value))) for value in row] for row in rows]
    name = {"mediane": "Médiane"}.get(columns[-1], columns[-1].capitalize())
    if len(columns) == 1:
        return f"{name} : {written[0][0]}."
    return f"{name} : " + " ; ".join(f"{' / '.join(row[:-1])} = {row[-1]}" for row in written) + "."
