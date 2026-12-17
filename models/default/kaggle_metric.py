"""Official AmEx ranking score, reported separately from calibration and PR-AUC."""

import numpy as np

W_DEFAULT = 1.0
W_NO_DEFAULT = 20.0
TOP_FRACTION = 0.04


def kaggle_amex_metric(labels, probabilities):
    """Average normalized weighted Gini and weighted top-4% default capture."""
    labels = np.asarray(labels, dtype="float64")
    probabilities = np.asarray(probabilities, dtype="float64")
    if labels.ndim != 1 or labels.shape != probabilities.shape or not labels.size:
        raise ValueError("Métrique AmEx : deux vecteurs non vides de même taille sont requis.")
    if not np.isin(labels, [0.0, 1.0]).all() or np.unique(labels).size != 2:
        raise ValueError("Métrique AmEx : les deux classes 0 et 1 sont requises.")
    if not np.isfinite(probabilities).all() or ((probabilities < 0) | (probabilities > 1)).any():
        raise ValueError("Métrique AmEx : les probabilités doivent être finies et comprises entre 0 et 1.")
    weights = np.where(labels == 1.0, W_DEFAULT, W_NO_DEFAULT)
    total_weight = weights.sum()
    positives = labels.sum()

    def weighted_gini(order):
        ordered_weights = weights[order]
        population = np.cumsum(ordered_weights) / total_weight
        lorenz = np.cumsum(labels[order] * ordered_weights) / positives
        return np.sum((lorenz - population) * ordered_weights)

    order = np.argsort(-probabilities, kind="stable")
    ideal = np.argsort(-labels, kind="stable")
    normalized_gini = float(weighted_gini(order) / weighted_gini(ideal))
    selected = np.cumsum(weights[order]) <= int(TOP_FRACTION * total_weight)
    capture = float(labels[order][selected].sum() / positives)
    return {
        "version": "kaggle_amex_metric_v2",
        "value": (normalized_gini + capture) / 2,
        "normalized_gini": normalized_gini,
        "top_fraction_default_capture": capture,
        "rows": len(labels),
        "positives": int(positives),
        "weights": {"default": W_DEFAULT, "no_default": W_NO_DEFAULT},
        "top_fraction": TOP_FRACTION,
        "prevalence": float(labels.mean()),
    }
