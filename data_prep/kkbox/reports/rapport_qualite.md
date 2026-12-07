# Rapport qualité — T02 KKBox

## Synthèse des exports

| table | lignes_source | lignes_exportees | lignes_non_retenues |
|---|---|---|---|
| members | 6769473 | 6769473 | 0 |
| train | 970960 | 970960 | 0 |
| transactions | 1431009 | 1431009 | 0 |
| user_logs | 18396362 | 18392162 | 4200 |

## Relations

| relation | lignes_enfant | lignes_orphelines | cles_enfant_distinctes | cles_absentes_dans_members | couverture_pct |
|---|---|---|---|---|---|
| train.msno -> members.msno | 970960 | 109993 | 970960 | 109993 | 88.67 |
| transactions.msno -> members.msno | 1431009 | 127853 | 1197050 | 119616 | 90.01 |
| user_logs.msno -> members.msno | 18392162 | 412 | 1103873 | 40 | 100.0 |

## Limites méthodologiques

- Doublons exacts supprimés sur l'ensemble du fichier si GLOBAL_DEDUP=True (hash 64 bits : collision théorique négligeable mais non nulle).
- Aucun échantillonnage dans les exports : volume retenu = volume source moins rejets et doublons (voir synthese_exports.csv). Seuls les graphiques utilisent un échantillon.
- bd=0 (non renseigné) et âges hors [BD_MIN, BD_MAX] sont mis à manquant ; bornes à valider par le groupe.
- Les transactions dont l'expiration précède la date de transaction sont conservées et signalées (flag_expire_before_tx).
- Les lignes orphelines (msno absent de members) sont conservées et listées ; décision d'exclusion laissée au groupe.
- La clé (msno, date) des user_logs est vérifiée mais les doublons de clé aux mesures différentes ne sont pas fusionnés.
- LABEL_CUTOFF non fixée tant que la fenêtre de la cible train_v2 n'est pas documentée : le contrôle de fuite temporelle n'est alors pas effectué.
- Les valeurs manquantes de gender et registered_via sont conservées.
- Les dates d'événement antérieures à l'inscription sont comptabilisées mais pas supprimées automatiquement.
- Les volumes et métriques ne sont définitifs qu'après exécution sur les fichiers sources réels.