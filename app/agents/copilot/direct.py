"""Questions simples : le code construit la requête, sans le LLM (T34).

Une question est « simple » quand **tous** ses mots sont compris : une mesure (moyenne, médiane, maximum,
minimum, nombre, taux), un seul indicateur, au plus un seuil et une répartition. Un seul mot inconnu, une
période, une négation ou deux mesures, et la question suit le chemin habituel avec le LLM : rien n'est deviné.

La requête construite passe les mêmes contrôles que celle du LLM (``check_sql`` puis ``check_meaning``).
"""

import re
from dataclasses import dataclass, replace

from app.agents.copilot.exposure import KEYS, MODEL_METRICS, Exposure, customer_table, date_column
from app.agents.copilot.semantics import (ACTIVITY, CATEGORICAL, DEFINITION, HORIZON, LISTED, Requirement, _expected_labels,
                                          mentions_period, requested_scores)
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

# --- Banque et AmEx (T36) : vocabulaire propre, sans effet sur Telco ni KKBox ------------------------
# Lignes datées que l'on sait compter : nom dans le résultat, mots, table. Ce ne sont pas des clients.
EVENTS = {"amex": ("releves", r"\breleves?\b", "gold_amex_statements"),
          "bank": ("operations", r"\b(?:operations?|transactions?)\b", "gold_bank_transactions")}
CUSTOMER = r"\bclients?\b"
NEAR_EVENT = re.compile(r"\b(?:des|les|nos|aux) clients?\b")  # « opérations des clients » : toutes les opérations
MONTHLY = r"\b(?:par|(?:pour |a )?chaque|tous les) mois\b|\bmois (?:par|apres) mois\b|\bau fil des mois\b"
DEFAULT = r"(?:defauts?|impayes?|defaillances?|defaillants?)(?: de paiements?)?(?: a 120 jours)?"
DEFAULT_SCORE = (rf"\b(?:probabilites?|scores?|risques?)(?: (?:de |d'|des )?{DEFAULT})?(?: (?:predite?s?|estimee?s?|prevue?s?|calculee?s?))?"
                 r"(?: (?:par le|du) modele)?\b")
AMEX_CHURN = re.compile(r"churn|resili|desabonn|attrition|\bdeparts?\b|\b(?:ont|a|sont|est) (?:quitte|partis?)\b")
SHARE = r"\btaux\b|\bpourcentages?\b|\bproportions?\b|\bparts?\b"
# Tournures ramenées à un mot déjà connu, avant la lecture. « Compte » n'est repris que comme verbe.
REWORDED = (
    (r"^(?:compte|comptez|denombre|denombrez)(?:[- ]moi)? (?:le nombre (?:total )?(?:de |d')|tous les |toutes les |les )", "nombre de "),
    (r"\b(clients|operations|transactions|releves|banque|amex|express|on) (?:comptent|compte|recense|denombre)\b", r"\1"),
    (r"\bcompte-t-(?:on|elle|il)\b", " "),
    (r"\b(?:se |sont )?reparti(?:ssent|s|es)\b", "repartition"), (r"\bselon (?:leur|leurs|le|les|la) ", "selon "),
    (r"\b(?:sont |est )?(?:consideree?s?|classee?s?|jugee?s?) comme\b", " "), (r"\brangee?s? dans\b", " "),
    (r"\bvolume (?:total )?(?:de |d'|des )(?=(?:operations|transactions|releves)\b.*\ben nombre\b)", "nombre de "),
    (r"\breleves mensuels\b", "releves"), (r"\btoutes periodes confondues\b|\b(?:sur )?toute la periode\b", " "),
    (r"\b(?:titulaires?|porteurs?|detenteurs?) (?:de la |de |d'une |des )?cartes?\b", "clients"),
    (r"\bclients (?:de la |de )?cartes?\b", "clients"),
    (r"\bdepass(?:e|ent|ant) (?:le seuil de |les )?", "superieur a "),
    (r"\bsous (?:le seuil de |la barre des |les )?(?=\d)", "inferieur a "),
    (r"\b(superieure?s?|inferieure?s?)( ou egale?s?)? (?:au seuil de|aux) ", r"\1\2 a "),
    (r"\b(dessus|dessous) (?:du seuil de|de la barre des|des) ", r"\1 de "),
    (r"\b(?:le|la) plus (?:eleve|haut|grand|fort)e?\b", "maximum"), (r"\b(?:le|la) plus (?:bas(?:se)?|faible|petite?)\b", "minimum"),
)
# Mots sans effet sur le résultat. « et » n'y est pas : il annonce une deuxième demande.
NEUTRAL = (FILLER - {"et", "compare"}) | {
    "en", "y", "t", "il", "on", "elle", "nous", "avons", "total", "totale", "tout", "tous", "toutes", "base", "portefeuille", "donnees",
    "existe", "existent", "donnez", "indique", "indiquez", "dis", "combien", "comment", "nos", "notre", "sur", "parmi", "s", "vous", "plait",
    "stp", "svp", "qui", "ayant", "eu", "fait", "font", "faites", "effectue", "effectues", "effectuee", "effectuees", "enregistre",
    "enregistres", "enregistree", "enregistrees", "realisees", "observe", "observes", "observee", "observees", "constate", "constates",
    "reellement", "situation", "distincts", "differents", "c", "ce", "aupres", "presente", "presentent",
    "montre", "montrez", "voir", "je", "j", "voudrais", "veux", "souhaite", "aimerais", "connaitre", "savoir", "peux", "pouvez", "tu", "me",
    "dont", "ete", "possede", "ensemble", "strictement", "trouvent", "trouve", "chacun", "obtenir", "leur", "leurs", "evolue", "evoluent",
    "evolution"}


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
    # Banque et AmEx : table lue (hors score), nom du comptage, niveau d'activité, découpage par mois.
    table: str | None = None
    counted: str = "clients"
    label: str | None = None
    monthly: bool = False


def _take(pattern, text: str) -> tuple[bool, str]:
    found = re.search(pattern, text) is not None
    return found, re.sub(r"\s+", " ", re.sub(pattern, " ", text)) if found else text


def _operator(match: re.Match) -> str:
    word, equal = match["word"], bool(match["equal"])
    if word in ("au moins", "au plus"):
        return ">=" if word == "au moins" else "<="
    above = word.startswith(("superieur", "plus")) or "dessus" in word
    return (">" if above else "<") + ("=" if equal else "")


def asks_amex_churn(question: str, focused: str) -> bool:
    """Un churn est demandé à AmEx, qui n'en a pas : cela s'explique, sans jamais répondre par le défaut de paiement.

    ``focused`` est la partie de la question propre à AmEx ; réduite au nom de la source (« churn de Telco et d'AmEx »),
    elle reprend la demande de la question entière."""
    words = set(re.findall(r"[^\W_]+", MENTIONS["amex"].sub(" ", plain(focused)))) - FILLER
    return AMEX_CHURN.search(plain(focused if words else question)) is not None


def _parse_amex_bank(question: str, source: str) -> Plan | None:
    """Plan d'une question simple sur AmEx ou la banque : un seul sujet (clients, défaut, score, segment ou lignes datées)."""
    text = re.sub(r"\s+", " ", plain(question).replace("’", "'").replace("\u00a0", " ").replace("\u202f", " ")).strip(" .?!")
    if mentions_period(question) or DEFINITION.search(text) or LISTED.search(text) or AMEX_CHURN.search(text):
        return None
    for pattern, known in REWORDED:
        text = re.sub(pattern, known, text)
    rest = re.sub(r"\s+", " ", re.sub(rf"(?:{MENTIONS[source].pattern})s?\b", " ", text))
    label, split, score, default = None, False, False, False
    if source == "bank":
        for name, pattern in ACTIVITY.items():
            found, rest = _take(pattern, rest)
            if found and label:
                return None
            label = name if found else label
        split, rest = _take(rf"\b{SPLIT} segments?(?: d'activite)?\b", rest)
        if label:
            rest = _take(r"\bsegment\b", rest)[1]
    monthly, rest = _take(MONTHLY, rest)
    if "repartition" in text:
        if not (split or monthly):
            return None
        rest += " repartition"
    counted, event, table = EVENTS[source]
    dated, without = _take(event, rest)
    if dated:
        # « Combien de clients ont des opérations ? » compte des clients : seul le premier sujet nommé est compté.
        if re.search(CUSTOMER, without) and (not NEAR_EVENT.search(rest) or re.search(event, rest).start() > re.search(CUSTOMER, rest).start()):
            return None
        rest = without
    thresholds = list(THRESHOLD.finditer(rest))
    if len(thresholds) > 1:
        return None
    threshold = thresholds[0] if thresholds else None
    if threshold:
        rest = rest[:threshold.start()] + " " + rest[threshold.end():]
    measures = set()
    for name, pattern in {**MEASURE_WORDS, "rate": SHARE}.items():
        found, rest = _take(pattern, rest)
        measures |= {name} if found else set()
    if len(measures) != 1:
        return None
    measure = measures.pop()
    if source == "amex":
        score, rest = _take(DEFAULT_SCORE, rest)
        default, rest = _take(rf"\b{DEFAULT}\b", rest)
    if set(re.findall(r"[^\W_]+", rest)) - NEUTRAL or re.search(r"[^\w\s,.;:?!'’()-]", rest):
        return None
    customers = re.search(CUSTOMER, rest) is not None
    if re.search(r"\bevolu", text) and not monthly:
        return None  # une évolution sans durée n'est pas un total
    if sum((dated, score, default, split, label is not None)) > 1 or (monthly and not dated) or bool(threshold) != (score and measure == "count"):
        return None
    registry = customer_table(source)
    if dated:
        return Plan(measure, Requirement(), table=table, counted=counted, monthly=monthly) if measure == "count" else None
    if score:
        if measure == "count":
            number = float(threshold["number"].replace(",", ".")) / (100 if threshold["unit"] not in (None, "mois") else 1)
            if not customers or threshold["unit"] == "mois" or not 0 <= number <= 1:
                return None
            return Plan(measure, Requirement((("default_probability",),)), operator=_operator(threshold), number=number)
        if measure == "rate" or measure in ("max", "min") and re.search(r"\bclient\b", rest):
            return None  # « le client au risque le plus élevé » attend un client, pas une valeur
        return Plan(measure, Requirement((("default_probability",),)))
    if split or label:
        return Plan(measure, Requirement((("segment",),)), group="segment" if split else None, label=label) if measure == "count" else None
    if default:
        return Plan(measure, Requirement(), column="target", table=registry) if measure in ("count", "rate") else None
    return Plan(measure, Requirement(), table=registry) if customers and measure == "count" else None


def focus(exposure: Exposure, plan: Plan) -> Exposure:
    """Objets utiles au plan : un comptage ne laisse voir que la table qu'il compte, avec sa date et la colonne lue.
    Sans effet sur un plan sans ``table``."""
    if plan.table is None:
        return exposure
    useful = {*KEYS, plan.column, date_column(plan.table)}
    return replace(exposure, columns={name: [item for item in items if item[0] in useful]
                                      for name, items in exposure.columns.items() if name == plan.table})


def _build_table(plan: Plan, exposure: Exposure) -> str | None:
    """Comptage ou taux sur une table nommée par le plan, sans jointure."""
    dated = date_column(plan.table)
    needed = {*KEYS, *([plan.column] if plan.column else []), *([dated] if plan.monthly else [])}
    if plan.table not in exposure.columns or not needed <= exposure.column_names(plan.table):
        return None
    if plan.monthly:
        return (f"SELECT CAST(date_trunc('month', g.{dated}) AS date) AS mois, count(*) AS {plan.counted} FROM {plan.table} g "
                "GROUP BY mois ORDER BY mois")
    if plan.measure == "rate":
        return f"SELECT avg(g.{plan.column}) AS taux FROM {plan.table} g"
    return f"SELECT count(*) AS {plan.counted} FROM {plan.table} g" + (f" WHERE g.{plan.column} = 1" if plan.column else "")


def parse(question: str, source: str) -> Plan | None:
    """Plan de la requête, ou ``None`` au premier mot non compris."""
    if source in EVENTS:
        return _parse_amex_bank(question, source)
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
    if plan.table:
        return _build_table(plan, exposure)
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
        if plan.label:
            if plan.label not in exposure.kinds[kinds[0]]:
                return None
            where.append(f"m.label = '{plan.label}'")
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
    name = {"mediane": "Médiane", "operations": "Opérations", "releves": "Relevés"}.get(columns[-1], columns[-1].capitalize())
    if len(columns) == 1:
        return f"{name} : {written[0][0]}."
    return f"{name} : " + " ; ".join(f"{' / '.join(row[:-1])} = {row[-1]}" for row in written) + "."
