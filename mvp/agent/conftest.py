# Configuracion de tests: pytest agrega esta carpeta a sys.path (import de `app`).
# Tokens dummy por entorno para que _secret() NUNCA intente ir a SSM durante los tests.
import os

os.environ.setdefault("ORDERS_API_TOKEN", "token-de-test")
os.environ.setdefault("ZENDESK_API_TOKEN", "token-de-test")
