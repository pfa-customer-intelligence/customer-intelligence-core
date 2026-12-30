# Customer Intelligence Core

Plateforme de données clients et d’intelligence décisionnelle, PFA EMSI, réalisée par une équipe de cinq membres.

| Dossier | Phase |
| --- | --- |
| docs | Cahier des charges, contrats, décisions |
| data_prep | Phase 1, T01 à T04 |
| storage | Phase 1, T05 |
| pipelines | Phase 2, T06 à T10 |
| models | Phase 3, T11 à T16 |
| app | Phase 4, T17 à T24 |
| infra | Phase 5, T25 à T30 |

## Règles de travail

- Une tâche = une issue = un responsable unique.
- Une branche par tâche, nommée `tXX-description` (ex. `t03-amex-preprocessing`).
- Une PR liée à l’issue (`Closes #N`), validée par un autre membre avant fusion.
- Aucune donnée ni aucun secret dans Git : données dans MinIO, secrets dans `.env`.
- Chaque livrable contient le code, le résultat, les vérifications et un README court de reproduction.

## Déploiement

Tous les services et la supervision : [infra/README.md](infra/README.md) (T27).

[Dossier de recette T28](infra/recette/README.md) · [Résultats et anomalies](infra/recette/resultats.md)
