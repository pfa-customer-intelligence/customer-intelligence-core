"""Retention Agent (T21) : prépare des propositions persistées, sans décision ni engagement.

Le moteur T16 (``models/offers``) évalue et classe ; le LLM local ne rédige que la
justification et le texte commercial, validés par schéma. Les décisions, le budget et
le ticket relèvent de T22.
"""

USAGE = "retention"
SUPPORTED = ("telco", "kkbox")
