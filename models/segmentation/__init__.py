"""T15 — segmentation client, par source et sans jointure entre sources.

- Telco (données synthétiques) : règles ordonnées ancienneté × contrat
  (``telco_segmentation_v1``), voir ``models.segmentation.telco`` et ``.engine``.
- Banque TTRS (données observées) : règles comportementales (``bank_activity_v1``) et
  croisement risque / valeur (``risk_value_v1``).

Voir ``README.md`` et ``docs/contracts/segmentation-v1.md``. Les sous-modules restent
importables par leur nom (``models.segmentation.telco``, ``.engine``, ``.bank``,
``.report``, ``.risk_value``, ``.verify_ttrs``).
"""

RULE_VERSION = "bank_activity_v1"
RISK_VALUE_RULE_VERSION = "risk_value_v1"
