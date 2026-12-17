# T15 — Segmentation comportementale TTRS

Cette première règle utilise le lot Silver de T04. La fenêtre comprend les 30 jours d’activité antérieurs à `as_of`, date exclue. Le module utilise les opérations, jours actifs, catégories distinctes et la récence. Les seuils sont provisoires.

| Segment | Affectation |
| --- | --- |
| `frequent` | Au moins cinq opérations dans la fenêtre |
| `occasional` | Une à quatre opérations dans la fenêtre |
| `no_recent_activity` | Historique connu et aucune opération dans la fenêtre |
| `no_history` | Aucun historique avant la date de référence dans le lot. Les mesures restent nulles. |

Le module part du registre des clients de la remise complète. Pour une date rétrospective, `no_history` peut inclure des clients visibles uniquement plus tard. La population historique éligible doit être définie avant un usage métier. L’absence d’activité ne définit pas une résiliation. La devise et l’unité étant inconnues, la règle utilise uniquement le comportement.

```sh
python -m pip install -r models/segmentation/requirements.txt
python -m unittest models.segmentation.test_bank -v
python -m models.segmentation.bank --transactions ../data/bank/remise-bank/bank_transactions.parquet --customers ../data/bank/remise-bank/bank_customers.parquet --as-of 2020-03-01 --output ../data/bank/bank-segments.parquet
```

La commande écrit les affectations hors Git et affiche les effectifs agrégés. Le contrat de profil, la provenance du lot et les tests de stabilité entre fenêtres restent à compléter avant la recette.

## Premier essai sur la remise TTRS

Date de référence 2020-03-01, révision source `654843a`, lot local `ttrs-654843a-run2`. Les 50 000 clients du registre ont reçu une affectation.

| Segment | Clients |
| --- | ---: |
| `frequent` | 29 751 |
| `occasional` | 11 470 |
| `no_recent_activity` | 8 779 |
| `no_history` | 0 |

Ce tableau décrit l'application du seuil d'essai sur cette date.
