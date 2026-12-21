# Livrable T23 - Gestion des campagnes

Statut : **partiel**. Gestion et association manuelle de propositions T21 disponibles. L'activation
fige un instantané de ce ciblage. Le bouton « Simuler le coût » ne modifie aucune donnée.
Le lancement automatique de la préparation T21, les dates de campagne, le responsable dédié
et la configuration des offres admissibles restent à intégrer.

## Périmètre

T23 ajoute les campagnes de rétention : création (nom, source, segment T15, budget),
cycle de vie (brouillon, active, clôturée), ciblage par source et segment, suivi des
propositions et résultats, et budget de campagne.

Une campagne ne contourne aucun contrôle : les propositions restent préparées par T21,
contrôlées individuellement et décidées par un manager (T22). Aucun contact client réel
n'est effectué ; les résultats et données de démonstration sont identifiés comme simulés.

## Backend

- `app/agents/retention/campaign.py` : création, liste, mise à jour, ciblage, métriques,
  propositions et association contrôlée d'une proposition.
- `app/backend/app/api/routes/campaigns.py` : endpoints REST.
- `app/backend/app/appdb.py` : tables `retention.campaigns` et `retention.campaign_events`,
  plus la colonne `retention.proposals.campaign_id`.
- `app/backend/app/main.py` : routeur campagnes enregistré.

### Endpoints

| Méthode | Chemin | Rôle |
|---|---|---|
| GET/POST | `/api/v1/campaigns` | manager |
| GET/PATCH | `/api/v1/campaigns/{id}` | manager |
| GET | `/api/v1/campaigns/{id}/targeting` | manager |
| GET | `/api/v1/campaigns/{id}/proposals` | manager |
| POST | `/api/v1/campaigns/{id}/proposals/{proposal_id}` | manager |

Le ciblage lit les propositions T21 existantes de la source et du segment (scores T15),
sans accès direct à Gold. L'association vérifie la source, le segment et l'état de la
proposition (`preparee` ou `en_attente`).

## Frontend

- `/campaigns` : liste et création (source, segment, budget).
- `/campaigns/:id` : budget engagé/restant, clients ciblés, propositions, cycle de vie,
  historique.
- `client.js` : fonctions campagnes ; navigation et routes ajoutées.

## Vérifications

- `tests/test_t23.py` : droits manager/scope, validation source, ciblage par segment,
  association et métriques, décision T22 sans contournement, cycle de vie API, absence
  d'effet d'un run T21.
- Commandes :

```bash
cd app/backend
.venv/Scripts/python.exe -m pytest tests/test_t23.py -q
cd ../frontend
npm run build
```

## Limites

- Le ciblage ne concerne que les clients ayant déjà une proposition T21 : la préparation
  directe d'une campagne depuis Gold n'est pas branchée (T21 reste le point d'entrée).
- L'approbation applique le plafond de la campagne et celui de
  la source (T22). Une sélection automatique sous budget de campagne n'est pas implémentée.
- Les résultats de campagne sont simulés, sans effet causal mesuré.
