"""Règles de segmentation TTRS versionnées (règles, seuils, motifs d'affectation).

Une affectation est un couple ``(segment, motif)`` calculé par des règles explicites et
versionnées. Chaque affectation référence la règle (``rule_version``), le seuil
``frequent_count`` de la règle comportementale, la source, l'origine, le lot, la date
d'observation et le motif.

## Règle comportementale `bank_activity_v1`

Fenêtre : ``window_days = 30`` jours d'activité **antérieurs** à ``as_of``, ``as_of``
exclu : ``[as_of - 30 jours, as_of)``. Les mesures portent sur les opérations datées
``< as_of`` :

| Mesure | Définition |
| --- | --- |
| `last_transaction_date` | Dernière date d'opération connue avant ``as_of`` (toutes dates) |
| `recency_days` | ``as_of - last_transaction_date`` en jours (nul si aucun historique) |
| `operations_30d` | Nombre d'opérations dans la fenêtre (0 si historique connu sans opération récente) |
| `active_days_30d` | Jours distincts avec au moins une opération dans la fenêtre |
| `categories_30d` | Catégories de commerçant distinctes (``merchant_category_code``) dans la fenêtre |
| `history_days` | Jours écoulés entre la première opération connue et ``as_of`` |

Segments, par ordre de priorité :

| Segment | Motif (`segment_reason`) | Condition |
| --- | --- | --- |
| `no_history` | `no_history_before_as_of` | Aucune opération datée ``< as_of`` dans le lot |
| `no_recent_activity` | `no_operation_in_window` | Historique connu, aucune opération dans la fenêtre |
| `frequent` | `operations_at_least_threshold` | ``operations_30d >= frequent_count`` (seuil retenu : 5) |
| `occasional` | `operations_below_threshold` | 1 à ``frequent_count - 1`` opérations dans la fenêtre |

Un client **observé sans activité récente** (``no_recent_activity``) est distinct d'un
client **sans historique disponible avant la date** (``no_history``) : le premier a des
mesures nulles ou renseignées (récence > fenêtre, opérations = 0), le second a des mesures
**nulles** (jamais de zéros artificiels pour ``operations_30d``, ``active_days_30d``,
``categories_30d``, ``recency_days``). L'absence d'activité n'est pas une résiliation.

**Population éligible à `as_of`** : clients du registre TTRS (``bank_customers``, clés
``bank:ttrs:<party_rk>``, ``source = 'bank'``) **observés avant ``as_of``** (au moins une
opération datée ``< as_of`` dans le lot, ou `first_seen_date` fourni par le registre) ;
un client vu pour la première fois à ou après ``as_of`` est **hors population**
(``eligible = false``, motif ``observed_after_as_of`` ou ``no_observation``). Les clients
du registre sans aucune opération dans le lot mais avec une date de première observation
antérieure restent éligibles (``no_history``).

Le contrat des sorties et le rapport sont décrits dans ``docs/contracts/segmentation-v1.md``.
"""

import hashlib
import json
from dataclasses import dataclass, field

RULE_VERSION = "bank_activity_v1"
#: Seuils comparés par défaut (règle comportementale) autour du seuil initial de 5.
DEFAULT_THRESHOLD = 5
THRESHOLD_GRID = (3, 4, 5, 6, 7, 8, 10)
#: Longueur de la fenêtre d'activité, en jours, ``as_of`` exclu.
WINDOW_DAYS = 30
#: Segments de la règle comportementale, dans l'ordre de la table de motifs.
SEGMENTS = ("frequent", "occasional", "no_recent_activity", "no_history", "not_eligible")
#: Motifs d'inéligibilité (population à ``as_of``).
INELIGIBLE_REASONS = ("observed_after_as_of", "no_observation", "unknown_customer")

#: Comparaisons de la règle pour les seuils : ``>=`` (borne basse incluse).
THRESHOLD_COMPARISON = "operations_30d >= frequent_count"


@dataclass(frozen=True)
class BehaviorRule:
    """Règle comportementale versionnée : fenêtre, seuil ``frequent``, segment par défaut."""

    rule_version: str = RULE_VERSION
    window_days: int = WINDOW_DAYS
    frequent_count: int = DEFAULT_THRESHOLD
    threshold_comparison: str = THRESHOLD_COMPARISON

    def fingerprint(self):
        """Empreinte SHA-256 de la règle (version, fenêtre, seuil, comparaison)."""
        payload = json.dumps({"rule_version": self.rule_version, "window_days": self.window_days,
                              "frequent_count": self.frequent_count,
                              "threshold_comparison": self.threshold_comparison,
                              "segments": list(SEGMENTS),
                              "reason_order": ["no_history_before_as_of", "no_operation_in_window",
                                               "operations_at_least_threshold",
                                               "operations_below_threshold"]},
                             sort_keys=True)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def with_threshold(self, frequent_count):
        """Copie de la règle avec un autre seuil (comparaison et identification des seuils)."""
        return BehaviorRule(self.rule_version, self.window_days, int(frequent_count),
                            self.threshold_comparison)

    def as_dict(self):
        return {
            "rule_version": self.rule_version,
            "window_days": self.window_days,
            "frequent_count": self.frequent_count,
            "threshold_comparison": self.threshold_comparison,
            "segments": list(SEGMENTS),
            "fingerprint": self.fingerprint(),
        }


#: Règle comportementale retenue (seuil 5, justifié par la stabilité — voir README).
BEHAVIOR_RULE = BehaviorRule()

#: Règle risque / valeur (T11 churn, T13 CLV), versionnée et documentée.
RISK_VALUE_RULE_VERSION = "risk_value_v2"
#: Segments risque / valeur, par ordre de priorité.
RISK_VALUE_SEGMENTS = ("high_risk_high_value", "high_risk_low_value", "low_risk_high_value",
                       "low_risk_low_value", "unscored")
#: Motifs d'une ligne ``unscored`` (score manquant ou non calculable).
RISK_VALUE_REASONS = ("no_churn_score", "no_clv", "clv_unavailable:no_current_subscription",
                      "clv_unavailable:invalid_tenure", "clv_unavailable:departed_before",
                      "clv_unavailable:invalid_revenue", "clv_unavailable:already_churned",
                      "clv_unavailable:horizon_beyond_follow_up")
#: Seuil de risque (décision métier, configurable) : churn >= 0.5.
RISK_THRESHOLD = 0.5
#: Seuil de valeur v2 : médiane des CLV calculables du lot, enregistrée dans chaque sortie. La v1
#: utilisait 0 : toutes les CLV étant positives, « valeur faible » n'existait jamais.
VALUE_THRESHOLD_METHOD = "médiane des CLV calculables du lot"


def risk_value_rule(value_threshold, risk_threshold=RISK_THRESHOLD):
    """Règle risque / valeur versionnée ; ``value_threshold`` est la médiane du lot (nul sans CLV)."""
    payload = json.dumps({"rule_version": RISK_VALUE_RULE_VERSION, "risk_threshold": risk_threshold,
                          "value_threshold": value_threshold, "value_threshold_method": VALUE_THRESHOLD_METHOD,
                          "segments": list(RISK_VALUE_SEGMENTS)},
                         sort_keys=True)
    return {"rule_version": RISK_VALUE_RULE_VERSION, "risk_threshold": risk_threshold,
            "value_threshold": value_threshold, "value_threshold_method": VALUE_THRESHOLD_METHOD,
            "segments": list(RISK_VALUE_SEGMENTS),
            "fingerprint": hashlib.sha256(payload.encode("utf-8")).hexdigest(),
            "comparison": "churn_probability >= risk_threshold ; revenue_clv > value_threshold"}


def threshold_table(rule=BEHAVIOR_RULE, thresholds=THRESHOLD_GRID):
    """Grille de seuils comparée : seuil -> description de la borne exacte."""
    rows = []
    for count in thresholds:
        rows.append({"frequent_count": count, "comparison": f"operations_30d >= {count}",
                     "frequent_rule": rule.with_threshold(count).rule_version,
                     "fingerprint": rule.with_threshold(count).fingerprint()})
    return rows
