# Retour d'expérience — Phase 1 (prétraitement)

Ce document résume les corrections faites pendant la relecture des tâches T01 à T05. Il sert de référence pour les prochaines tâches : chaque règle ci-dessous vient d'un point réellement corrigé dans une PR de la phase 1.

## 1. Ce qui a été corrigé

| Thème | Problème rencontré | Correction appliquée |
|---|---|---|
| Clé client | Identifiant exporté sans le nom de la source | Ajout d'une colonne `source` et d'une clé `<source>:<identifiant>` (règle DAT-01) |
| Reproductibilité | Ordre des lignes dépendant de l'ordre de lecture des fichiers | Tri explicite avant l'export |
| Chemins | Chemin personnel écrit en dur (ex. `C:\Users\...`) | Variable d'environnement avec une valeur par défaut |
| Étapes manuelles | Rapports copiés ou complétés à la main | Rapports écrits directement par le script ou le notebook |
| Preuve d'export | Export produit avant le commit du script | Export relancé depuis le commit final, avec le commit et les SHA-256 dans le README |
| Données dans Git | Fichier de rapport contenant des identifiants clients | Fichier déplacé hors du dépôt ; seuls les rapports agrégés restent dans `reports/` |
| Conditions d'usage | Licence « à compléter » | Lien vers le règlement de la source et résumé des conditions |
| Tests | Aucun test ne prouvait le critère principal de la tâche | Test d'intégration qui démontre le critère (ex. dépôt puis relecture dans MinIO) |
| Visualisation | Pas de figures, ou figures différentes selon les sources | Script `make_figures.py` commun : mêmes figures et même style pour toutes les sources |

## 2. Règles pour les prochaines tâches

### Données et clés
- Chaque client est identifié par la source + son identifiant d'origine. On ne fait jamais de jointure entre deux sources.
- On ne fabrique aucun chiffre. Une valeur absente reste absente : on ne la remplace pas par zéro.
- Aucune donnée client dans Git, même dans un rapport. Seules les statistiques agrégées sont versionnées.

### Reproductibilité
- Le script doit donner exactement le même résultat à chaque exécution : tri explicite, graine aléatoire fixée.
- Aucun chemin personnel dans le code. Les chemins viennent d'une variable d'environnement ou d'un argument.
- Tout ce qui est livré (rapport, dictionnaire, figure) est produit par le code, jamais modifié à la main.
- L'export final est relancé après le dernier commit du script. Le README indique ce commit et les empreintes SHA-256 des fichiers exportés.

### Notebooks
- Les cellules sont exécutées dans l'ordre, du début à la fin, avant le commit.
- Pas de chemin en dur ni de dépendance au dossier depuis lequel on lance le notebook.
- Aucune sortie n'affiche de lignes de données brutes en masse.

### Documentation
Le README de chaque tâche contient :
- la source des données, sa version et ses conditions d'usage ;
- la commande exacte pour reproduire le travail ;
- les hypothèses et les limites ;
- la section « Visualisations » (commande `make_figures.py` et figures) pour les tâches de données ;
- la section « Export à régénérer » si le code a changé depuis le dernier export.

### Tests
- Au moins un test démontre le critère principal de la fiche de la tâche, pas seulement des cas d'erreur.
- Les tests qui ont besoin de Docker ou des vraies données sont optionnels (activés par une variable) et nettoient tout ce qu'ils créent.

### Git et tableau
- Une branche par tâche, nommée `tXX-description` (ex. `t06-import-reproductible`).
- Messages de commit qui commencent par `TXX:`.
- Dans la PR : `Closes #N` seulement si tous les critères de la fiche sont démontrés ; sinon `Refs #N`.
- Toujours faire `git pull` avant de reprendre une branche : d'autres commits ont pu y être ajoutés.
- Mettre sa carte à jour : « En cours » au démarrage, « À valider » à l'ouverture de la PR.

## 3. Checklist avant d'ouvrir une PR

- [ ] Le script tourne de bout en bout depuis le commit final, sans étape manuelle.
- [ ] Deux exécutions donnent le même résultat.
- [ ] Aucun chemin personnel, aucun secret, aucune donnée client dans les fichiers commités.
- [ ] Clé client conforme à DAT-01 (source + identifiant).
- [ ] README complet : source, conditions d'usage, commande de reproduction, hypothèses, limites, SHA-256.
- [ ] Figures régénérées avec `make_figures.py`.
- [ ] Au moins un test démontre le critère principal de la fiche.
- [ ] Nom de branche, messages de commit et `Closes`/`Refs` conformes.
- [ ] Carte du tableau dans « À valider ».

## 4. Ce qui reste à faire pour clore la phase 1

| Action | Qui | Où trouver la commande |
|---|---|---|
| Régénérer l'export Telco avec le script corrigé | La personne qui a les données Telco | `data_prep/telco/README.md`, section « Export à régénérer » |
| Régénérer l'export KKBox avec le notebook corrigé | La personne qui a les données KKBox | `data_prep/kkbox/README.md`, section « Export à régénérer » |
| Régénérer l'export banque et fournir l'empreinte de `quality.json` | La personne qui a les données banque | `data_prep/bank/README.md`, section « Export à régénérer » |
| Déposer les 4 exports validés dans MinIO | Le groupe | `storage/README.md` |
| Décider le contrat commun | Le groupe | Issue #36, puis `docs/contracts/` |
