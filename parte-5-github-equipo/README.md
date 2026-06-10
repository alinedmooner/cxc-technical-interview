# Parte 5 — GitHub & Trabajo en equipo

## Tarea 5.1 — Flujo de trabajo

**¿Cómo organizo branches para trabajar en paralelo sin pisarnos?**

Trunk-based: `main` siempre desplegable y protegido, y feature branches cortas (uno
o dos días de vida) con prefijo por tipo — `feat/sync-zendesk`, `fix/retry-429`.
Nada de ramas eternas tipo `develop` para un equipo de dos. La clave para no
pisarnos con el Jr es repartir el trabajo por módulos (él toma el script de
reconciliación, yo la Lambda) en vez de por capas del mismo archivo, PRs pequeños
que se integran rápido, y rebase frecuente contra `main` para que los conflictos
aparezcan cuando miden diez líneas y no doscientas.

**¿Qué debe tener un PR para que yo lo apruebe?**

- Descripción que explique el porqué del cambio, no solo el qué (el qué ya lo dice
  el diff).
- CI en verde: tests pasando, linter, sin secretos detectados.
- Tests para el comportamiento nuevo o el bug corregido.
- Tamaño revisable — si no lo puedo razonar en una sentada, pido que lo partan.
- Evidencia cuando aplica: captura del comentario creado en Zendesk, log de la
  corrida, output del script.
- Sin credenciales, `.env` ni archivos generados colados en el diff.

**El Jr hizo push directo a `main`. ¿Qué hago?**

Primero contengo, después corrijo el proceso, y en ningún momento lo convierto en
un problema de personas. Reviero el commit con `git revert` — nunca `reset --hard`
ni force push sobre `main`, porque reescribir historia compartida rompe el repo de
los demás. Luego me hago cargo de la parte que es mía: si el push directo fue
posible, faltaba branch protection — la activo ese mismo día (require PR con al
menos una aprobación, status checks obligatorios y sin bypass para admins, que me
incluye). Y cierro con pairing: rehacemos juntos su cambio como PR normal — su
trabajo probablemente era válido; lo que falló fue el camino. Es un fallo de
proceso, no de persona.

## Tarea 5.2 — Estructura del repositorio

```text
cxc-zendesk-orders-integration/
├── README.md                  # Qué hace la integración, diagrama, setup local
│                              # (cp .env.example .env), cómo correr tests,
│                              # cómo desplegar, enlaces a /docs
├── .env.example               # Todas las variables con placeholders — SÍ se commitea
├── .gitignore                 # .env, __pycache__/, .venv/, vendor/, .aws-sam/
│
├── docs/
│   ├── ARCHITECTURE.md        # Flujo end-to-end: Zendesk -> webhook -> SQS -> Lambda -> SES
│   ├── ENVIRONMENT.md         # Tabla de variables de entorno (ver abajo)
│   └── RUNBOOK.md             # Operación: DLQ con mensajes, reprocesos, alarmas, rollback
│
├── src/
│   ├── app/                   # Clases Laravel (parte 1)
│   ├── lambdas/
│   │   └── ticket_events_worker/   # la Lambda (parte 2) vive aquí
│   │       ├── handler.py
│   │       ├── requirements.txt
│   │       └── tests/
│   ├── scripts/
│   │   └── process_orders.py  # Script batch (parte 3) + tests
│   └── agent/                 # Agente IA + servidor MCP (parte 4)
│
├── infra/
│   └── template.yaml          # SAM: cola, DLQ, Lambda, permisos, alarmas
│
└── .github/
    ├── PULL_REQUEST_TEMPLATE.md
    └── workflows/
        └── ci.yml             # lint + tests + validación del template SAM
```

Las variables de entorno las documento en `docs/ENVIRONMENT.md` como tabla —
nombre, descripción y dónde vive el valor en cada entorno:

| Variable | Descripción | Dónde vive |
|---|---|---|
| `ORDERS_API_BASE_URL` | URL base de la API de órdenes | `.env` local / env var en SAM |
| `ORDERS_API_TOKEN` | Bearer de la API de órdenes (secreto) | SSM SecureString |
| `ZENDESK_SUBDOMAIN` | Subdominio X de X.zendesk.com | `.env` local / env var en SAM |
| `ZENDESK_EMAIL` | Email del usuario de integración | `.env` local / env var en SAM |
| `ZENDESK_API_TOKEN` | API token de Zendesk (secreto) | SSM SecureString |
| `ZENDESK_WEBHOOK_SECRET` | Secreto HMAC del webhook (secreto) | SSM SecureString |
| `SES_FROM_EMAIL` | Remitente verificado en SES | env var en SAM |
| `AWS_REGION` | Región AWS | env var en SAM |
| `LOG_LEVEL` | Nivel de log (default `INFO`) | env var en SAM |

Las reglas: `.env.example` con placeholders se commitea, el `.env` real está en
`.gitignore`, y los secretos reales nunca tocan el repositorio — viven en SSM
Parameter Store y se inyectan en el deploy.
