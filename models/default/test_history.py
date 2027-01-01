"""Variables AmEx v2 sur des relevés synthétiques : valeurs recalculées en Python, absences, indépendance entre clients."""

import datetime as dt
import json
import math
import statistics

import numpy as np
import pandas as pd
import pytest

from .contract import CATEGORICAL_FEATURES, FEATURES, NUMERIC_FEATURES
from .history import (
    CATEGORICAL_V2, FAMILIES, FEATURES_V2, bounds, build_matrix, compute, connect, encode, fit_categories,
)

COUNTS = {"a": 1, "b": 2, "c": 5, "d": 13, "e": 3, "f": 7}


def statements(counts=COUNTS, seed=3):
    """Relevés dans le désordre, avec des valeurs absentes."""
    rng, rows = np.random.default_rng(seed), []
    for client, count in counts.items():
        days = np.cumsum(rng.integers(20, 40, count))
        for day in days:
            values = rng.normal(size=len(NUMERIC_FEATURES)).astype("float32")
            values[rng.random(len(values)) < 0.3] = np.nan
            rows.append({"source": "amex", "is_synthetic": False, "customer_ID": client,
                         "S_2": dt.date(2017, 3, 1) + dt.timedelta(days=int(day)),
                         **{name: None if np.isnan(value) else float(value) for name, value in zip(NUMERIC_FEATURES, values)},
                         **{name: rng.choice(["0", "1", "2", None]) for name in CATEGORICAL_FEATURES}})
    frame = pd.DataFrame(rows).sample(frac=1, random_state=seed)
    return frame.astype({name: "float32" for name in NUMERIC_FEATURES})


def run(frame, folder, groups=3):
    folder.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(folder / "releves.parquet", index=False)
    compute(folder / "releves.parquet", folder / "groupes", groups)
    return pd.concat([pd.read_parquet(path) for path in sorted((folder / "groupes").glob("*.parquet"))]).set_index("customer_key")


def by_hand(rows):
    """Une ligne de variables recalculée en Python simple, relevé par relevé."""
    rows = sorted(rows, key=lambda row: row["S_2"])
    days = [row["S_2"] for row in rows]
    gaps = [(after - before).days for before, after in zip(days, days[1:])]
    out = {"n_statements": len(rows), "days_covered": (days[-1] - days[0]).days,
           "mean_days_between": sum(gaps) / len(gaps) if gaps else None, "last_days_between": gaps[-1] if gaps else None}
    for name in NUMERIC_FEATURES:
        values = [None if row[name] is None or math.isnan(row[name]) else row[name] for row in rows]
        known, last, first = [value for value in values if value is not None], values[-1], values[0]
        mean = sum(known) / len(known) if known else None
        out |= {f"{name}_last": last, f"{name}_first": first, f"{name}_mean": mean,
                f"{name}_std": statistics.stdev(known) if len(known) > 1 else None,
                f"{name}_min": min(known, default=None), f"{name}_max": max(known, default=None),
                f"{name}_last_minus_mean": last - mean if last is not None and len(rows) > 1 else None,
                f"{name}_last_minus_first": last - first if None not in (last, first) and len(rows) > 1 else None}
    for name in CATEGORICAL_FEATURES:
        values = [None if pd.isna(row[name]) else row[name] for row in rows]
        out |= {f"{name}_last": values[-1], f"{name}_distinct": len({value for value in values if value is not None})}
    return out


def test_feature_list():
    assert len(FEATURES_V2) == len(set(FEATURES_V2)) == 177 * 8 + 11 * 2 + 4
    assert set(FAMILIES["dernier relevé"]) == {"n_statements", *(f"{name}_last" for name in FEATURES)}
    assert not {"target", "partition", "customer_ID", "S_2"} & set(FEATURES_V2)


def test_values_match_a_plain_calculation(tmp_path):
    frame = statements()
    result = run(frame, tmp_path)
    assert list(result.index) == [f"amex:{client}" for client in COUNTS]
    assert set(result.columns) == {"prediction_at", *FEATURES_V2}
    for client, rows in frame.groupby("customer_ID"):
        expected, found = by_hand(rows.to_dict("records")), result.loc[f"amex:{client}"]
        assert pd.Timestamp(found["prediction_at"]).date() == rows["S_2"].max()
        for name in FEATURES_V2:
            if expected[name] is None:
                assert pd.isna(found[name]), (client, name)
            elif name in CATEGORICAL_V2:
                assert found[name] == expected[name]
            else:
                assert found[name] == pytest.approx(expected[name], rel=1e-5, abs=1e-6), (client, name)


def test_single_statement_has_no_deviation_nor_change(tmp_path):
    only = run(statements(), tmp_path).loc["amex:a"]
    assert only["n_statements"] == 1 and only["days_covered"] == 0
    assert only[["mean_days_between", "last_days_between"]].isna().all()
    for name in NUMERIC_FEATURES:
        assert only[[f"{name}_std", f"{name}_last_minus_mean", f"{name}_last_minus_first"]].isna().all()


def test_a_client_does_not_depend_on_the_others(tmp_path):
    frame = statements()
    full = run(frame, tmp_path / "tous")
    for client in ("b", "d"):
        alone = run(frame[frame["customer_ID"].eq(client)], tmp_path / client, groups=1)
        pd.testing.assert_frame_equal(alone, full.loc[alone.index])
    others = frame.copy()
    others.loc[~others["customer_ID"].eq("d"), list(NUMERIC_FEATURES)] = 1e6
    pd.testing.assert_frame_equal(run(others, tmp_path / "modifie").loc[["amex:d"]], full.loc[["amex:d"]])


def test_groups_cover_every_client_once(tmp_path):
    frame = statements()
    one, many = run(frame, tmp_path / "un", 1), run(frame, tmp_path / "six", 6)
    pd.testing.assert_frame_equal(one, many)
    with connect() as connection:
        assert bounds(connection, tmp_path / "un" / "releves.parquet", 3) == ["a", "c", "e"]


def test_matrix_learns_categories_on_training_only(tmp_path):
    frame = statements()
    name = CATEGORICAL_FEATURES[0]
    frame.loc[frame["customer_ID"].eq("f"), name] = "jamais vue"
    table = run(frame, tmp_path)
    clients = pd.DataFrame({"customer_key": [f"amex:{client}" for client in COUNTS], "target": [0, 1, 0, 1, 0, 1],
                            "partition": ["train", "train", "train", "validation", "test", "test"]})
    clients.sample(frac=1, random_state=1).to_parquet(tmp_path / "clients.parquet")
    description = build_matrix(tmp_path / "groupes", tmp_path / "clients.parquet", tmp_path / "matrice")
    matrix, column = np.load(tmp_path / "matrice" / "matrice.npy"), FEATURES_V2.index(f"{name}_last")
    assert matrix.dtype == "float32" and matrix.shape == (6, len(FEATURES_V2))
    assert "jamais vue" not in description["categories"][f"{name}_last"] and np.isnan(matrix[5, column])
    numeric = [feature for feature in FEATURES_V2 if feature not in CATEGORICAL_V2]
    np.testing.assert_array_equal(matrix[:, [FEATURES_V2.index(feature) for feature in numeric]], table[numeric].to_numpy("float32"))
    with np.load(tmp_path / "matrice" / "clients.npz") as kept:
        assert kept["target"].tolist() == [0, 1, 0, 1, 0, 1]
    assert json.loads((tmp_path / "matrice" / "description.json").read_text())["rows"] == 6


def test_encoding_keeps_missing_values():
    values = {name: np.array(["b", None, "a", "z"], dtype=object) for name in CATEGORICAL_V2}
    categories = fit_categories(values, np.array([True, True, True, False]))[CATEGORICAL_V2[0]]
    assert categories == ["a", "b"]
    np.testing.assert_array_equal(encode(values[CATEGORICAL_V2[0]], categories), np.array([1, np.nan, 0, np.nan], dtype="float32"))
