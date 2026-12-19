# T16 — Moteur d'offres et de simulation — livrable

## Livré

- **Catalogue versionné** (`catalog.json`, `rules.json`) : identifiant, libellé,
  version, validité, coût, devise `source`, conditions d'éligibilité (segments T15
  `risk_value_v1`, seuils `clv_min` par source), bornes de valeur et de coût par
  source, hypothèse d'efficacité simulée. Empreinte SHA-256 de l'ensemble des règles.
- **Moteur testable** (`engine.py`) : entrée = sorties T11/T13/T15 avec leurs
  noms de colonnes, contrôles de T15 §5 (source, date, `data_origin`, clés
  uniques), éligibilité avec motifs explicites, classement déterministe pondéré
  risque/valeur/coût, sélection sous budget d'une seule source avec au plus une
  offre par client, comparaison de scénarios d'une même source et rapport JSON.
- **CLI reproductible** (`simulate.py`) : entrée JSON T11/T13/T15, scénarios
  `nom:budget:source` (source obligatoire), refus motivé dans le rapport, refus
  d'écrire dans le dépôt.
- **Traçabilité** : versions des scores T11/T13 (`model_version`, `clv_version`), `prediction_at`, `as_of`, provenance, empreinte
  d'entrée, empreinte des règles, MLflow local optionnel.
- **Contrat** : `docs/contracts/offers-v1.md`.
- **Exemple synthétique** : `examples/sample_scores.json` (telco, `data_origin =
  synthetic`) et `examples/simulation_output_example.json` (produit par le CLI),
  tous deux marqués comme simulés.

## Critères de validation

| Critère de l'issue | Démonstration |
|---|---|
| Offres invalides écartées | `offer_expired`, `source_not_allowed`, `source_not_supported`, `unsupported_currency`, `no_churn_score`, `no_clv`, `clv_unavailable:<motif>`, etc. ; motifs exposés dans `rejected[].reasons` ; `one_offer_per_customer` dans `not_selected[]` |
| Simulation n'engage aucun budget | `budget_engaged = false`, `cost.budget_committed = 0.0`, `decision = simulated_candidate_only`, entrée non mutée |
| Gain hypothétique signalé | `hypothetical_gain.is_simulated = true`, `causal_effect_measured = false`, hypothèse reprise dans la sortie |
| Résultats reproductibles | mêmes versions + même entrée ⇒ même JSON ; empreinte SHA-256 |
| Contrat d'utilisation | `docs/contracts/offers-v1.md` + README de reproduction |

## Vérification exécutée

```bash
python -m pytest models/offers/test_offers.py -q
python -m models.offers.simulate \
  --input models/offers/examples/sample_scores.json \
  --scenario reference:0:telco \
  --scenario budget_25:25:telco \
  --scenario budget_100:100:telco \
  --output "$HOME/code/pfa-ci/data/offers/simulation.json"
```

Résultat : **31 tests réussis**. CLI : `reference` 0 offre (coût simulé 0),
`budget_25` 5 offres (coût simulé 25.0), `budget_100` 6 offres (coût simulé 30.0),
budget engagé 0.0 dans les trois scénarios.

## Limites

- Seuils et poids sont des valeurs de démonstration, pas des paramètres métier validés.
- Aucun effet causal n'est revendiqué sans campagne réelle et groupe de comparaison.
- La validation manager, le contrôle concurrent et le ticket unique sont T22.
- Aucun secret ni donnée client n'est commité ; MLflow reste local hors dépôt.
