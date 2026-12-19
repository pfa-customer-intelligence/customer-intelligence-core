# Keycloak (T17)

Configuration locale Keycloak pour le socle applicatif.

## Ce qui est fourni

- `realm-customer-intelligence.json` : realm, rôles (`analyst`, `manager`, `admin`) et clients.
  - `customer-intelligence-app` : client public frontend (OIDC + PKCE). Ses mappers ajoutent l'audience `customer-intelligence-api` (`aud`, attendue par le backend) et la claim `data_scopes`.
  - `customer-intelligence-api` : audience API.

## Ce qui n'est PAS commité

- Aucun mot de passe, secret client privé, ni compte réel.
- Les utilisateurs de démo sont créés localement par un administrateur.

## Création des utilisateurs locaux (exemple)

Dans la console Keycloak (`http://localhost:8080`, compte admin défini dans votre `.env` local) :

1. Realm `customer-intelligence` > Users > Create user.
2. Onglet Credentials : définir un mot de passe temporaire local (non commité).
3. Onglet Role mapping : assigner `analyst`, `manager` ou `admin`.
4. (Optionnel) Onglet Attributes : ajouter l'attribut `data_scopes` (multi-valeurs, exposé dans la claim `data_scopes`), ex. `source:telco`, `source:kkbox`, `source:amex`, `source:bank` ou `*`.
   - Le backend refuse une requête si le rôle est ok mais le scope source demandé n'est pas accordé.

## Convention de scopes

- `source:telco|kkbox|amex|bank` : périmètre données par source.
- `*` : accès toutes sources (à réserver aux profils autorisés).
- Les scopes d'action (ex. `campaign:write`) seront ajoutés avec les modules T21+.
