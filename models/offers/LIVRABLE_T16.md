# T16 — Moteur d'offres et de simulation — livrable

## Livré

- **Catalogue versionné** (`catalog.json`, `rules.json`) : identifiant, libellé,
  version, validité, coût, devise `source`, conditions d'éligibilité, plafond et
  hypothèse d'efficacité simulée. Empreinte SHA-256 de l'ensemble des règles.
- **Moteur testable** (`engine.py`) : éligibilité avec motifs explicites,
  classement déterministe pondéré risque/valeur/coût, sélection sous budget,
  comparaison de scénarios et rapport JSON structuré.
- **CLI reproductible** (`simulate.py`) : entrée JSON T11/T13, scénarios
  `nom:budget[:source]`, refus d'écrire dans le dépôt.
- **Traçabilité** : versions des scores T11/T13, `as_of`, provenance, empreinte
  d'entrée, empreinte des règles, MLflow local optionnel.
- **Contrat** : `docs/contracts/offers-v1.md`.
- **Exemple synthétique** : `examples/sample_scores.json` et
  `examples/simulation_output_example.json`, tous deux marqués comme simulés.

## Critères de validation

| Critère de l'issue | Démonstration |
|---|---|
| Offres invalides écartées | `offer_expired`, `source_not_allowed`, `source_not_supported`, `unsupported_currency`, scores manquants, etc. ; motifs exposés dans `rejected[].reasons` |
| Simulation n'engage aucun budget | `budget_engaged = false`, `cost.budget_committed = 0.0`, `decision = simulated_candidate_only`, entrée non mutée |
| Gain hypothétique signalé | `hypothetical_gain.is_simulated = true`, `causal_effect_measured = false`, hypothèse reprise dans la sortie |
| Résultats reproductibles | mêmes versions + même entrée ⇒ même JSON ; empreinte SHA-256 |
| Contrat d'utilisation | `docs/contracts/offers-v1.md` + README de reproduction |

## Vérification exécutée

```bash
python -m pytest models/offers/test_offers.py -q
```

Résultat : **19 tests réussis**.

## Limites

- Seuils et poids sont des valeurs de démonstration, pas des paramètres métier validés.
- Aucun effet causal n'est revendiqué sans campagne réelle et groupe de comparaison.
- La validation manager, le contrôle concurrent et le ticket unique sont T22.
- Aucun secret ni donnée client n'est commité ; MLflow reste local hors dépôt.
