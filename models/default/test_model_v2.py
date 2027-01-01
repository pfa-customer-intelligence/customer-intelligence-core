"""Modèle AmEx v2 : métriques, plis, critère d'adoption, SHAP et scores sur des données synthétiques."""

import json

import numpy as np
import pandas as pd
import pytest
from sklearn.metrics import average_precision_score, roc_auc_score

from . import model_v2
from .history import FAMILIES, FEATURE_VERSION_V2, FEATURES_V2
from .model_v2 import (
    Ranking, adoption, bootstrap_difference, calibration, contributions, family_steps, fit, folds, load_config, margin,
    measure, net_gain, score, sigmoid, strongest, take, top_capture, training_rows, trial_settings,
)

SMALL = {"xgboost": {"max_depth": 3, "learning_rate": 0.3, "max_bin": 64}, "lightgbm": {"num_leaves": 7, "learning_rate": 0.3, "min_data_in_leaf": 5}}


def data(rows=600, seed=0):
    rng = np.random.default_rng(seed)
    matrix = rng.normal(size=(rows, len(FEATURES_V2))).astype("float32")
    matrix[rng.random(matrix.shape) < 0.1] = np.nan
    target = (np.nan_to_num(matrix[:, 1]) + rng.normal(size=rows) > 0.6).astype("int8")
    partition = np.array(["train", "train", "train", "validation", "test"])[np.arange(rows) % 5]
    return {"matrix": matrix, "target": target, "partition": partition, "key": np.array([f"amex:{i:04d}" for i in range(rows)])}


def test_amex_metric_hand_example():
    # Classement : défaut, sain, défaut, sain. Poids 1, 20, 1, 20, total 42.
    # 4 % de 42 = 1,68, arrondi à 1 : seul le premier client tient dans la limite, 1 défaut sur 2, donc D = 0,5.
    # Gini : défauts cumulés 1/2, 1/2, 1, 1 moins poids cumulés 1/42, 21/42, 22/42, 1, multipliés par les poids :
    # 20/42 + 0 + 20/42 + 0 = 40/42. Classement parfait (poids 1, 1, 20, 20) : 20/42 + 40/42 + 20 x 20/42 = 460/42.
    y, p = np.array([1, 0, 1, 0]), np.array([0.9, 0.8, 0.7, 0.1])
    assert Ranking(y, p).amex() == pytest.approx(0.5 * (40 / 460 + 0.5))
    assert Ranking(y, np.array([0.9, 0.2, 0.8, 0.1])).amex() == pytest.approx(0.5 * (1 + 0.5))


def test_weighted_ranking_equals_repeated_rows():
    rng = np.random.default_rng(1)
    y, p, w = rng.integers(0, 2, 300), np.round(rng.random(300), 2), rng.integers(0, 4, 300)
    precision, roc = Ranking(y, p).average_precision_and_roc(w)
    many_y, many_p = np.repeat(y, w), np.repeat(p, w)
    assert (precision, roc) == (pytest.approx(average_precision_score(many_y, many_p)), pytest.approx(roc_auc_score(many_y, many_p)))
    spread = rng.permutation(300) / 300
    assert Ranking(y, spread).amex(np.ones(300)) == pytest.approx(Ranking(y, spread).amex())


def test_measure_and_capture():
    y, p = np.array([1, 1, 0, 0, 0, 0, 0, 0, 0, 0] * 10), np.tile(np.linspace(0.95, 0.05, 10), 10)
    result = measure(y, p, 0.8)
    assert result["precision"] == result["recall"] == result["f1"] == 1 and result["captured_top_10"] == pytest.approx(0.5)
    assert top_capture(y, np.full(100, 0.3), 0.05) == pytest.approx(0.05)
    assert calibration(y, y.astype(float))["ece"] == 0
    assert "churn" not in json.dumps(result)


def test_bootstrap_and_adoption():
    rng = np.random.default_rng(2)
    y = rng.integers(0, 2, 2000)
    good, bad = np.clip(y * 0.5 + rng.random(2000) * 0.5, 0, 1), rng.random(2000)
    difference = bootstrap_difference(y, good, bad, 0.5, 0.5, draws=50)
    assert difference["average_precision"]["low"] > 0 and difference["brier"]["high"] < 0
    same = bootstrap_difference(y, good, good, 0.5, 0.5, draws=20)
    assert all(same[name]["difference"] == 0 for name in ("average_precision", "brier", "amex_metric"))
    report = lambda low, new, old: {"difference_v2_v1": {"average_precision": {"low": low}},
                                    "models": {"v2": {"test": {"brier": new}}, "v1": {"test": {"brier": old}}}}
    assert adoption(report(0.001, 0.06, 0.07))["adopted"]
    assert not adoption(report(-0.001, 0.06, 0.07))["adopted"] and not adoption(report(0.001, 0.08, 0.07))["adopted"]


def test_net_gain_needs_every_fold():
    assert net_gain([0.902, 0.901, 0.903], [0.9, 0.9, 0.9])
    assert not net_gain([0.91, 0.91, 0.8999], [0.9, 0.9, 0.9])
    assert not net_gain([0.9002, 0.9002, 0.9002], [0.9, 0.9, 0.9])


def test_choices_read_training_rows_only():
    clients = data()
    rows = training_rows(clients)
    assert set(clients["partition"][rows]) == {"train"} and len(training_rows(clients, 100)) == 100
    measured = []
    for fitting, stopping, held in folds(clients["target"], rows):
        assert not set(fitting) & set(stopping) and not set(held) & (set(fitting) | set(stopping))
        assert {*fitting, *stopping, *held} == set(rows)
        measured += held.tolist()
    assert sorted(measured) == rows.tolist()


def test_families_are_nested():
    sizes = [len(names) for names in family_steps().values()]
    assert sizes == [189, 189 + 177 * 4, len(FEATURES_V2)] and list(family_steps()) == list(FAMILIES)


@pytest.mark.parametrize("algorithm", model_v2.ALGORITHMS)
def test_models_stop_early_and_shap_rebuilds_the_margin(algorithm):
    clients = data()
    x, y = clients["matrix"][:, :20], clients["target"]
    model, kept, stopped = fit(algorithm, SMALL[algorithm], lambda: (x[:400], y[:400]), lambda: (x[400:], y[400:]), rounds=400)
    assert stopped and 0 < kept < 400
    shap = contributions(algorithm, model, x)
    assert shap.shape == (600, 21)
    np.testing.assert_allclose(shap.sum(axis=1), margin(algorithm, model, x), atol=1e-4)


def test_take_copies_requested_cells():
    matrix = np.arange(50, dtype="float32").reshape(10, 5)
    np.testing.assert_array_equal(take(matrix, np.array([1, 7]), [4, 0]), [[9, 5], [39, 35]])


def test_strongest_contributions_are_sorted():
    top = json.loads(strongest(np.array([[0.1, -3.0, 2.0]]), ["a", "b", "c"], 2)[0])
    assert list(top.items()) == [("b", -3.0), ("c", 2.0)]


def test_trials_stay_in_the_announced_space():
    for algorithm in model_v2.ALGORITHMS:
        first, again = (trial_settings(algorithm, np.random.default_rng(5)) for _ in range(2))
        assert first == again and first["learning_rate"] == 0.1


@pytest.mark.parametrize("algorithms", [["xgboost"], ["xgboost", "lightgbm"]])
def test_scores_keep_ten_contributions(tmp_path, monkeypatch, algorithms):
    monkeypatch.setattr(model_v2, "FEATURES_V2", FEATURES_V2)
    clients, names = data(300), family_steps()["dernier relevé"]
    folder, models = tmp_path / "matrice", tmp_path / "modele"
    folder.mkdir(), models.mkdir()
    np.save(folder / "matrice.npy", clients["matrix"])
    np.savez(folder / "clients.npz", **{name: clients[name] for name in ("key", "partition", "target")})
    (folder / "description.json").write_text(json.dumps({"feature_version": FEATURE_VERSION_V2, "features": list(FEATURES_V2), "categories": {}}))
    pd.DataFrame({"customer_key": clients["key"], "prediction_at": pd.Timestamp("2018-03-31")}).sample(frac=1, random_state=0).to_parquet(tmp_path / "clients.parquet")
    x = clients["matrix"][:, model_v2.columns_of(names)]
    for algorithm in algorithms:
        fit(algorithm, SMALL[algorithm], lambda: (x[:200], clients["target"][:200]), lambda: (x[200:], clients["target"][200:]), rounds=200)[0].save_model(
            str(model_v2.model_path(models, algorithm)))
    metadata = {"source": "amex", "data_origin": "synthetic", "feature_version": FEATURE_VERSION_V2, "models": algorithms, "features": names,
                "threshold": 0.4, "model_version": "essai", "decision_config": {"decision_version": "d", "fingerprint": "f"},
                "model_sha256": {algorithm: model_v2.file_digest(model_v2.model_path(models, algorithm)) for algorithm in algorithms}}
    (models / "model_metadata.json").write_text(json.dumps(metadata))
    report = score(folder, tmp_path / "clients.parquet", models, tmp_path / "scores.parquet", batch=128)
    scored = pd.read_parquet(tmp_path / "scores.parquet")
    assert report["rows"] == len(scored) == 300 and scored["customer_key"].tolist() == clients["key"].tolist()
    assert not [name for name in scored.columns if name.startswith("shap_") and name not in ("shap_base_log_odds", "shap_top")]
    assert scored["shap_top"].map(lambda text: len(json.loads(text))).eq(10).all()
    expected = sigmoid(model_v2.mean_margin(model_v2.read_models(models, algorithms), x))
    np.testing.assert_allclose(scored["probability"], expected, atol=1e-6)
    assert report["shap_max_gap"] < 1e-3 and scored["risk_class"].eq(scored["probability"] >= 0.4).all()
    metadata["model_sha256"][algorithms[0]] = "autre"
    (models / "model_metadata.json").write_text(json.dumps(metadata))
    with pytest.raises(ValueError, match="empreinte"):
        score(folder, tmp_path / "clients.parquet", models, tmp_path / "autres.parquet")


def test_frozen_configuration_matches_the_code(tmp_path):
    if not model_v2.CONFIG_PATH.exists():
        pytest.skip("configuration pas encore figée")
    config = load_config()
    assert model_v2.config_features(config) == family_steps()[config["families"][-1]]
    (tmp_path / "autre.json").write_text(json.dumps({**config, "max_rounds": 10}))
    with pytest.raises(ValueError, match="diffèrent"):
        load_config(tmp_path / "autre.json")
