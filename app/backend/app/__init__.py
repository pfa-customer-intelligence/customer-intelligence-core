"""Paquet applicatif du backend.

Deux répertoires du dépôt sont rendus importables sans copie de code :

- ``app/agents`` (graphes, prompts versionnés, validation des agents T20/T21) est
  rattaché au paquet ``app`` : ``import app.agents.retention`` ;
- la racine du dépôt est ajoutée au chemin Python pour importer le moteur T16
  tel quel : ``import models.offers``.
"""

import sys
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]

__path__.append(str(REPOSITORY_ROOT / "app"))  # noqa: F821 - __path__ existe pour tout paquet
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.append(str(REPOSITORY_ROOT))
