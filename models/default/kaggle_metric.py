"""Métrique Kaggle AmEx, publiée séparément des métriques de déséquilibre.

La compétition AmEx Default Prediction évalue l'ordonnancement des clients par une
somme pondérée des probabilités de défaut, pondérée par la cible réelle, puis normalisée
par la dérivée seconde du score : c'est la « Gini » AmEx du leaderboard. Les
pondérations officielles appliquées ici sont ``w_D = 4`` pour un client en défaut et
``w_N = 1`` pour un client sans défaut.

    M(x) = w_D * p(x) + w_N * (1 - p(x))
    D(x) = M(x)^2 * (1 - p(x)) + (1 - M(x))^2 * p(x)
    score = sum(D(x) * p(x)) / sum(D(x))

Le calcul est une fonction pure, testée sur des exemples analytiques. Ce n'est ni la
calibration ni la PR-AUC : la métrique mesure l'ordonnancement des clients à risque.
Elle est publiée à part et ne remplace aucune des métriques de déséquilibre.
"""

import numpy as np

#: Pondérations officielles de la compétition (défaut / non-défaut).
W_DEFAULT = 4.0
W_NO_DEFAULT = 1.0
#: Part du haut du classement suivie pour le lift (kernel public : 4 %).
TOP_FRACTION = 0.04


def kaggle_amex_metric(labels, probabilities):
    """Métrique Kaggle AmEx : ``sum(D * p) / sum(D)`` avec les pondérations officielles.

    ``labels`` : cible 0/1 (1 = défaut). ``probabilities`` : probabilité de défaut.
    Retourne un dict avec la valeur, les compteurs, le lift du top 4 % et la note.
    """
    labels = np.asarray(labels, dtype="float64")
    probabilities = np.asarray(probabilities, dtype="float64")
    if labels.shape != probabilities.shape or labels.size == 0:
        raise ValueError("Métrique AmEx : labels et probabilités de même taille non vide.")
    if not np.isin(labels, [0.0, 1.0]).all():
        raise ValueError("Métrique AmEx : cible 0/1 exigée.")
    if not np.isfinite(probabilities).all():
        raise ValueError("Métrique AmEx : probabilités finies exigées.")
    # Pondération selon la cible réelle : w_D pour les défauts, w_N sinon.
    weights = np.where(labels == 1.0, W_DEFAULT, W_NO_DEFAULT)
    weighted = weights * probabilities + (1.0 - weights) * (1.0 - probabilities)
    second = weighted ** 2 * (1.0 - probabilities) + (1.0 - weighted) ** 2 * probabilities
    total_second = float(np.sum(second))
    value = float(np.sum(second * probabilities) / total_second) if total_second > 0 else None
    order = np.argsort(-probabilities, kind="stable")
    top_n = max(1, int(round(TOP_FRACTION * len(labels))))
    top_default = float(labels[order[:top_n]].mean())
    prevalence = float(labels.mean())
    return {
        "version": "kaggle_amex_metric_v1",
        "value": value,
        "rows": int(len(labels)),
        "positives": int(labels.sum()),
        "weights": {"default": W_DEFAULT, "no_default": W_NO_DEFAULT},
        "top_fraction": TOP_FRACTION,
        "top_fraction_default_rate": top_default,
        "prevalence": prevalence,
        "top_fraction_lift": float(top_default / prevalence) if prevalence > 0 else None,
        "note": ("Somme pondérée des probabilités (w_D=4 pour le défaut, w_N=1 sinon), "
                 "normalisée par la dérivée seconde ; classement des clients. "
                 "Publiée séparément : ni calibration, ni PR-AUC."),
    }


def kaggle_amex_note():
    """Texte repris dans les rapports pour situer la métrique."""
    return ("Métrique Kaggle AmEx (pondérations officielles w_D=4 pour le défaut, w_N=1 pour le "
            "non-défaut, classement des clients) : publiée séparément ; ce n'est ni la "
            "calibration ni la PR-AUC.")
