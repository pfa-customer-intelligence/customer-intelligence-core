"""T34 : une question simple reçoit une requête du code ; au moindre mot non compris, elle va au LLM."""

import pytest

from app.agents.copilot import direct
from app.agents.copilot.exposure import Exposure
from app.agents.copilot.semantics import HINTS, check_meaning, focus_exposure, requested_scores
from app.agents.copilot.sqlcheck import SqlRejected, check_sql
from tests.test_copilot_scores import METRICS, TELCO
from tests.test_t20 import FakeLLM, ask, copilot_gold, section, settings  # noqa: F401  (fixtures)

SCORE = "FROM model_metrics m WHERE m.kind = "
CUSTOMERS = "FROM gold_telco_customers g"
JOINED = "FROM model_metrics m JOIN gold_telco_customers g ON m.customer_key = g.customer_key WHERE m.kind = "


def sql_of(question):
    plan = direct.parse(question, "telco")
    assert plan is not None, question
    requirement = requested_scores(question)
    exposure = focus_exposure(TELCO, requirement, question)
    sql = direct.build(question, plan, exposure)
    check_meaning(question, check_sql(sql, exposure), exposure, requirement)  # mêmes contrôles que le LLM
    return sql


@pytest.mark.parametrize("question, sql", [
    ("Quelle est la probabilité de churn moyenne ?", f"SELECT avg(m.value) AS moyenne {SCORE}'churn_probability'"),
    ("CLV médiane des clients Telco", f"SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY m.value) AS mediane {SCORE}'revenue_clv'"),
    ("Quelle est la CLV la plus élevée ?", f"SELECT max(m.value) AS maximum {SCORE}'revenue_clv'"),
    ("Survie minimale à 6 mois", f"SELECT min(m.value) AS minimum {SCORE}'survival_6m'"),
    ("Combien de clients ont un score de churn supérieur ou égal à 70 % ?",
     f"SELECT count(m.value) AS clients {SCORE}'churn_probability' AND m.value >= 0.7"),
    ("Combien de clients ont une probabilité de churn d'au plus 0,25 ?",
     f"SELECT count(m.value) AS clients {SCORE}'churn_probability' AND m.value <= 0.25"),
    ("Combien de clients ont une survie à 12 mois inférieure à 50 % ?",
     f"SELECT count(m.value) AS clients {SCORE}'survival_12m' AND m.value < 0.5"),
    ("Combien de clients ont une CLV au-dessus de 1000 ?", f"SELECT count(m.value) AS clients {SCORE}'revenue_clv' AND m.value > 1000"),
    ("Répartition des clients par segment risque / valeur",
     f"SELECT m.label, count(*) AS clients {SCORE}'risk_value_segment' GROUP BY m.label ORDER BY m.label"),
    ("Combien de clients à faible risque et forte valeur ?",
     f"SELECT count(*) AS clients {SCORE}'risk_value_segment' AND m.label IN ('low_risk_high_value')"),
    ("CLV moyenne par contrat", f"SELECT g.contract, avg(m.value) AS moyenne {JOINED}'revenue_clv' GROUP BY g.contract ORDER BY g.contract"),
    ("Compare la survie moyenne à 3 et 12 mois", "SELECT m.kind, avg(m.value) AS moyenne FROM model_metrics m WHERE m.kind IN "
     "('survival_3m', 'survival_12m') GROUP BY m.kind ORDER BY m.kind"),
    ("Combien de clients Telco ont quitté l’opérateur ?", f"SELECT count(*) AS clients {CUSTOMERS} WHERE g.churn = 1"),
    ("Combien de clients ont résilié ?", f"SELECT count(*) AS clients {CUSTOMERS} WHERE g.churn = 1"),
    ("Taux de churn observé par contrat", f"SELECT g.contract, avg(g.churn) AS taux {CUSTOMERS} GROUP BY g.contract ORDER BY g.contract"),
    ("Répartition des clients par moyen de paiement",
     f"SELECT g.payment_method, count(*) AS clients {CUSTOMERS} GROUP BY g.payment_method ORDER BY g.payment_method"),
    ("Combien de clients ont plus de 48 mois d'ancienneté ?",
     f"SELECT count(*) AS clients {CUSTOMERS} WHERE g.tenure_in_months > 48"),
])
def test_simple_question_gets_this_exact_query(question, sql):
    assert sql_of(question) == sql


@pytest.mark.parametrize("question", [
    "Quelle est la CLV moyenne des clients seniors ?",  # filtre
    "Quelle est la CLV moyenne des clients qui paient par carte bancaire ?",
    "Combien de clients n'ont pas résilié ?", "Combien de clients ne sont pas à risque élevé et de forte valeur ?",  # négation
    "Combien de clients ont une probabilité de churn supérieure à 20 % et inférieure à 50 % ?",  # deux seuils
    "Combien de clients ont une probabilité de churn supérieure à 80 ?",  # 80 ou 80 % ?
    "Combien de clients ont une CLV supérieure à 50 % ?",
    "Combien de clients ont une CLV supérieure à 1000 euros ?",
    "Quelles sont la CLV moyenne et la CLV maximale ?",  # deux mesures
    "Quelle est la CLV moyenne et la probabilité de churn moyenne ?",  # deux scores
    "Quelle est la CLV moyenne par contrat et par offre ?",  # deux répartitions
    "CLV moyenne par segment risque / valeur",  # croise deux scores
    "Quelle est la probabilité de churn moyenne en mars 2017 ?", "CLV moyenne au premier trimestre",  # période
    "Combien de clients à risque élevé ?", "Combien de clients ont une CLV élevée ?",  # niveau sans seuil
    "Combien de clients ont un score de churn ?", "Quelle est la probabilité de défaut moyenne ?",
    "Quel est le taux de survie à 12 mois ?", "Quelle est la définition de la CLV moyenne ?",
    "Quelle est la CLV de marge moyenne ?", "Combien de clients ?", "Liste les clients avec la CLV maximale",
    "Quelle est l'ancienneté moyenne des clients qui ont résilié ?", "Quel client a la CLV maximale ?",
    "Quels clients ont la survie minimale à 6 mois ?", "Quelle est la CLV moyenne par client ?", "Pourquoi la CLV moyenne ?", "Quelle est la CLV moyenne des dix premiers clients ?",
])
def test_anything_not_understood_is_left_to_the_llm(question):
    plan = direct.parse(question, "telco")
    if plan is not None:  # compris, mais rien à lire dans les données publiées
        assert direct.build(question, plan, focus_exposure(TELCO, requested_scores(question), question)) is None


def test_registration_channel_is_not_the_registration_date():
    kkbox = Exposure(source="kkbox", info={}, columns={"model_metrics": METRICS, "gold_kkbox_members": [
        ("customer_key", "varchar"), ("registered_via", "integer"), ("registration_init_time", "date")]}, kinds={"churn_probability": []})
    question = "Quelle est la probabilité de churn moyenne des membres KKBox par canal d'inscription ?"
    requirement = requested_scores(question)
    exposure = focus_exposure(kkbox, requirement, question)
    sql = direct.build(question, direct.parse(question, "kkbox"), exposure)
    check_meaning(question, check_sql(sql, exposure), exposure, requirement)
    assert sql.endswith("GROUP BY g.registered_via ORDER BY g.registered_via")


def test_simple_question_never_calls_the_llm(settings):  # noqa: F811
    direct_settings = settings.model_copy(update={"copilot_direct_queries": True})
    llm = FakeLLM(frame=AssertionError("LLM appelé"))
    run = ask(direct_settings, "Quel est le taux de churn observé chez Telco par contrat ?", llm)
    part = section(run, "telco")
    assert llm.kinds() == [] and part["status"] == "answered" and part["query_origin"] == "code"
    assert part["comment_status"] == "verified" and part["comment"].startswith("Taux : ")
    assert len(part["rows"]) >= 1


def test_direct_path_keeps_the_scope(settings):  # noqa: F811
    direct_settings = settings.model_copy(update={"copilot_direct_queries": True})
    run = ask(direct_settings, "Quelle est la CLV moyenne chez KKBox ?", FakeLLM(frame='{"intention": "analyse", "sources": ["kkbox"], '
              '"periode_debut": "", "periode_fin": "", "question_precision": ""}'), allowed=("telco",))
    assert run["result"]["outcome"] == "refused" and not run["result"].get("sections")


def test_comment_only_repeats_the_table():
    assert direct.comment(["moyenne"], [[0.1676]]) == "Moyenne : 0,17."
    assert direct.comment(["contract", "clients"], [["One Year", 3], ["Two Year", None]]) == \
        "Clients : One Year = 3 ; Two Year = non disponible."
    assert direct.comment(["contract", "clients"], [[str(i), i] for i in range(13)]) is None


# --- Banque et AmEx (T36) ---------------------------------------------------------------------------

KEY_COLUMNS = [("customer_key", "varchar"), ("batch_id", "varchar")]
AMEX = Exposure(source="amex", info={}, columns={
    "model_metrics": METRICS, "gold_amex_labels": [*KEY_COLUMNS, ("target", "smallint")],
    "gold_amex_statements": [*KEY_COLUMNS, ("s_2", "date")]}, kinds={"default_probability": ["0", "1"]})
BANK = Exposure(source="bank", info={}, columns={
    "model_metrics": METRICS, "gold_bank_customers": KEY_COLUMNS,
    "gold_bank_transactions": [*KEY_COLUMNS, ("transaction_date", "date"), ("amount_raw", "bigint"), ("account_type_code", "smallint")]},
    kinds={"segment": ["frequent", "no_recent_activity", "occasional"]})
PUBLISHED = {"amex": AMEX, "bank": BANK}


def source_sql(question, source):
    """Même chemin que le graphe : plan, objets limités au plan, puis contrôles du LLM sur la question d'origine."""
    plan = direct.parse(question, source)
    if plan is None:
        return None
    exposure = direct.focus(focus_exposure(PUBLISHED[source], plan.requirement, question), plan)
    sql = direct.build(question, plan, exposure)
    if sql is not None:
        check_meaning(question, check_sql(sql, exposure), exposure, plan.requirement)
    return sql


AMEX_CUSTOMERS = "SELECT count(*) AS clients FROM gold_amex_labels g"
BANK_CUSTOMERS = "SELECT count(*) AS clients FROM gold_bank_customers g"
IN_DEFAULT, DEFAULT_RATE = f"{AMEX_CUSTOMERS} WHERE g.target = 1", "SELECT avg(g.target) AS taux FROM gold_amex_labels g"
RISK = "FROM model_metrics m WHERE m.kind = 'default_probability'"
OPERATIONS, STATEMENTS = "SELECT count(*) AS operations FROM gold_bank_transactions g", "SELECT count(*) AS releves FROM gold_amex_statements g"
OPERATIONS_BY_MONTH = ("SELECT CAST(date_trunc('month', g.transaction_date) AS date) AS mois, count(*) AS operations "
                       "FROM gold_bank_transactions g GROUP BY mois ORDER BY mois")
STATEMENTS_BY_MONTH = ("SELECT CAST(date_trunc('month', g.s_2) AS date) AS mois, count(*) AS releves "
                       "FROM gold_amex_statements g GROUP BY mois ORDER BY mois")
BY_SEGMENT = "SELECT m.label, count(*) AS clients FROM model_metrics m WHERE m.kind = 'segment' GROUP BY m.label ORDER BY m.label"
LEVEL = "SELECT count(*) AS clients FROM model_metrics m WHERE m.kind = 'segment' AND m.label = "


@pytest.mark.parametrize("source, question, sql", [
    ("amex", "Combien de clients AmEx y a-t-il ?", AMEX_CUSTOMERS), ("amex", "Nombre total de clients chez American Express", AMEX_CUSTOMERS),
    ("amex", "Combien de titulaires de carte AmEx ?", AMEX_CUSTOMERS), ("bank", "Combien de clients compte la banque ?", BANK_CUSTOMERS),
    ("bank", "Combien de clients bancaires avons-nous au total ?", BANK_CUSTOMERS),
    ("amex", "Combien de clients AmEx sont en défaut de paiement ?", IN_DEFAULT), ("amex", "Nombre de clients AmEx en impayé", IN_DEFAULT),
    ("amex", "Combien de clients AmEx ont fait défaut ?", IN_DEFAULT),
    ("amex", "Quel est le taux de défaut de paiement observé chez AmEx ?", DEFAULT_RATE), ("amex", "Taux d'impayés AmEx", DEFAULT_RATE),
    ("amex", "Quelle part des clients AmEx est en défaut ?", DEFAULT_RATE),
    ("amex", "Quelle est la probabilité de défaut moyenne des clients AmEx ?", f"SELECT avg(m.value) AS moyenne {RISK}"),
    ("amex", "Score médian AmEx", f"SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY m.value) AS mediane {RISK}"),
    ("amex", "Quel est le risque d'impayé le plus élevé chez AmEx ?", f"SELECT max(m.value) AS maximum {RISK}"),
    ("amex", "Probabilité de défaut minimale chez AmEx", f"SELECT min(m.value) AS minimum {RISK}"),
    ("amex", "Combien de clients AmEx ont une probabilité de défaut supérieure à 50 % ?",
     f"SELECT count(m.value) AS clients {RISK} AND m.value > 0.5"),
    ("amex", "Combien de clients AmEx dépassent 80 % de risque de défaut ?", f"SELECT count(m.value) AS clients {RISK} AND m.value > 0.8"),
    ("amex", "Nombre de clients AmEx avec un score d'au plus 0,1", f"SELECT count(m.value) AS clients {RISK} AND m.value <= 0.1"),
    ("amex", "Combien de clients AmEx sont sous les 10 % de risque ?", f"SELECT count(m.value) AS clients {RISK} AND m.value < 0.1"),
    ("amex", "Combien de relevés AmEx au total ?", STATEMENTS), ("amex", "Nombre de relevés AmEx par mois", STATEMENTS_BY_MONTH),
    ("bank", "Combien d'opérations bancaires ?", OPERATIONS), ("bank", "Nombre total de transactions des clients de la banque", OPERATIONS),
    ("bank", "Combien de transactions la banque compte-t-elle ?", OPERATIONS),
    ("bank", "Nombre d'opérations de la banque chaque mois", OPERATIONS_BY_MONTH),
    ("bank", "Combien de clients de la banque dans chaque segment ?", BY_SEGMENT),
    ("bank", "Comment se répartissent les clients de la banque par segment d'activité ?", BY_SEGMENT),
    ("bank", "Combien de clients fréquents à la banque ?", f"{LEVEL}'frequent'"),
    ("bank", "Nombre de clients occasionnels de la banque", f"{LEVEL}'occasional'"),
    ("bank", "Combien de clients inactifs à la banque ?", f"{LEVEL}'no_recent_activity'"),
    ("bank", "Combien de clients de la banque sont sans activité récente ?", f"{LEVEL}'no_recent_activity'"),
    # Tournures ajoutées après la première mesure.
    ("bank", "Combien de clients de la banque n'ont pas d'activité récente ?", f"{LEVEL}'no_recent_activity'"),
    ("bank", "À la banque, combien de clients sont considérés comme occasionnels ?", f"{LEVEL}'occasional'"),
    ("bank", "Montre-moi la répartition des clients de la banque selon leur segment", BY_SEGMENT),
    ("bank", "Je voudrais voir les opérations de la banque en nombre, mois par mois", OPERATIONS_BY_MONTH),
    ("bank", "Comment évolue chaque mois le nombre de transactions de la banque ?", OPERATIONS_BY_MONTH),
    ("bank", "Volume des opérations de la banque, en nombre", OPERATIONS), ("bank", "Combien d'opérations ont été faites à la banque ?", OPERATIONS),
    ("amex", "Combien de relevés mensuels AmEx, toutes périodes confondues ?", STATEMENTS),
    ("amex", "Montrez-moi les relevés AmEx pour chaque mois, en nombre", STATEMENTS_BY_MONTH),
    ("amex", "Compte les clients AmEx dont le risque est inférieur à 20 %.", f"SELECT count(m.value) AS clients {RISK} AND m.value < 0.2"),
    ("amex", "Quel est le score AmEx le plus bas ?", f"SELECT min(m.value) AS minimum {RISK}"),
])
def test_amex_and_bank_questions_get_this_exact_query(source, question, sql):
    assert source_sql(question, source) == sql


@pytest.mark.parametrize("source, question", [
    # Négation.
    ("amex", "Combien de clients AmEx ne sont pas en défaut ?"), ("amex", "Combien de clients AmEx sans défaut ?"),
    ("bank", "Combien de clients de la banque ne sont pas inactifs ?"),
    # Période.
    ("bank", "Combien d'opérations bancaires ont eu lieu en mars 2019 ?"), ("amex", "Nombre de relevés AmEx par mois en 2018"),
    ("amex", "Nombre de relevés AmEx au premier trimestre"), ("bank", "Combien d'opérations bancaires le mois dernier ?"),
    # Mot inconnu ou filtre.
    ("amex", "Quel est le score de crédit moyen chez AmEx ?"), ("amex", "Combien de clients AmEx fidèles ?"),
    ("bank", "Combien d'opérations bancaires par carte ?"), ("bank", "Combien d'opérations bancaires par type de compte ?"),
    ("bank", "Combien de clients actifs à la banque ?"), ("bank", "Volume des opérations de la banque"),
    ("bank", "Évolution du nombre d'opérations bancaires"), ("bank", "Nombre quotidien d'opérations bancaires"),
    ("bank", "Combien de clients de la banque ne sont pas considérés comme fréquents ?"), ("bank", "Combien de clients de la banque ont un compte ?"),
    ("bank", "Quel est le montant total des opérations bancaires ?"), ("bank", "Combien d'opérations bancaires par jour ?"),
    ("amex", "Combien de clients AmEx ont un risque élevé ?"), ("amex", "Combien de clients AmEx ont une probabilité supérieure à 50 ?"),
    ("amex", "Quel est le taux de défaut AmEx par mois ?"), ("amex", "Combien de cartes AmEx ?"),
    # Deux mesures ou deux sujets.
    ("amex", "Quels sont le nombre et le taux de clients AmEx en défaut ?"), ("amex", "Probabilité moyenne et médiane de défaut AmEx"),
    ("bank", "Combien de clients et d'opérations à la banque ?"), ("bank", "Combien d'opérations et de clients à la banque ?"),
    ("bank", "Nombre d'opérations, de clients de la banque"), ("bank", "Combien de clients fréquents et occasionnels à la banque ?"),
    ("bank", "Nombre moyen d'opérations bancaires"), ("amex", "Combien de clients AmEx entre 20 % et 50 % de risque ?"),
    # L'un des sujets filtre l'autre.
    ("bank", "Combien de clients de la banque ont des opérations ?"), ("bank", "Combien d'opérations ont les clients fréquents de la banque ?"),
    ("amex", "Probabilité de défaut moyenne des clients AmEx en défaut"), ("amex", "Combien de relevés pour les clients AmEx en défaut ?"),
    ("amex", "Combien de clients AmEx ont des relevés ?"),
    # Un client attendu, et non une valeur ; une ligne par client.
    ("amex", "Quel est le client AmEx avec le risque le plus élevé ?"), ("bank", "Nombre d'opérations bancaires par client"),
    # Aucun sujet ou aucune mesure.
    ("amex", "Combien chez AmEx ?"), ("amex", "Quel est le risque de défaut chez AmEx ?"), ("amex", "Combien de clients AmEx à risque de défaut ?"),
    ("bank", "Répartition des clients de la banque"), ("amex", "Quel est le taux AmEx ?"), ("bank", "Nombre de clients de la banque par mois"),
    # Churn : jamais converti en défaut.
    ("amex", "Quel est le taux de churn chez AmEx ?"), ("amex", "Combien de clients AmEx ont résilié ?"),
    ("amex", "Combien de clients AmEx sont partis ?"),
])
def test_amex_and_bank_questions_left_to_the_llm(source, question):
    assert source_sql(question, source) is None


@pytest.mark.parametrize("sql", [
    "SELECT count(*) AS clients FROM model_metrics WHERE kind = 'segment' AND label = 'occasional'",  # autre niveau
    "SELECT count(*) AS clients FROM model_metrics WHERE kind = 'segment'",  # niveau oublié
    "SELECT count(*) AS clients FROM model_metrics WHERE kind = 'segment' AND label IN ('frequent', 'occasional')",
])
def test_bank_activity_level_is_exactly_the_one_asked(sql):
    question, requirement = "Combien de clients fréquents à la banque ?", direct.parse("Combien de clients fréquents à la banque ?", "bank").requirement
    exposure = focus_exposure(BANK, requirement, question)
    with pytest.raises(SqlRejected, match="label_mismatch"):
        check_meaning(question, check_sql(sql, exposure), exposure, requirement)


@pytest.mark.parametrize("source, question, rows, comment", [
    ("amex", "Combien de clients AmEx y a-t-il ?", [[4]], "Clients : 4."), ("amex", "Taux de défaut AmEx", [[0.25]], "Taux : 0,25."),
    ("amex", "Nombre de relevés AmEx par mois", [["2018-03-01", 1]], "Relevés : 2018-03-01 = 1."),
    ("bank", "Combien de clients compte la banque ?", [[1]], "Clients : 1."), ("bank", "Combien d'opérations bancaires ?", [[1]], "Opérations : 1."),
])
def test_amex_and_bank_answers_never_call_the_llm(settings, source, question, rows, comment):  # noqa: F811
    llm = FakeLLM(frame=AssertionError("LLM appelé"))
    part = section(ask(settings.model_copy(update={"copilot_direct_queries": True}), question, llm), source)
    assert llm.kinds() == [] and part["query_origin"] == "code" and part["rows"] == rows and part["comment"] == comment


@pytest.mark.parametrize("question", ["Quel est le taux de churn chez AmEx ?", "Combien de clients AmEx ont résilié ?",
                                      "Probabilité de churn moyenne AmEx"])
def test_amex_churn_is_explained_and_never_answered_with_default(settings, question):  # noqa: F811
    llm = FakeLLM(frame=AssertionError("LLM appelé"))
    run = ask(settings, question, llm)
    part = section(run, "amex")
    assert llm.kinds() == [] and part["status"] == "error" and part["code"] == "amex_has_no_churn"
    assert run["error_code"] == "amex_has_no_churn" and run["error_message"] == part["message"]  # un refus voulu, pas une panne
    assert part["rows"] == [] and part["sql"] is None and "aucun churn" in part["message"] and "défaut de paiement" in part["message"]


@pytest.mark.parametrize("question, focused, asked", [
    ("Taux de churn chez Telco et AmEx", "AmEx", True), ("Churn de Telco et défaut de AmEx", "défaut de AmEx", False),
    ("Combien de clients AmEx à partir de 50 % de risque ?", "Combien de clients AmEx à partir de 50 % de risque ?", False),
])
def test_amex_churn_is_read_in_the_part_about_amex(question, focused, asked):
    assert direct.asks_amex_churn(question, focused) is asked


def test_amex_churn_out_of_scope_stays_refused(settings):  # noqa: F811
    run = ask(settings, "Quel est le taux de churn chez AmEx ?", FakeLLM(frame='{"intention": "analyse", "sources": ["amex"], '
              '"periode_debut": "", "periode_fin": "", "question_precision": ""}'), allowed=("telco",))
    assert run["result"]["outcome"] == "refused" and not run["result"].get("sections")


# --- Contrôles durcis : requêtes sûres qui répondaient à une autre question --------------------------

KKBOX = Exposure(source="kkbox", info={}, columns={
    "model_metrics": METRICS, "gold_kkbox_members": [*KEY_COLUMNS, ("registered_via", "integer")],
    "gold_kkbox_transactions": [*KEY_COLUMNS, ("transaction_date", "date"), ("actual_amount_paid", "integer")],
    "gold_kkbox_user_logs": [*KEY_COLUMNS, ("date", "date"), ("total_secs", "double precision")]}, kinds={"churn_probability": []})
CASES = {**PUBLISHED, "kkbox": KKBOX}


def verdict(source, question, sql):
    """Motif du refus, ou ``None`` si la requête du LLM est acceptée."""
    requirement = requested_scores(question)
    exposure = focus_exposure(CASES[source], requirement, question)
    try:
        check_meaning(question, check_sql(sql, exposure), exposure, requirement)
    except SqlRejected as exc:
        return exc.reason
    return None


def by(expression, table, name="periode"):
    return f"SELECT {expression} AS {name}, count(*) AS n FROM {table} GROUP BY {expression} ORDER BY 1"


DATED = [("bank", "opérations de la banque", "gold_bank_transactions", "transaction_date"),
         ("kkbox", "transactions KKBox", "gold_kkbox_transactions", "transaction_date"),
         ("kkbox", "logs KKBox", "gold_kkbox_user_logs", "date"), ("amex", "relevés AmEx", "gold_amex_statements", "s_2")]
FORMS = {"day": ("{c}", "CAST({c} AS date)", "date_trunc('day', {c})", "to_char({c}, 'YYYY-MM-DD')"),
         "month": ("date_trunc('month', {c})", "CAST(date_trunc('month', {c}) AS date)", "to_char({c}, 'YYYY-MM')"),
         "year": ("date_trunc('year', {c})", "EXTRACT(year FROM {c})", "to_char({c}, 'YYYY')")}
ASKED = {"day": "par jour", "month": "par mois", "year": "par an"}


@pytest.mark.parametrize("source, noun, table, column", DATED)
@pytest.mark.parametrize("asked", ASKED)
def test_grouping_is_exactly_the_period_asked(source, noun, table, column, asked):
    for grain, forms in FORMS.items():
        for form in forms:
            reason = verdict(source, f"Nombre de {noun} {ASKED[asked]}", by(form.format(c=column), table))
            assert reason == (None if grain == asked else "date_grain"), (asked, form)


@pytest.mark.parametrize("sql", [
    by("EXTRACT(month FROM transaction_date)", "gold_bank_transactions"),  # réunit janvier 2019 et janvier 2020
    by("to_char(transaction_date, 'MM')", "gold_bank_transactions"), by("date_trunc('week', transaction_date)", "gold_bank_transactions"),
    by("transaction_date + 1", "gold_bank_transactions"), by("account_type_code", "gold_bank_transactions"),
    # PostgreSQL lit ici la colonne, pas l'alias : le regroupement se fait par jour.
    "SELECT date_trunc('month', transaction_date) AS transaction_date, count(*) AS n FROM gold_bank_transactions GROUP BY transaction_date",
    "SELECT count(*) AS n FROM gold_bank_transactions GROUP BY date_trunc('month', transaction_date)",  # mois absent du résultat
    "SELECT d AS mois, count(*) AS n FROM (SELECT date_trunc('day', transaction_date) AS d FROM gold_bank_transactions) x GROUP BY d",
])
def test_unknown_grouping_form_is_refused(sql):
    assert verdict("bank", "Nombre d'opérations de la banque par mois", sql) in ("date_grain", "group_unrequested")


@pytest.mark.parametrize("sql", [
    "SELECT EXTRACT(year FROM transaction_date) AS an, EXTRACT(month FROM transaction_date) AS mois, count(*) AS n FROM gold_bank_transactions GROUP BY 1, 2",
    "SELECT date_trunc('month', transaction_date) AS mois, count(*) AS n FROM gold_bank_transactions GROUP BY mois ORDER BY mois",
    "SELECT date_trunc('month', transaction_date) AS mois, count(*) AS n FROM gold_bank_transactions GROUP BY 1",
])
def test_other_writings_of_the_month_are_accepted(sql):
    assert verdict("bank", "Nombre d'opérations de la banque par mois", sql) is None


@pytest.mark.parametrize("question, daily", [
    ("Nombre de transactions KKBox mois par mois", False), ("Transactions quotidiennes de KKBox, en nombre, par date", True),
    ("Évolution mensuelle du nombre de transactions KKBox", False), ("Nombre de transactions KKBox chaque jour", True),
])
def test_period_is_read_in_other_wordings(question, daily):
    day, month = by("transaction_date", "gold_kkbox_transactions"), by("date_trunc('month', transaction_date)", "gold_kkbox_transactions")
    assert verdict("kkbox", question, day if daily else month) is None
    assert verdict("kkbox", question, month if daily else day) == "date_grain"


def test_day_of_the_week_has_no_simple_period():
    assert verdict("kkbox", "Nombre de transactions KKBox par jour de la semaine", by("transaction_date", "gold_kkbox_transactions")) == "date_grain"


@pytest.mark.parametrize("source, question, sql", [
    ("bank", "Combien de clients à la banque ?", "SELECT count(*) AS n FROM gold_bank_customers WHERE customer_key IS NULL"),
    ("bank", "Combien de clients à la banque ?", "SELECT count(*) AS n FROM gold_bank_customers WHERE batch_id IS NULL"),
    ("bank", "Combien de clients à la banque ?", "SELECT count(*) AS n FROM gold_bank_customers WHERE batch_id = 'bank-r1'"),
    ("amex", "Combien de clients AmEx ?", "SELECT count(*) AS n FROM gold_amex_labels WHERE customer_key LIKE '%amex%'"),
    ("amex", "Combien de clients AmEx ?", "SELECT count(CASE WHEN customer_key IS NULL THEN 1 END) AS n FROM gold_amex_labels"),
    ("amex", "Combien de clients AmEx ?", "SELECT count(*) FILTER (WHERE customer_key IS NULL) AS n FROM gold_amex_labels"),
    ("amex", "Combien de clients AmEx ?", "SELECT count(*) AS n FROM (SELECT customer_key AS k FROM gold_amex_labels) x WHERE k IS NULL"),
    ("bank", "Combien de clients à la banque ?",
     "SELECT count(*) AS n FROM gold_bank_customers WHERE customer_key NOT IN (SELECT customer_key FROM gold_bank_transactions)"),
    ("bank", "Combien de clients à la banque ?",
     "SELECT count(*) AS n FROM gold_bank_customers WHERE customer_key IN (SELECT customer_key FROM gold_bank_transactions)"),
    ("bank", "Nombre d'opérations de la banque", "SELECT count(*) AS n FROM gold_bank_transactions t JOIN gold_bank_customers c "
     "ON t.customer_key = c.customer_key AND c.customer_key IS NULL"),
])
def test_key_filter_not_asked_is_refused(source, question, sql):
    assert verdict(source, question, sql) == "key_filter"


@pytest.mark.parametrize("sql", [
    "SELECT count(*) AS n FROM gold_bank_transactions t JOIN gold_bank_customers c ON t.customer_key = c.customer_key",
    "SELECT count(*) AS n FROM gold_bank_transactions t JOIN gold_bank_customers c ON t.customer_key = c.customer_key AND t.batch_id = c.batch_id",
    "SELECT count(*) AS n FROM gold_bank_transactions JOIN gold_bank_customers USING (customer_key)",
    "SELECT count(*) AS n FROM gold_bank_transactions WHERE customer_key IN (SELECT customer_key FROM gold_bank_customers)",
])
def test_key_joins_stay_allowed(sql):
    assert verdict("bank", "Nombre d'opérations de la banque", sql) is None


@pytest.mark.parametrize("question, sql", [
    ("Combien de clients de la banque n'ont pas d'activité récente ?", "SELECT count(*) AS n FROM gold_bank_customers"),
    ("Combien de clients inactifs à la banque ?", "SELECT count(DISTINCT customer_key) AS n FROM gold_bank_transactions"),
    ("Combien de clients fréquents à la banque ?", "SELECT count(*) AS n FROM gold_bank_customers"),
    ("Combien de clients actifs à la banque ?", "SELECT count(DISTINCT customer_key) AS n FROM gold_bank_transactions"),
    ("Combien de clients du segment ne sont pas fréquents à la banque ?",
     "SELECT count(*) AS n FROM model_metrics WHERE kind = 'segment' AND label = 'frequent'"),
])
def test_bank_activity_is_only_read_in_the_published_segment(question, sql):
    assert verdict("bank", question, sql) == "activity_segment_required"


@pytest.mark.parametrize("sql, reason", [
    ("SELECT count(DISTINCT customer_key) AS n FROM gold_kkbox_transactions", "count_rows"),
    ("SELECT count(*) AS n FROM gold_kkbox_user_logs", "event_table_missing"), ("SELECT count(*) AS n FROM gold_kkbox_transactions", None),
])
def test_named_rows_are_counted_in_their_own_table(sql, reason):
    assert verdict("kkbox", "Combien de transactions KKBox ?", sql) == reason


def test_every_new_refusal_gives_a_hint():
    assert {"date_grain", "key_filter", "activity_segment_required", "event_table_missing", "count_rows"} <= set(HINTS)
