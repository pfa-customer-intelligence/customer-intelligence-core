"""Accord entre la question et le SQL proposé (A28-11) : le code, pas le LLM, décide de l'indicateur à lire.

``check_sql`` garantit une lecture sûre ; ce module vérifie qu'elle répond à la question posée :

- un **score** (probabilité de churn, survie, CLV, segment, défaut) impose ``model_metrics`` et son ``kind`` ;
  un churn **observé** se lit dans la table Gold ;
- la mesure, le regroupement, les seuils et les filtres viennent de la question, aucun n'est inventé ;
- un client sans score n'est pas compté comme s'il en avait un.

Le contrôle est lexical et prudent : dans le doute la requête est refusée, le motif repart au LLM et,
après les tentatives, la section échoue. Un échec déclaré vaut mieux qu'une réponse fausse.
"""

import re
from dataclasses import dataclass

from sqlglot import exp

from app.agents.copilot.exposure import DICTIONARY, KEYS, MODEL_METRICS, Exposure, customer_table, date_column
from app.agents.copilot.sqlcheck import CheckedSql, SqlRejected
from app.agents.retention.text import plain

SURVIVAL = {3: "survival_3m", 6: "survival_6m", 12: "survival_12m"}
CATEGORICAL = ("segment", "risk_value_segment")
#: Sens de chaque ``kind``, transmis au LLM.
KINDS = {
    "churn_probability": "probabilité de churn estimée par le modèle : value entre 0 et 1",
    "default_probability": "probabilité de défaut estimée par le modèle : value entre 0 et 1",
    "survival_3m": "probabilité de rester client 3 mois : value entre 0 et 1",
    "survival_6m": "probabilité de rester client 6 mois : value entre 0 et 1",
    "survival_12m": "probabilité de rester client 12 mois : value entre 0 et 1",
    "revenue_clv": "CLV, revenu attendu du client : value",
    "margin_clv": "CLV de marge : value",
    "monthly_revenue": "revenu mensuel : value",
    "segment": "segment du client : label",
    "risk_value_segment": "segment risque / valeur du client : label",
}

ESTIMATED = r"probabilit|\bscores?\b|\brisques?\b|\bpredi|\bestim|\bprevu|\bprevision|\bmodele"
DEPARTURE = r"churn|\bdeparts?\b|resili|desabonn|attrition|\bpartir\b|\bquitte(?:r|s|es?)?\b|\bpartis?\b|\bparties?\b"
RISK_VALUE = re.compile(r"risques?\b.{0,30}\bvaleur|\bvaleur\b.{0,30}\brisque|risk_value")
SURVIVAL_WORDS = re.compile(r"\bsurvi[ev]|\brest(er|ent|e)\b.{0,12}\b(client|abonne)")
CLV_WORDS = re.compile(r"\bclv\b|\bvaleurs?\s+(a\s+)?vie\b|\bvaleurs?\s+(d[eu]s?\s+|d'un\s+)?clients?\b|lifetime")
AMOUNT = r"(?:\d+|un|trois|six|neuf|douze)"
HORIZON = re.compile(rf"\b({AMOUNT}(?:\s*(?:,|et|ou|/|puis)\s*{AMOUNT})*)\s*(mois|ans?)\b")
NUMBER_WORDS = {"un": 1, "trois": 3, "six": 6, "neuf": 9, "douze": 12}
DEFINITION = re.compile(r"\bdefini|\bsignifi|\bindicateurs?\b|\bdictionnaire")
PERIOD = re.compile(r"\b(19|20)\d{2}\b|\b(janvier|fevrier|mars|avril|mai|juin|juillet|aout|septembre|octobre|novembre|decembre)\b"
                    r"|\b\d{1,2}/\d{1,2}\b|\btrimestre\b|\bsemestre\b")

MEASURES = {
    "avg": re.compile(r"\bmoyen(?!s? de paiement)"), "median": re.compile(r"\bmedian"), "count": re.compile(r"\bcombien\b|\bnombre\b|\beffectif|\bcompt(e|er|age)\b"),
    "sum": re.compile(r"\bsomme\b|\bcumul|\bmontant total\b|\btotale?\b.{0,8}\b(clv|revenu|montant)|\b(clv|revenus?|montants?)\s+tota"),
    "rate": re.compile(r"\btaux\b|\bparts?\b|pourcentage|proportion"),
    "max": re.compile(r"\bmaxim|\bplus (haut|eleve|grand|fort)"), "min": re.compile(r"\bminim|\bplus (bas|faible|petit)"),
}
GROUPED = re.compile(r"\bpar\b(?!\s+(client|membre|abonne|personne|rapport|(le|un|ce)\s+modele))|\bselon\b|\bchaque\b|\brepartition"
                     r"|\breparti|\bventil|\ben fonction\b|\bdistribution|\bquels?\s+(type|contrat|moyen|mode|segment|canal|mois)"
                     r"|\bquelles?\s+(offre|categorie|classe)")
SUPERIOR, INFERIOR = re.compile(r"superieur|\bplus d[e']|\bau moins\b|au-?\s?dessus|\bdepass|>"), re.compile(
    r"inferieur|\bmoins d[e']|\bau plus\b|au-?\s?dessous|en dessous|<")
INCLUSIVE = re.compile(r"\bou egal|\bau moins\b|\bau plus\b|>=|<=")
RANKED = re.compile(r"\bpremiers?\b|\bpremieres?\b|\bderniers?\b|\btop\b|\bplus\b|\bmoins\b|maxim|minim")
LISTED = re.compile(r"\bliste|\blister|\bquels? clients?\b|\bquels sont les clients\b|\bpar (client|membre|abonne)\b")
LEVEL = r"(fort|elev|haut|gros)\w*"
LOW = r"(faible|bas|petit)\w*"
FIGURE = re.compile(r"(?<![\w.,])(\d+(?:[.,]\d+)?)\s*(%|pour ?cent)?")

#: Mots qui désignent une colonne. Une colonne absente est reconnue par les mots de son propre nom.
CONCEPTS = {
    "contract": r"\bcontrats?\b", "payment_method": r"\bpaiement|\bpayer\b", "internet_type": r"\binternet\b|\bfibre\b|\bdsl\b",
    "offer": r"\boffres?\b", "monthly_charge": r"\b(frais|charges?|factures?|montants?|prix|tarifs?)\s+(\w+\s+)?(mensuel|moyen)|mensualite",
    "tenure_in_months": r"anciennete", "senior_citizen": r"\bseniors?\b|\bages?es?\b", "satisfaction_score": r"satisfaction",
    "number_of_referrals": r"parrain", "referred_a_friend": r"parrain", "total_revenue": r"revenus?\s+tota|revenus?\s+cumul",
    "total_charges": r"(charges?|frais)\s+(tota|cumul)", "total_refunds": r"rembours", "paperless_billing": r"sans papier|dematerial",
    "avg_monthly_gb_download": r"telecharg|\bdonnees consomm|\bgo\b", "phone_service": r"telephon", "internet_service": r"service internet",
    "churn": DEPARTURE, "is_churn": DEPARTURE, "target": r"\bdefauts?\b|\bimpayes?\b|\bdefaillan(?:ces?|ts?)\b",
    "registered_via": r"\bcanal|\bcanaux", "registration_init_time": r"(?<!canal d')(?<!canaux d')inscri", "actual_amount_paid": r"\bmontants?\b|\bpaye",
    "payment_plan_days": r"\bduree|\bforfait", "is_auto_renew": r"renouvel", "is_cancel": r"annul", "total_secs": r"ecoute|secondes",
    "amount_raw": r"\bmontants?\b", "merchant_category_code": r"categorie", "account_type_code": r"\bcomptes?\b",
    "transaction_date": r"\bpar an\b|\bchaque an\b|\bmois\b|\bdates?\b|\bjours?\b|\bannees?\b|evolution", "date": r"\bpar an\b|\bchaque an\b|\bmois\b|\bdates?\b|\bjours?\b|evolution",
    "s_2": r"\bmois\b|\bdates?\b|\brelev|evolution",
    "value": ESTIMATED + r"|\bclv\b|\bsurvi|\bvaleur|\brevenu", "label": r"\bsegments?\b|\bclasses?\b|\brisque|\bvaleur",
}
DATES = {"transaction_date", "date", "s_2"}
#: Durée demandée par la question (« par mois », « chaque jour », « évolution annuelle »).
GRAINS = {
    "day": r"jours?|journees?", "week": r"semaines?", "month": r"mois", "quarter": r"trimestres?", "semester": r"semestres?",
    "year": r"ans?|annees?", "hour": r"heures?",
}
GRAIN_ADJECTIVES = {
    "day": r"quotidien|journalier", "week": r"hebdomadaire", "month": r"mensuel", "quarter": r"trimestriel", "semester": r"semestriel", "year": r"annuel",
}
GRAIN_BEFORE = (r"\b(?:(?:par|chaque|selon(?: le| la| les| l')?|quel(?:le)?s?|(?:tous|toutes) les|au fil des|d'un|d'une) ?(?:{unit})\b"
                r"|(?:{unit}) (?:par|apres) (?:{unit})\b|(?:evolution|ventilation|repartition|rythme|nombre|total|volume|courbe|detail) (?:{adjective}))")
#: « Transactions quotidiennes » : l'adjectif seul demande aussi une durée, sauf quand il décrit un tarif ou un relevé. Telco est à
#: part : « charge mensuelle » et « contrat annuel » y sont des attributs du client.
PERIODIC_NOUN = r"(?<!releves )(?<!releve )(?<!abonnement )(?<!abonnements )(?<!forfait )(?<!forfaits )"
#: Lignes nommées par la question, et la table qui les contient.
EVENT_WORDS = {
    "gold_bank_transactions": r"\b(?:operations?|transactions?)\b", "gold_kkbox_transactions": r"\btransactions?\b",
    "gold_kkbox_user_logs": r"\becout|\blogs?\b|\bjournaux\b", "gold_amex_statements": r"\breleves?\b",
}
CUSTOMER_WORDS = re.compile(r"\b(?:clients?|membres?|abonnes?|titulaires?|utilisateurs?|personnes?|auditeurs?|porteurs?|detenteurs?)\b")
#: « Par jour de la semaine » ou « par mois de l'année » réunit des dates éloignées : aucune durée simple n'y répond.
CYCLE = re.compile(r"\bjours? de (?:la )?semaine\b|\bjours? du mois\b|\bmois de l'annee\b")
DATE_FORMATS = {"%Y-%m-%d": "day", "%Y-%m": "month", "%m/%Y": "month", "%Y/%m": "month", "%Y%m": "month", "%Y": "year", "%d/%m/%Y": "day"}
#: Segments d'activité de la banque : les mots qui désignent chaque ``label``.
ACTIVITY = {
    "frequent": r"\bfrequents?\b", "occasional": r"\boccasionnels?\b",
    "no_recent_activity": r"\binactifs?\b|\b(?:sans(?: aucune)?|avec aucune|n'ont (?:pas|plus|aucune)(?: eu)?(?: aucune)?(?: d')?|n'ayant (?:pas|plus|aucune)(?: eu)?(?: d')?"
                          r"|n'ont (?:eu|fait) aucune) ?(?:activite|operation|transaction)s? recentes?\b",
}
NEGATION = re.compile(r"\bne\b|\bn'|\bpas\b|\bnon\b|\bsauf\b|\bhors\b|\bhormis\b|\bexcept")
ACTIVE = re.compile(r"\bactifs?\b|\bactivites? recentes?\b")  # aucun segment publié ne porte ce nom : rien à lire
COMPARISONS = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)

# Indications données au LLM (jamais affichées à l'utilisateur).
HINTS = {
    "score_view_required": "ce score se lit dans model_metrics, jamais dans une table gold",
    "kind_missing": "filtre model_metrics avec WHERE kind = '<kind imposé>'",
    "kind_not_requested": "n'utilise que les kinds imposés",
    "kinds_mixed": "plusieurs kinds : ajoute GROUP BY kind",
    "observed_view_required": "la question porte sur des données observées : lis la table gold, pas model_metrics",
    "dictionary_not_requested": "indicator_dictionary ne contient aucune mesure",
    "avg_missing": "la question demande une moyenne : avg(...)",
    "median_missing": "la question demande une médiane : percentile_cont(0.5) WITHIN GROUP (ORDER BY ...)",
    "count_missing": "la question demande un nombre : count(...)",
    "sum_missing": "la question demande une somme : sum(...)",
    "rate_missing": "un taux se calcule avec avg(colonne 0/1)",
    "max_missing": "la question demande un maximum", "min_missing": "la question demande un minimum",
    "aggregate_missing": "la question demande une mesure : utilise avg(value) ou count(...)",
    "measure_column": "la mesure doit porter sur la colonne citée par la question",
    "count_without_score": "pour compter les clients qui ont ce score : count(value), pas count(*)",
    "count_distinct_customers": "compte les clients avec count(DISTINCT customer_key)",
    "group_missing": "la question demande une répartition : GROUP BY", "group_unrequested": "retire le GROUP BY non demandé",
    "filter_unrequested": "retire le filtre que la question ne demande pas",
    "column_missing": "la requête doit utiliser la colonne citée par la question",
    "threshold_missing": "applique le seuil donné par la question dans WHERE",
    "threshold_invented": "n'invente aucun nombre : seulement ceux de la question",
    "comparison_direction": "le sens de la comparaison ne correspond pas à la question",
    "label_mismatch": "le label filtré ne correspond pas à la question", "unknown_value": "cette valeur n'existe pas : recopie une valeur de \"valeurs\"",
    "level_missing": "filtre le niveau demandé par la question",
    "date_grain": "regroupe exactement à la durée demandée : date_trunc('month', <date>) pour un mois, la date seule pour un jour, "
                  "date_trunc('year', <date>) pour un an, et affiche-la",
    "event_table_missing": "lis la table des lignes que la question nomme (transactions, écoutes, relevés)",
    "count_rows": "compte les lignes avec count(*), pas les clients distincts",
    "key_filter": "ne filtre pas sur customer_key ni batch_id : les clients et le lot sont déjà choisis",
    "activity_segment_required": "ces clients se lisent dans model_metrics, kind = 'segment', avec le label qui leur correspond",
    "limit_unrequested": "retire LIMIT", "integer_division": "n'utilise pas de division : avg(...) sur une colonne 0/1 ou count(...)",
    "rounding": "n'arrondis pas le résultat", "join_key": "joins seulement avec USING (customer_key)",
}


@dataclass(frozen=True)
class Requirement:
    """Indicateurs imposés : chaque groupe doit être lu ; ``horizon`` refusé si aucun kind ne lui correspond."""

    groups: tuple[tuple[str, ...], ...] = ()

    @property
    def kinds(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(kind for group in self.groups for kind in group))


def _horizons(text: str) -> list[int]:
    found = []
    for amounts, unit in HORIZON.findall(text):
        for amount in re.findall(AMOUNT, amounts):
            number = NUMBER_WORDS.get(amount) or int(amount)
            found.append(number * 12 if unit.startswith("an") else number)
    return found


def requested_scores(question: str) -> Requirement:
    """Scores demandés par la question. Sans mot d'estimation, un churn ou un défaut est **observé**."""
    text = plain(question)
    groups: list[tuple[str, ...]] = []
    survival, risk_value = SURVIVAL_WORDS.search(text), RISK_VALUE.search(text)
    if survival:
        horizons = _horizons(text)
        # Un horizon sans modèle (9 mois) garde un nom inconnu : la réponse sera « indicateur non publié ».
        groups += [(SURVIVAL.get(value, f"survival_{value}m"),) for value in horizons] or [tuple(SURVIVAL.values())]
    if risk_value:
        groups.append(("risk_value_segment",))
    if CLV_WORDS.search(text):
        groups.append(("margin_clv",) if "marge" in text else ("revenue_clv",))
    if not risk_value and re.search(r"\bsegments?\b", text):
        groups.append(("segment",))
    rest = RISK_VALUE.sub(" ", text)
    if re.search(ESTIMATED, rest) and not (survival and not re.search(r"churn", rest)):
        if re.search(DEPARTURE, rest):
            groups.append(("churn_probability",))
        elif re.search(r"\bdefauts?\b", rest):
            groups.append(("default_probability",))
    return Requirement(tuple(dict.fromkeys(groups)))


def mentions_period(question: str) -> bool:
    """La question donne une période ; sinon celle du cadrage est inventée et n'est pas appliquée."""
    return PERIOD.search(plain(question)) is not None


def cited(column: str, text: str) -> bool:
    pattern = CONCEPTS.get(column)
    if pattern:
        return re.search(pattern, text) is not None
    return any(len(token) >= 4 and token.rstrip("s") in text for token in column.split("_"))


def _filterable(column: str, text: str, exposure: Exposure) -> bool:
    """La question cite la colonne ; pour la banque, un niveau d'activité désigne le ``label`` du segment."""
    return cited(column, text) or (column == "label" and exposure.source == "bank" and bool(_activity(text)))


def _activity(text: str) -> set[str]:
    return {label for label, pattern in ACTIVITY.items() if re.search(pattern, text)}


def focus_exposure(exposure: Exposure, requirement: Requirement, question: str) -> Exposure:
    """Objets montrés au LLM et acceptés : un score ne laisse voir que ``model_metrics`` (limitée aux kinds imposés) et,
    si la question cite un attribut du client, la table Gold ; sans score, ``model_metrics`` disparaît."""
    text = plain(question)
    columns = dict(exposure.columns)
    if not DEFINITION.search(text):
        columns.pop(DICTIONARY, None)
    if requirement.groups:
        gold = {name: items for name, items in columns.items() if name not in (MODEL_METRICS, DICTIONARY)
                and any(column not in KEYS and column not in ("churn", "is_churn", "target") and cited(column, text) for column, _ in items)}
        columns = {name: items for name, items in columns.items() if name == MODEL_METRICS or name in gold}
    elif "revenu mensuel" not in text:
        columns.pop(MODEL_METRICS, None)
    return Exposure(source=exposure.source, info=exposure.info, columns=columns, via_views=exposure.via_views,
                    kinds=exposure.kinds, values=exposure.values, only_kinds=requirement.kinds)


# --- Lecture de l'arbre ---------------------------------------------------------------------------

def _conjuncts(node):
    if isinstance(node, exp.Paren):
        yield from _conjuncts(node.this)
    elif isinstance(node, exp.And):
        yield from _conjuncts(node.this)
        yield from _conjuncts(node.expression)
    elif node is not None:
        yield node


def _conditions(select: exp.Select) -> list[exp.Expression]:
    """Conditions toujours vraies pour les lignes lues : WHERE et ON, séparées par AND."""
    where = select.args.get("where")
    found = list(_conjuncts(where.this)) if where else []
    for join in select.args.get("joins") or []:
        found += list(_conjuncts(join.args.get("on")))
    return found


def _kinds_read(select: exp.Select, alias: str) -> set[str]:
    for condition in _conditions(select):
        column = condition.this
        if not isinstance(column, exp.Column) or column.name.lower() != "kind" or column.table.lower() not in ("", alias):
            continue
        values = [condition.expression] if isinstance(condition, exp.EQ) else condition.expressions if isinstance(condition, exp.In) else []
        if values and all(isinstance(value, exp.Literal) and value.is_string for value in values):
            return {value.this for value in values}
    return set()


def _grouped(select: exp.Select, inputs: set[str] = frozenset()) -> list[exp.Expression]:
    """Expressions de regroupement ; ``GROUP BY 1`` et un alias sont ramenés à l'expression projetée. Un nom de ``inputs`` reste
    la colonne lue, comme dans PostgreSQL : ``date_trunc('month', d) AS d … GROUP BY d`` regroupe par jour."""
    group = select.args.get("group")
    projections = select.expressions
    aliases = {item.alias.lower(): item.this for item in projections if isinstance(item, exp.Alias)}
    found = []
    for item in group.expressions if group else []:
        if isinstance(item, exp.Literal) and not item.is_string and 1 <= int(float(item.this)) <= len(projections):
            item = projections[int(float(item.this)) - 1]
        elif isinstance(item, exp.Column) and item.name.lower() in aliases and not (item.table or item.name.lower() in inputs):
            item = aliases[item.name.lower()]
        found.append(item)
    return found


def _group_columns(tree: exp.Expression) -> set[str]:
    """Colonnes de regroupement, partitions de fenêtre comprises."""
    names = {column.name.lower() for select in tree.find_all(exp.Select) for item in _grouped(select) for column in item.find_all(exp.Column)}
    for window in tree.find_all(exp.Window):
        names |= {column.name.lower() for item in window.args.get("partition_by") or [] for column in item.find_all(exp.Column)}
    return names


def asked_grains(text: str, source: str = "") -> set[str]:
    """Durées de regroupement demandées ; ``cycle`` pour « par jour de la semaine »."""
    if CYCLE.search(text):
        return {"cycle"}
    found = {grain for grain, unit in GRAINS.items()
             if re.search(GRAIN_BEFORE.format(unit=unit, adjective=GRAIN_ADJECTIVES.get(grain, r"(?!)")), text)}
    if source != "telco":
        found |= {grain for grain, adjective in GRAIN_ADJECTIVES.items() if re.search(rf"{PERIODIC_NOUN}\b{adjective}", text)}
    return found


def _date_grain(item: exp.Expression, types: dict[str, str]) -> str | None:
    """Durée d'une expression de regroupement sur une date, ou ``None`` si sa forme n'est pas reconnue."""
    while isinstance(item, (exp.Alias, exp.Paren)):
        item = item.this
    if isinstance(item, exp.Cast):
        inner = _date_grain(item.this, types)
        if item.to.this == exp.DataType.Type.DATE:
            return inner or ("day" if isinstance(item.this, exp.Column) and item.this.name.lower() in types else None)
        return inner if item.to.this in (exp.DataType.Type.TIMESTAMP, exp.DataType.Type.TIMESTAMPTZ) else None
    if isinstance(item, exp.Column):
        return "day" if types.get(item.name.lower()) == "date" else None
    if isinstance(item, (exp.DateTrunc, exp.TimestampTrunc)):
        unit, source = item.args.get("unit"), item.this
        while isinstance(source, (exp.Cast, exp.Paren)):
            source = source.this
        name = (unit.name if unit is not None else "").lower()
        return name if isinstance(source, exp.Column) and source.name.lower() in types and name in GRAINS else None
    if isinstance(item, exp.TimeToStr):
        source = item.this
        while isinstance(source, (exp.Cast, exp.Paren)):
            source = source.this
        known = isinstance(source, exp.Column) and source.name.lower() in types
        return DATE_FORMATS.get(item.args["format"].name) if known and item.args.get("format") is not None else None
    return None


def _check_grain(tree: exp.Expression, text: str, exposure: Exposure) -> None:
    """« Par mois » impose un regroupement au mois, ni plus fin ni plus large, et sa date dans le résultat."""
    asked = asked_grains(text, exposure.source)
    if not asked:
        return
    known = {column for name in exposure.columns for column in exposure.column_names(name)}
    types = {column: kind for name, items in exposure.columns.items() for column, kind in items if column in DATES}
    dated = 0
    for select in tree.find_all(exp.Select):
        parts: set[str] = set()
        for item in _grouped(select, known):
            columns = {column.name.lower() for column in item.find_all(exp.Column)}
            if columns and columns <= known and not columns & set(types):
                continue  # attribut ou segment, en plus de la date
            inner = item
            while isinstance(inner, (exp.Alias, exp.Paren, exp.Cast)):
                inner = inner.this
            if isinstance(inner, exp.Extract) and isinstance(inner.expression, exp.Column) and inner.expression.name.lower() in types:
                parts.add(f"extract_{inner.name.lower()}")
            else:
                parts.add(_date_grain(item, types) or "unknown")
        if not parts:
            continue
        grain = {frozenset({"extract_year"}): "year", frozenset({"extract_year", "extract_month"}): "month",
                 frozenset({"extract_year", "extract_month", "extract_day"}): "day"}.get(frozenset(parts), next(iter(parts)) if len(parts) == 1 else None)
        shown = any(not item.find(exp.AggFunc) and {column.name.lower() for column in item.find_all(exp.Column)} & set(types)
                    for item in select.expressions)
        if {grain} != asked or not shown:
            _reject("date_grain")
        dated += 1
    if not dated:
        _reject("date_grain")


def _check_keys(tree: exp.Expression, text: str, exposure: Exposure) -> None:
    """Aucun filtre sur la clé du client ni sur le lot : seuls une jointure, une sous-requête de clients ou un client cité sont permis."""
    renamed = {item.alias.lower() for item in tree.find_all(exp.Alias) if isinstance(item.this, exp.Column) and item.this.name.lower() in KEYS}
    for column in tree.find_all(exp.Column):
        if column.name.lower() not in {*KEYS, *renamed}:
            continue
        node, filtering = column, False
        while node.parent is not None and not isinstance(node, exp.Select):
            parent = node.parent
            if isinstance(parent, (exp.Where, exp.Join)) or isinstance(parent, (exp.If, exp.Case)) and node.arg_key == "this":
                filtering = True
            if isinstance(parent, exp.Having) and column.find_ancestor(exp.AggFunc) is None:
                filtering = True
            node = parent
        if filtering and not _is_key_join(column, text, exposure):
            _reject("key_filter", column.name.lower())


def _is_key_join(column: exp.Column, text: str, exposure: Exposure) -> bool:
    condition = column.parent
    if isinstance(condition, exp.Join) or isinstance(condition, exp.Identifier):
        return True  # USING (customer_key)
    negated = condition.find_ancestor(exp.Not, exp.Or, exp.Select)
    if isinstance(negated, (exp.Not, exp.Or)):
        return False
    if isinstance(condition, exp.EQ):
        sides = (condition.this, condition.expression)
        if all(isinstance(side, exp.Column) for side in sides):
            return sides[0].name.lower() == sides[1].name.lower() and sides[0].table.lower() != sides[1].table.lower()
        return any(isinstance(side, exp.Literal) and side.is_string and plain(side.this) in text and ":" in side.this for side in sides)
    query = condition.args.get("query") if isinstance(condition, exp.In) else None
    if query is None or condition.this is not column:
        return False
    inner = query.this if isinstance(query, exp.Subquery) else query
    if not isinstance(inner, exp.Select) or len(inner.expressions) != 1 or inner.expressions[0].name.lower() != "customer_key":
        return False
    # Sans condition, seule la liste des clients ne retire personne ; une condition est contrôlée comme tout autre filtre.
    tables = {table.name.lower() for table in inner.find_all(exp.Table)}
    return inner.args.get("where") is not None or tables == {customer_table(exposure.source)}


def _check_events(checked: CheckedSql, text: str, exposure: Exposure, requirement: Requirement) -> None:
    """Les lignes nommées (transactions, écoutes, relevés) se lisent dans leur table, et se comptent une par une."""
    named = [name for name, pattern in EVENT_WORDS.items() if name in exposure.columns and re.search(pattern, text)]
    if requirement.groups or not named:
        return
    if not set(named) & set(checked.objects):
        _reject("event_table_missing")
    if not CUSTOMER_WORDS.search(text) and any(isinstance(count.this, exp.Distinct) for count in checked.tree.find_all(exp.Count)):
        _reject("count_rows")


def _check_activity(tree: exp.Expression, text: str, checked: CheckedSql, exposure: Exposure, requirement: Requirement) -> None:
    """Banque : un niveau d'activité se lit dans le segment publié, avec son label exact."""
    if exposure.source != "bank":
        return
    wanted = _activity(text)
    rest = text
    for pattern in ACTIVITY.values():
        rest = re.sub(pattern, " ", rest)
    if not wanted and not ACTIVE.search(rest):
        return
    if not wanted or NEGATION.search(rest) or MODEL_METRICS not in checked.objects or "segment" not in requirement.kinds:
        _reject("activity_segment_required")


def _filters(tree: exp.Expression):
    """Comparaisons qui restreignent les lignes : WHERE, HAVING, FILTER et conditions de CASE."""
    holders = [*tree.find_all(exp.Where, exp.Having), *(item.this for item in tree.find_all(exp.If))]
    for holder in holders:
        yield from holder.find_all(*COMPARISONS, exp.In, exp.Between, exp.Like, exp.ILike)


def _literals(node: exp.Expression) -> list[exp.Literal]:
    return [item for item in node.find_all(exp.Literal)]


def _reject(reason: str, detail: str | None = None):
    raise SqlRejected(reason, detail)


def check_meaning(question: str, checked: CheckedSql, exposure: Exposure, requirement: Requirement) -> None:
    """Refuse une requête sûre mais qui ne répond pas à la question ; lève ``SqlRejected`` avec le motif."""
    text, tree = plain(question), checked.tree
    _check_objects(checked, requirement, text)
    _check_kinds(tree, requirement)
    _check_joins(tree)
    _check_columns_and_groups(tree, text, exposure, requirement)
    _check_grain(tree, text, exposure)
    _check_keys(tree, text, exposure)
    _check_activity(tree, text, checked, exposure, requirement)
    _check_events(checked, text, exposure, requirement)
    _check_measures(tree, text, checked, requirement)
    _check_filters(tree, text, exposure, requirement)


def _check_objects(checked: CheckedSql, requirement: Requirement, text: str) -> None:
    if requirement.groups and MODEL_METRICS not in checked.objects:
        _reject("score_view_required")
    if not requirement.groups and MODEL_METRICS in checked.objects and "revenu mensuel" not in text:
        _reject("observed_view_required")
    if DICTIONARY in checked.objects and not DEFINITION.search(text):
        _reject("dictionary_not_requested")


def _check_kinds(tree: exp.Expression, requirement: Requirement) -> None:
    if not requirement.groups:
        return
    seen: set[str] = set()
    for table in tree.find_all(exp.Table):
        if table.name.lower() != MODEL_METRICS:
            continue
        select = table.find_ancestor(exp.Select)
        kinds = _kinds_read(select, (table.alias or table.name).lower())
        if not kinds:
            _reject("kind_missing")
        if kinds - set(requirement.kinds):
            _reject("kind_not_requested")
        if len(kinds) > 1 and "kind" not in _group_columns(select):
            _reject("kinds_mixed")
        seen |= kinds
    if any(not seen & set(group) for group in requirement.groups):
        _reject("kind_missing")


def _check_joins(tree: exp.Expression) -> None:
    for join in tree.find_all(exp.Join):
        using = {item.name.lower() for item in join.args.get("using") or []}
        keyed = any(isinstance(item, exp.EQ) and all(isinstance(side, exp.Column) and side.name.lower() == "customer_key"
                                                     for side in (item.this, item.expression)) for item in _conjuncts(join.args.get("on")))
        if "customer_key" not in using and not keyed:
            _reject("join_key")


def _check_columns_and_groups(tree: exp.Expression, text: str, exposure: Exposure, requirement: Requirement) -> None:
    groups, used = _group_columns(tree), {column.name.lower() for column in tree.find_all(exp.Column)}
    asked = GROUPED.search(text) is not None
    free = {"kind"} if requirement.groups else set()
    if asked and not groups:
        _reject("group_missing")
    # Sans « par », seul un attribut cité peut servir de regroupement (« Et les contrats ? »).
    named = {column for column in groups if cited(column, text) and column not in ("value", "label", "churn", "is_churn", "target")}
    if groups - free - named - (DATES if PERIOD.search(text) else set()) and not asked:
        _reject("group_unrequested")
    known = {column for name in exposure.columns for column in exposure.column_names(name)}
    for column in groups - free - set(KEYS):
        if column in known and not cited(column, text) and not (column in DATES and PERIOD.search(text)):
            _reject("group_unrequested", column)
    # Une colonne citée sans ambiguïté doit être lue ; avec un score imposé, « churn » désigne le score.
    for column in sorted(known):
        if column in ("value", "label", "date", "transaction_date", "s_2", "churn", "is_churn", "target") or column not in CONCEPTS:
            continue
        if cited(column, text) and column not in used and not any(cited(other, text) and other in used for other in known
                                                                   if CONCEPTS.get(other) == CONCEPTS[column]):
            _reject("column_missing", column)
    if not requirement.groups:
        for column in ("churn", "is_churn", "target"):
            if column in known and cited(column, text) and column not in used:
                _reject("column_missing", column)
    if asked and "label" in used and set(CATEGORICAL) & set(requirement.kinds) and re.search(
            r"(par|chaque|selon|repartition).{0,30}(segment|risque)", text) and "label" not in groups:
        _reject("group_missing")


def _check_measures(tree: exp.Expression, text: str, checked: CheckedSql, requirement: Requirement) -> None:
    has = lambda *types: tree.find(*types) is not None  # noqa: E731
    wanted = {name for name, pattern in MEASURES.items() if pattern.search(text)}
    required = {"avg": (exp.Avg,), "median": (exp.Median, exp.PercentileCont, exp.PercentileDisc), "count": (exp.Count, exp.CountIf, exp.Sum),
                "sum": (exp.Sum,), "rate": (exp.Avg, exp.Div), "max": (exp.Max, exp.Order), "min": (exp.Min, exp.Order)}
    for name in wanted:
        if not has(*required[name]):
            _reject(f"{name}_missing")
    numeric = [kind for kind in requirement.kinds if kind not in CATEGORICAL]
    aggregates = list(tree.find_all(exp.Avg, exp.Sum, exp.Min, exp.Max, exp.Median))
    if requirement.groups and not aggregates and not has(exp.Count, exp.PercentileCont, exp.PercentileDisc) and not (
            LISTED.search(text) or RANKED.search(text)):
        _reject("aggregate_missing")
    projected = {item.alias.lower() for item in tree.find_all(exp.Alias)}
    measured = [{column.name.lower() for column in item.find_all(exp.Column)} - {"kind"} for item in aggregates]
    # Une mesure de plus est sans danger ; aucune mesure sur la colonne citée ne répond pas à la question.
    if measured and wanted & {"avg", "median", "sum", "rate", "max", "min"} and not any(
            columns & projected or any(cited(column, text) for column in columns) for columns in measured):
        _reject("measure_column")
    if numeric and "avg" in wanted and not any(column.name.lower() == "value" for item in tree.find_all(exp.Avg) for column in item.find_all(exp.Column)):
        _reject("measure_column", "value")
    for select in tree.find_all(exp.Select):
        # Un agrégat sans regroupement rend une seule ligne : le tri n'y change rien, mais serait une erreur SQL. On le retire.
        if select.args.get("order") and not select.args.get("group") and any(item.find(exp.AggFunc) for item in select.expressions) \
                and not select.find(exp.Window):
            select.set("order", None)
    _check_counts(tree, text, checked, numeric)
    for division in tree.find_all(exp.Div):
        if not division.find(exp.Avg, exp.Cast, exp.TryCast) and not any("." in item.this for item in _literals(division)):
            _reject("integer_division")
        if "rate" not in wanted:
            _reject("integer_division")
    for rounding in tree.find_all(exp.Round):
        digits = rounding.args.get("decimals")
        if digits is None or not isinstance(digits, exp.Literal) or float(digits.this) < 2:
            _reject("rounding")


def _check_counts(tree: exp.Expression, text: str, checked: CheckedSql, numeric: list[str]) -> None:
    value_filtered = any(column.name.lower() == "value" for where in tree.find_all(exp.Where) for column in where.find_all(exp.Column))
    about_customers = re.search(r"\b(combien|nombre)\b.{0,12}\b(clients?|membres?|abonnes?|titulaires?)\b", text)
    # Un objet daté a plusieurs lignes par client.
    events = any(name != MODEL_METRICS and date_column(name) for name in checked.objects)
    for count in tree.find_all(exp.Count):
        distinct = isinstance(count.this, exp.Distinct)
        columns = {column.name.lower() for column in count.find_all(exp.Column)}
        if not count.find(exp.Case) and columns - {"customer_key", "value", "label"} and about_customers:
            _reject("count_distinct_customers")
        if distinct and about_customers and columns != {"customer_key"}:
            _reject("count_distinct_customers")
        if events and about_customers and not distinct:
            _reject("count_distinct_customers")
        if numeric and not value_filtered and "value" not in columns:
            _reject("count_without_score")


def _numbers_of(text: str, requirement: Requirement) -> list[set[float]]:
    """Nombres de la question, chacun avec ses écritures (50 % = 50 ou 0,5) ; horizons et périodes exclus."""
    if any(kind.startswith("survival") for kind in requirement.kinds):
        text = HORIZON.sub(" ", text)
    text = re.sub(r"\b(19|20)\d{2}(-\d{2}){0,2}\b|\b\d{1,2}/\d{1,2}(/\d{2,4})?\b|\b120 jours\b", " ", text)
    found = []
    for digits, percent in FIGURE.findall(text):
        value = float(digits.replace(",", "."))
        found.append({value, value / 100} if percent else {value})
    return found


def _expected_labels(text: str, labels: list[str]) -> list[str]:
    """Labels risque / valeur compatibles avec les niveaux cités (« risque fort », « faible valeur »)."""
    for word, prefix in (("risque", "{}_risk"), ("valeur", "{}_value")):
        for pattern, level in ((LEVEL, "high"), (LOW, "low")):
            if re.search(rf"\b{word}s?\s+(est\s+)?{pattern}|\b{pattern}\s+{word}", text):
                labels = [label for label in labels if prefix.format(level) in label]
    return labels


def _check_filters(tree: exp.Expression, text: str, exposure: Exposure, requirement: Requirement) -> None:
    numbers = _numbers_of(text, requirement)
    known = {column for name in exposure.columns for column in exposure.column_names(name)}
    used: list[float] = []
    filtered: set[str] = set()
    labels_read: set[str] = set()
    # Toute colonne d'un WHERE ou d'un HAVING restreint les lignes, y compris « offer IS NOT NULL » ou « NOT internet_service ».
    for holder in tree.find_all(exp.Where, exp.Having):
        for column in holder.find_all(exp.Column):
            name = column.name.lower()
            if name in known and name not in ("kind", *KEYS) and not _filterable(name, text, exposure):
                _reject("filter_unrequested", name)
    for condition in _filters(tree):
        columns = {column.name.lower() for column in condition.find_all(exp.Column)}
        if columns <= {"kind", *KEYS} or "source" in columns:
            continue
        filtered |= columns
        for column in columns & known:
            if not _filterable(column, text, exposure):
                _reject("filter_unrequested", column)
        for literal in _literals(condition):
            if literal.is_string:
                values = exposure.values.get(next(iter(columns)), []) if len(columns) == 1 else []
                if columns == {"label"}:
                    values = [value for kind in requirement.kinds for value in exposure.kinds.get(kind, [])]
                    labels_read.add(literal.this)
                if values and literal.this not in values:
                    _reject("unknown_value")
                if not values and plain(literal.this) not in text:
                    _reject("unknown_value")
                continue
            value = float(literal.this)
            used.append(value)
            binary = value in (0, 1) and isinstance(condition, (exp.EQ, exp.NEQ, exp.GT)) and columns <= _binary(columns)
            if not binary and not any(value in forms for forms in numbers):
                _reject("threshold_invented")
            if not binary:
                _check_direction(condition, text)
    limits = [float(item.this) for limit in tree.find_all(exp.Limit) for item in _literals(limit)]
    for value in limits:
        if not any(value in forms for forms in numbers) and not (value == 1 and RANKED.search(text)):
            _reject("limit_unrequested")
    if any(not forms & {*used, *limits} for forms in numbers):
        _reject("threshold_missing")
    _check_levels(tree, text, exposure, requirement, filtered, labels_read)


def _binary(columns: set[str]) -> set[str]:
    """Colonnes 0/1 : les nombres 0 et 1 y sont des valeurs, pas des seuils."""
    numeric = {"value", "tenure_in_months", "monthly_charge", "total_charges", "total_revenue", "total_refunds", "number_of_referrals",
               "satisfaction_score", "actual_amount_paid", "amount_raw", "payment_plan_days", "total_secs", "num_unq"}
    return {column for column in columns if column not in numeric}


def _check_direction(condition: exp.Expression, text: str) -> None:
    superior, inferior = SUPERIOR.search(text), INFERIOR.search(text)
    if not isinstance(condition, COMPARISONS) or bool(superior) == bool(inferior):
        return
    operator = type(condition)
    if isinstance(condition.this, exp.Literal):
        operator = {exp.GT: exp.LT, exp.GTE: exp.LTE, exp.LT: exp.GT, exp.LTE: exp.GTE}.get(operator, operator)
    inclusive = INCLUSIVE.search(text) is not None
    expected = (exp.GTE if inclusive else exp.GT) if superior else (exp.LTE if inclusive else exp.LT)
    if operator is not expected:
        _reject("comparison_direction")


def _check_levels(tree, text: str, exposure: Exposure, requirement: Requirement, filtered: set[str], labels_read: set[str]) -> None:
    if exposure.source == "bank" and "segment" in requirement.kinds:
        # Le niveau filtré est exactement celui de la question ; sans filtre, la requête doit répartir par segment.
        if labels_read != _activity(text) and (labels_read or "label" not in _group_columns(tree)):
            _reject("label_mismatch")
    if "risk_value_segment" in requirement.kinds:
        published = exposure.kinds.get("risk_value_segment", [])
        expected = _expected_labels(text, published)
        if expected != published:
            if labels_read != set(expected):
                raise SqlRejected("label_mismatch", expected[0] if len(expected) == 1 else None)
        elif labels_read and labels_read != set(published):
            _reject("filter_unrequested", "label")
    elif re.search(rf"\b(risques?|probabilites?|clv|survie|valeurs?)\s+(\w+\s+){{0,3}}({LEVEL}|{LOW})\b|\b({LEVEL}|{LOW})\s+(risque|probabilite|clv|survie)", text):
        # « à fort risque » sans seuil : le résultat ne vaut que si la requête applique un niveau publié.
        if requirement.groups and not filtered & {"value", "label"} and not RANKED.search(text):
            _reject("level_missing")
