# Livrable T22 - Validation manager et CRM

Statut : **implémenté et testé** (DuckDB et PostgreSQL 16).

## Périmètre

T22 ajoute le circuit métier complet : décision manager explicite (approuver, refuser,
demander un réexamen), contrôle de `proposal_version`, engagement budgétaire atomique par
source, ticket unique lié à `proposal_id`, affectation, échéance, priorité, commentaires,
résultats de contact simulés et historique.

Aucun client n'est contacté. L'admin seul ne peut pas décider : le rôle `manager` doit être
présent explicitement, même avec le scope `*`. Les accès sont limités par `source:<x>`.

## Backend

- `app/backend/app/api/routes/crm.py` : décisions, révisions, reprise de ticket, budget,
  tickets CRM et résultats simulés.
- `app/agents/retention/decision.py` : décision idempotente, contrôles d'approbation
  (fraîcheur, offre, éligibilité T16), engagement concurrent, ticket unique avec reprise
  durable, révision avec nouveau numéro de version et nouvel accord. Un changement d'offre
  en révision repasse le contrôle T16 (`recheck`) sur l'offre demandée avant toute écriture :
  une offre qui ne pourrait pas être approuvée est refusée en `409 offer_not_eligible`
  (motifs dans le message) et aucune nouvelle version n'est créée.
- `owner` (mise à jour de ticket et reprise) refuse une valeur vide ou faite d'espaces (`422`).
- `app/backend/app/appdb.py` : migration idempotente d'une base T21 (statuts étendus,
  propositions/événements préservés) et tables `proposal_decisions`, `budget_caps`,
  `tickets`, `ticket_events`, `ticket_results`.
- `app/backend/app/api/routes/retention.py` : filtre de statuts étendu aux états T22.
- `app/backend/app/main.py` : routeur CRM enregistré.

### Endpoints

| Méthode | Chemin | Rôle |
|---|---|---|
| POST | `/api/v1/retention/proposals/{id}/decision` | manager |
| POST | `/api/v1/retention/proposals/{id}/revisions` | manager |
| GET | `/api/v1/retention/proposals/{id}/decision` | manager |
| POST | `/api/v1/retention/proposals/{id}/ticket/recover` | manager |
| GET/PUT | `/api/v1/retention/budget` / `/budget/{source}` | manager |
| GET | `/api/v1/crm/tickets` | manager |
| GET/PATCH | `/api/v1/crm/tickets/{id}` | manager |
| POST | `/api/v1/crm/tickets/{id}/results` | manager |

## Frontend

- `/validation` : propositions à décider, avec un motif propre à chaque ligne (seul le motif
  de la ligne décidée est envoyé puis vidé), budget de la source rechargé après chaque
  décision, tickets récents.
- `/proposals/:id` : actions manager (approuver/refuser/réexaminer). Une proposition
  `a_reexaminer` affiche un formulaire de révision : motif obligatoire (3 caractères minimum),
  justification et texte commercial préremplis et modifiables ; les rejets de la validation
  du texte sont affichés en français. L'offre ne se change pas depuis l'interface. Une
  proposition approuvée affiche l'accord enregistré et le lien vers son ticket, ou le bouton
  « Relancer la création du ticket » si le ticket manque.
- Libellés français des décisions, statuts, priorités et événements T22 (validation, CRM,
  ticket, historique de la proposition).
- `/crm` : liste filtrée (source, responsable, statut, retard).
- `/crm/tickets/:id` : affectation, échéance, priorité, statut, résultats simulés, historique ;
  les commentaires du suivi et du résultat simulé sont saisis séparément.
- Client API centralisé (`src/api/client.js`) et statuts T22 dans `ProposalDisplay`.

## Vérifications

- `tests/test_t22.py` : droits (admin/analyst/manager, scope), refus sans ticket,
  plafond manquant/dépassé, idempotence, version périmée, offre et date incompatibles, ticket unique et reprise,
  révision avec validation des textes, changement d'offre inéligible refusé sans nouvelle version,
  révision du texte puis approbation par l'API, responsable vide refusé, CRM et résultats simulés,
  API, concurrence d'engagement PostgreSQL.
- `tests/test_t21.py` adapté : le schéma T22 existe, mais un run T21 ne crée ni décision,
  ni budget, ni ticket.
- Commandes :

```bash
cd app/backend
TEST_APP_DATABASE_URL=postgresql://… python -m pytest -q   # base PostgreSQL 16 jetable
cd ../frontend
npm run build
```

## Limites

- La reprise de ticket est déclenchée par l'API (`ticket/recover`) ; un ordonnanceur
  automatique n'est pas branché.
- Les montants restent dans l'unité de la source, sans conversion.
- La création d'un ticket après approbation est effectuée par l'appel API qui décide ;
  une panne entre l'accord et le ticket est rattrapable sans doublon via la reprise.
