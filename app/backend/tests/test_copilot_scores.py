"""A28-11 : une question sur un score lit le bon ``kind`` de ``model_metrics``, ou échoue sans résultat."""

import json

import pytest

from app.agents.copilot.exposure import Exposure
from app.agents.copilot.semantics import check_meaning, focus_exposure, mentions_period, requested_scores
from app.agents.copilot.sqlcheck import SqlRejected, check_sql
from app.agents.copilot.text import describe_objects, mentioned_sources, sql_messages, validate_comment, wrong_unit
from tests.test_t20 import FakeLLM, ask, copilot_gold, frame, section, settings  # noqa: F401  (fixtures)

LABELS = ["high_risk_high_value", "high_risk_low_value", "low_risk_high_value", "low_risk_low_value", "unscored"]
METRICS = [("customer_key", "varchar"), ("batch_id", "varchar"), ("source", "varchar"), ("kind", "varchar"), ("value", "double"), ("label", "varchar")]
TELCO = Exposure(source="telco", info={}, columns={
    "gold_telco_customers": [("customer_key", "varchar"), ("contract", "varchar"), ("tenure_in_months", "integer"),
                             ("monthly_charge", "double"), ("churn", "integer"), ("payment_method", "varchar")],
    "model_metrics": METRICS, "indicator_dictionary": [("title", "varchar"), ("source", "varchar")]},
    kinds={"churn_probability": ["0", "1"], "survival_3m": [], "survival_6m": [], "survival_12m": [], "revenue_clv": [],
           "segment": ["fidele", "nouveau"], "risk_value_segment": LABELS},
    values={"contract": ["Month-to-Month", "One Year", "Two Year"]})


@pytest.mark.parametrize("question, groups", [
    ("Quel est le score de résiliation moyen ?", (("churn_probability",),)),
    ("Risque de départ prédit par contrat", (("churn_probability",),)),
    ("Survie à douze mois", (("survival_12m",),)),
    ("Survie à 1 an", (("survival_12m",),)),
    ("Survie moyenne des clients", (("survival_3m", "survival_6m", "survival_12m"),)),
    ("Survie à 9 mois", (("survival_9m",),)),
    ("Valeur vie moyenne", (("revenue_clv",),)),
    ("CLV de marge", (("margin_clv",),)),
    ("Clients de risque élevé et de faible valeur", (("risk_value_segment",),)),
    ("Nombre de clients par segment", (("segment",),)),
    ("CLV par segment risque / valeur", (("risk_value_segment",), ("revenue_clv",))),
    ("Probabilité de défaut moyenne", (("default_probability",),)),
    # Observé : la table Gold, pas un score.
    ("Taux de churn observé par contrat", ()), ("Combien de clients sont partis ?", ()), ("Taux de défaut à 120 jours", ()),
    ("Ancienneté moyenne", ()),
])
def test_the_code_names_the_requested_score(question, groups):
    assert requested_scores(question).groups == groups


def check(question, sql, exposure=TELCO):
    requirement = requested_scores(question)
    focused = focus_exposure(exposure, requirement, question)
    checked = check_sql(sql, focused)
    check_meaning(question, checked, focused, requirement)
    return checked


MEAN = "Score de churn moyen"
ACCEPTED = [
    (MEAN, "SELECT avg(value) AS score FROM model_metrics WHERE kind = 'churn_probability'"),
    ("Survie moyenne à 3, 6 et 12 mois", "SELECT kind, avg(value) AS survie FROM model_metrics WHERE kind IN ('survival_3m', 'survival_6m', "
     "'survival_12m') GROUP BY kind"),
    ("Clients par segment risque / valeur", "SELECT label, count(*) AS n FROM model_metrics WHERE kind = 'risk_value_segment' GROUP BY 1"),
    ("Combien de clients à fort risque et forte valeur ?", "SELECT count(*) AS n FROM model_metrics WHERE kind = 'risk_value_segment' "
     "AND label = 'high_risk_high_value'"),
    ("Combien de clients ont un score de churn supérieur à 70 % ?", "SELECT count(*) AS n FROM model_metrics WHERE kind = "
     "'churn_probability' AND value > 0.7"),
    ("Score de churn moyen par contrat", "SELECT g.contract, avg(m.value) AS s FROM model_metrics m JOIN gold_telco_customers g ON "
     "m.customer_key = g.customer_key WHERE m.kind = 'churn_probability' GROUP BY g.contract"),
    ("Combien de clients ont une CLV ?", "SELECT count(value) AS n FROM model_metrics WHERE kind = 'revenue_clv'"),
    ("Taux de churn observé par contrat", "SELECT contract, avg(churn) AS taux FROM gold_telco_customers GROUP BY contract"),
    ("Combien de clients ont au moins 24 mois d'ancienneté ?", "SELECT count(*) AS n FROM gold_telco_customers WHERE tenure_in_months >= 24"),
]


@pytest.mark.parametrize("question, sql", ACCEPTED)
def test_faithful_query_is_accepted(question, sql):
    assert check(question, sql).objects


REFUSED = [
    (MEAN, "SELECT avg(value) FROM model_metrics", "kind_missing"),
    (MEAN, "SELECT avg(value) FROM model_metrics WHERE kind = 'survival_3m'", "kind_not_requested"),
    (MEAN, "SELECT avg(value) FROM model_metrics WHERE kind = 'churn_probability' OR kind = 'survival_3m'", "kind_missing"),
    (MEAN, "SELECT avg(value) FROM model_metrics WHERE NOT kind = 'churn_probability'", "kind_missing"),
    (MEAN, "SELECT sum(value) FROM model_metrics WHERE kind = 'churn_probability'", "avg_missing"),
    (MEAN, "SELECT label, avg(value) FROM model_metrics WHERE kind = 'churn_probability' GROUP BY label", "group_unrequested"),
    (MEAN, "SELECT avg(value) FROM model_metrics WHERE kind = 'churn_probability' AND value > 0.5", "threshold_invented"),
    (MEAN, "SELECT round(avg(value)) FROM model_metrics WHERE kind = 'churn_probability'", "rounding"),
    ("Survie moyenne", "SELECT avg(value) FROM model_metrics WHERE kind IN ('survival_3m', 'survival_6m')", "kinds_mixed"),
    ("Combien de clients ont une CLV ?", "SELECT count(*) FROM model_metrics WHERE kind = 'revenue_clv'", "count_without_score"),
    ("Combien de clients ont un score de churn supérieur à 70 % ?", "SELECT count(value) FROM model_metrics WHERE kind = 'churn_probability'",
     "threshold_missing"),
    ("Combien de clients ont un score de churn supérieur à 70 % ?", "SELECT count(value) FROM model_metrics WHERE kind = 'churn_probability' "
     "AND value < 0.7", "comparison_direction"),
    ("Combien de clients à fort risque et forte valeur ?", "SELECT count(*) FROM model_metrics WHERE kind = 'risk_value_segment' AND "
     "label = 'low_risk_high_value'", "label_mismatch"),
    ("Combien de clients à fort risque et forte valeur ?", "SELECT count(*) FROM model_metrics WHERE kind = 'risk_value_segment'", "label_mismatch"),
    ("Combien de clients ont un risque de churn élevé ?", "SELECT count(value) FROM model_metrics WHERE kind = 'churn_probability'", "level_missing"),
    ("Clients par segment risque / valeur", "SELECT count(*) AS n FROM model_metrics WHERE kind = 'risk_value_segment'", "group_missing"),
    ("Score de churn moyen par contrat", "SELECT contract, avg(value) FROM model_metrics CROSS JOIN gold_telco_customers WHERE kind = "
     "'churn_probability' GROUP BY contract", "join_key"),
    # Données observées.
    ("Combien de clients par contrat ?", "SELECT payment_method, count(*) FROM gold_telco_customers GROUP BY payment_method", "group_unrequested"),
    ("Combien de clients par contrat ?", "SELECT contract, count(*) FROM gold_telco_customers WHERE churn = 1 GROUP BY contract", "filter_unrequested"),
    ("Combien de clients par contrat ?", "SELECT contract, count(*) FROM gold_telco_customers WHERE payment_method IS NOT NULL GROUP BY contract",
     "filter_unrequested"),
    ("Combien de clients par contrat ?", "SELECT contract, avg(tenure_in_months) FROM gold_telco_customers GROUP BY contract", "count_missing"),
    ("Combien de clients au contrat Mensuel ?", "SELECT count(*) FROM gold_telco_customers WHERE contract = 'Mensuel'", "unknown_value"),
    ("Combien de clients ont plus de 24 mois d'ancienneté ?", "SELECT count(*) FROM gold_telco_customers WHERE tenure_in_months >= 24",
     "comparison_direction"),
    ("Combien de clients sont partis ?", "SELECT count(*) FROM gold_telco_customers", "column_missing"),
    ("Combien de clients ?", "SELECT count(DISTINCT contract) FROM gold_telco_customers", "count_distinct_customers"),
]


@pytest.mark.parametrize("question, sql, reason", REFUSED)
def test_unfaithful_query_is_refused(question, sql, reason):
    with pytest.raises(SqlRejected) as refused:
        check(question, sql)
    assert refused.value.reason == reason


def test_a_score_question_only_sees_the_score_view_and_an_observed_one_never_does():
    question = "Score de churn moyen"
    focused = focus_exposure(TELCO, requested_scores(question), question)
    assert set(focused.columns) == {"model_metrics"} and focused.only_kinds == ("churn_probability",)
    with pytest.raises(SqlRejected) as refused:
        check_sql("SELECT avg(churn) FROM gold_telco_customers", focused)
    assert refused.value.reason == "unknown_object"
    question = "Taux de churn observé"
    assert set(focus_exposure(TELCO, requested_scores(question), question).columns) == {"gold_telco_customers"}


def test_prompt_lists_the_imposed_kinds_and_their_labels():
    question = "Clients par segment risque / valeur"
    requirement = requested_scores(question)
    focused = focus_exposure(TELCO, requirement, question)
    kinds = describe_objects(focused, None, requirement)["score_impose"]["kinds"]
    assert list(kinds) == ["risk_value_segment"] and all(label in kinds["risk_value_segment"] for label in LABELS)
    messages = sql_messages(question, focused, None, 6000, ["kind_missing"], requirement)
    assert "WHERE kind = '<kind imposé>'" in messages[1]["content"]


@pytest.mark.parametrize("comment, question, columns, wrong", [
    ("L'ancienneté moyenne est de 32,39 années.", "Ancienneté moyenne", {"tenure_in_months"}, True),
    ("L'ancienneté moyenne est de 32,39 mois.", "Ancienneté moyenne", {"tenure_in_months"}, False),
    ("La durée est de 30 mois.", "Durée du forfait", {"payment_plan_days"}, True),
    ("La survie à 6 mois vaut 0,75.", "Survie moyenne", {"value", "survival_6m"}, False),
    ("La survie à 6 ans vaut 0,75.", "Survie à 6 mois", {"value", "survival_6m"}, True),
    ("Il y a 12 clients de plus de 48 mois.", "Clients de plus de 48 mois d'ancienneté", {"customer_key"}, False),
])
def test_a_duration_keeps_the_unit_of_the_data(comment, question, columns, wrong):
    assert wrong_unit(comment, question, columns, "telco") is wrong
    if wrong:
        assert "wrong_unit" in validate_comment(json.dumps({"commentaire": comment}), [[32.39]], "telco", False, question, columns)[1]


def test_period_is_only_applied_when_the_question_gives_one():
    assert mentions_period("Transactions de février 2017") and mentions_period("Relevés du 2018-03-01")
    assert not mentions_period("Survie à 12 mois") and not mentions_period("Score de churn moyen")


def test_other_kinds_are_unreadable_and_failure_shows_no_result(settings):  # noqa: F811
    # Le gold de test ne publie que revenue_clv (120,5) pour Telco.
    good = "SELECT avg(value) AS clv FROM model_metrics WHERE kind = 'revenue_clv'"
    bad = "SELECT avg(monthly_charge) AS clv FROM gold_telco_customers"
    llm = FakeLLM(frame=frame("ambigu", ["telco"]), sql=[bad, good], comment="La valeur moyenne vaut 120,5.")
    item = section(ask(settings, "CLV moyenne des clients Telco", llm), "telco")
    assert item["rows"] == [[120.5]] and llm.kinds().count("sql") == 2
    run = ask(settings, "CLV moyenne des clients Telco", FakeLLM(frame=frame(sources=["telco"]), sql=good.replace("avg(value)", "sum(value)")))
    item = section(run, "telco")
    assert run["error_code"] == "answer_unverified" and item["rows"] == [] and item["sql"] is None and item["comment"] is None
    llm = FakeLLM(frame=frame(sources=["telco"]))
    run = ask(settings, "Survie moyenne à 3 mois des clients Telco", llm)
    assert run["error_code"] == "indicator_unavailable" and "sql" not in llm.kinds()


def test_useless_order_of_a_single_row_is_removed():
    checked = check(MEAN, "SELECT avg(value) AS s FROM model_metrics WHERE kind = 'churn_probability' ORDER BY value")
    assert "ORDER BY" not in checked.render("postgres")
    ranked = "SELECT contract, count(*) AS n FROM gold_telco_customers GROUP BY contract ORDER BY n"
    assert "ORDER BY" in check("Combien de clients par contrat ?", ranked).render("postgres")


def test_a_bank_payment_method_is_not_the_bank_source():
    assert mentioned_sources("Clients Telco qui paient par carte bancaire, cartes bancaires ou virement bancaire") == {"telco"}
    assert mentioned_sources("Opérations bancaires par mois") == {"bank"}
