# T17 — Frontend (React)

Socle UI pour le PFA Customer Intelligence.

## Rôle

- Initialise l'authentification Keycloak (OIDC + PKCE).
- Affiche la navigation selon les rôles renvoyés par l'API.
- Appelle l'API FastAPI avec le token Bearer.
- Ne fait pas confiance au frontend pour la sécurité : les décisions d'accès sont prises côté backend.

## Démarrage local

```bash
cd app/frontend
npm install
cp .env.example .env
npm run dev
```

Application: http://localhost:5173

Le proxy Vite redirige `/api/*` vers `http://localhost:8000` (configurable via `VITE_API_PROXY_TARGET`).

## Variables

Voir `.env.example`. Aucune valeur secrète n'est nécessaire côté frontend.

## Identité visuelle (T31)

Palette, règles d'usage et champs d'API des taux : `docs/contracts/ui-v1.md`.

- **Thèmes** : `src/theme.js` pose la classe `dark` sur la racine et mémorise le choix (`localStorage`, clé `cic-theme`). Les couleurs sont des variables CSS de `src/styles.css`.
- **Scène 3D** : `src/components/three/`, avec la dépendance `three`. Le code est chargé à la demande, seulement par l'intro, le tableau de bord et la fiche proposition.
- **Intro** : affichée une fois par session après la connexion (`sessionStorage`, clé `cic-intro`), rejouable par « Revoir l'intro », fermée par le bouton ou par Échap.
- **Sans WebGL ou en mouvement réduit** : carte statique en CSS ou état final immédiat.

| Fichier | Rôle |
|---|---|
| `three/CardScene.jsx` | Composant React, choix entre la scène et la carte statique |
| `three/scene.js` | Lumière, caméra, placement des cartes et boucle de rendu |
| `three/cardMesh.js` | Tuiles, effritement et assemblage |
| `three/cardTexture.js` | Dessin de la face de la carte |
| `portfolio.js` | Lecture des taux et textes du tableau de bord |

## Pages livrées (socle)

- `Dashboard` : une carte par source autorisée, indicateurs Gold et sorties des modèles.
- `Clients` : point d'intégration T18, appelle `GET /api/v1/customers`.
- `Administration` : page protégée par rôle `admin`, appelle `GET /api/v1/admin/config`.
- `Accès refusé` / erreur de connexion : états explicites.

## Limites

- Les écrans métier (fiches, scores, SHAP, CLV, CRM, campagnes) sont livrés par T18+.
- Les polices viennent de Google Fonts : sans accès au réseau, les polices du système les remplacent.
- L'intro n'affiche pas de chiffres : ils ne sont chargés qu'à l'ouverture du tableau de bord.
- Sur une carte, un identifiant long est tronqué ; la page affiche toujours l'identifiant complet.
- Le frontend masque les liens non autorisés, mais l'API reste la source d'autorité.
