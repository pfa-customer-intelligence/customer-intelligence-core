"""Copilot d'analyse (T20) : question en langage naturel → SQL contrôlé sur les vues Gold approuvées.

Le graphe cadre la question, génère une requête par source, la valide (sqlglot), l'exécute en
lecture seule avec des bornes, puis restitue le résultat avec un bloc de contexte produit par le
code et un graphique calculé sur les lignes renvoyées. Le Copilot n'approuve aucune offre.
"""

KIND = "copilot"
