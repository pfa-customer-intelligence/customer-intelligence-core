"""T34 : une question simple reçoit une requête du code ; au moindre mot non compris, elle va au LLM."""

import pytest

from app.agents.copilot import direct
from app.agents.copilot.exposure import Exposure
from app.agents.copilot.semantics import check_meaning, focus_exposure, requested_scores
from app.agents.copilot.sqlcheck import check_sql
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
    ("Combien de clients Telco ont quitté l’opérateur ?", f"SELECT count(DISTINCT g.customer_key) AS clients {CUSTOMERS} WHERE g.churn = 1"),
    ("Combien de clients ont résilié ?", f"SELECT count(DISTINCT g.customer_key) AS clients {CUSTOMERS} WHERE g.churn = 1"),
    ("Taux de churn observé par contrat", f"SELECT g.contract, avg(g.churn) AS taux {CUSTOMERS} GROUP BY g.contract ORDER BY g.contract"),
    ("Répartition des clients par moyen de paiement",
     f"SELECT g.payment_method, count(DISTINCT g.customer_key) AS clients {CUSTOMERS} GROUP BY g.payment_method ORDER BY g.payment_method"),
    ("Combien de clients ont plus de 48 mois d'ancienneté ?",
     f"SELECT count(DISTINCT g.customer_key) AS clients {CUSTOMERS} WHERE g.tenure_in_months > 48"),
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
