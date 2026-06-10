"""Configuracion de pytest: agrega provisioning/ al sys.path.

Permite importar los modulos (zd, create_webhook, ...) desde tests/ sin
empaquetar el proyecto.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
