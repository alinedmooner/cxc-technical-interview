# Fase 0 — Checklist de cuentas y guardrails

> Todo lo que requiere **acción humana** (cuentas, verificaciones por email, consola)
> antes de poder ejecutar el MVP de punta a punta. Tiempo estimado: **~1 hora**, casi
> todo espera de emails de verificación. Hacerlo en este orden: lo que tiene demora
> (verificaciones de SES) va primero.
>
> Convención de estado: marcar cada ítem y anotar al lado la URL/valor resultante.

## 1. Zendesk — trial estándar

- [ ] **Crear el trial estándar** (14 días) en <https://www.zendesk.com/register/free-trial/>
      con subdominio con prefijo **`d3v-`** (ej. `d3v-cxc-mvp`).
      - Anotar: subdominio `__________` / email admin `__________`.
      - El trial expira a los 14 días; los scripts de `zendesk/provisioning/` son
        idempotentes: reconstruyen la instancia en minutos si toca recrearla.
      - *Opción para partners del Marketplace:* el Developer Program ofrece una cuenta
        sponsored (Suite Enterprise, 5 agentes, no expira):
        <https://forms.gle/NDkrqK9xkZrnWoyk9>. El MVP usa el trial estándar.
- [ ] **Generar el API token**: Admin Center > Apps and integrations > Zendesk API >
      habilitar token access > Add API token. Guardarlo (es `ZENDESK_API_TOKEN`; auth
      Basic con username `{email}/token`).

## 2. AWS — esquema de créditos y guardrails de costo

- [ ] **Verificar en qué esquema de free tier está la cuenta.** Cuentas creadas después
      del 15-jul-2025 usan el modelo nuevo: $100 al crear + hasta $100 por actividades
      ($20 c/u — una es "probar un prompt en Bedrock" y otra "crear un budget": hacerlas
      cuenta). OJO: el *free account plan* dura **6 meses o hasta agotar créditos y
      CIERRA la cuenta al expirar** (90 días para recuperar). Revisar: consola >
      Billing > Credits, y la fecha de creación de la cuenta.
      - Anotar: esquema `__________` / créditos restantes `__________` / fecha límite `__________`.
- [ ] **Budget de $10/mes con alerta** (además, crearlo otorga $20 de crédito en el
      esquema nuevo): consola > Billing and Cost Management > Budgets > Create budget
      (template *Monthly cost budget*, $10, alerta al 80%).
- [ ] **Billing alarm en us-east-1** (las métricas de billing SOLO viven ahí):
      CloudWatch us-east-1 > Alarms > Billing > `EstimatedCharges > 5 USD`.
- [ ] Decidir región de trabajo (default del MVP: `us-east-1`) y configurar el perfil:
      `aws configure` / `AWS_REGION=us-east-1`.
- [ ] Verificar la convención de tagging: TODO recurso del MVP lleva `project=cxc-mvp`
      (el template SAM ya lo hace; vale para encontrar costos huérfanos).

## 3. SES — verificar 2 identidades (sandbox)

En sandbox SES solo envía **desde Y hacia identidades verificadas** (límite 200/24h).
Se necesitan exactamente dos para la demo:

- [ ] **Remitente** (`SES_FROM_EMAIL`):
      `aws sesv2 create-email-identity --email-identity confirmaciones@<tu-dominio-o-mail>`
      → clic en el correo de verificación que llega.
- [ ] **Destinatario "cliente de prueba"** (el email que pondrás como requester del
      ticket en Zendesk): mismo comando con ese email → verificar.
- [ ] Confirmar: `aws sesv2 list-email-identities` muestra ambas con estado verificado.
- [ ] NO solicitar production access (no hace falta para la demo; el proceso queda
      documentado en `aws/README.md`).

## 4. Bedrock — model access de Claude (ANTES del día de la demo)

- [ ] Consola > Amazon Bedrock > **Model access** > solicitar acceso a los modelos de
      **Anthropic** (Claude Haiku 4.5). La aprobación suele ser inmediata, pero hacerlo
      en Fase 0, no el día de la demo.
- [ ] Confirmar por CLI que el modelo está disponible en la región:

```bash
aws bedrock list-foundation-models --by-provider anthropic \
  --query "modelSummaries[].modelId" --output table
```

- [ ] Verificar que aparece el id que usa el agente:
      `us.anthropic.claude-haiku-4-5-20251001-v1:0` (default de `BEDROCK_MODEL_ID`).
- [ ] (Cuenta con esquema nuevo de créditos) Probar un prompt en el playground de
      Bedrock: es una de las actividades que otorgan $20.

## 5. Túnel — cloudflared y/o ngrok

Zendesk y el worker de AWS necesitan alcanzar el Laravel local por HTTPS público.

- [ ] **cloudflared** (sin cuenta, URL aleatoria por arranque — plan B):

```bash
mkdir -p ~/.local/bin
curl -L -o ~/.local/bin/cloudflared \
  https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64
chmod +x ~/.local/bin/cloudflared        # sin sudo; asegurar ~/.local/bin en el PATH
cloudflared --version
```

- [ ] **ngrok free** (recomendado para la demo: da **1 dominio dev estático**, la URL no
      cambia entre sesiones → no se reconfigura Zendesk/Lambda en cada arranque):
      cuenta en <https://ngrok.com> → Dashboard > Domains > crear el dominio dev
      gratuito → `ngrok config add-authtoken <token>`.
      - Anotar dominio estático: `__________`.
- [ ] Probar: `php artisan serve` + túnel arriba + `curl https://<tunel>/api/orders/ORD-001`
      con el Bearer (debe responder el JSON canónico).

## 6. Qualtrics — cuenta free + encuesta CSAT

Contexto: el free account **no da API ni distribución por email** (verificado); el plan
del MVP es **enlace anónimo embebido en el email de SES** — detalle en
[`qualtrics.md`](./qualtrics.md).

- [ ] Crear cuenta free en <https://www.qualtrics.com/free-account/>.
- [ ] Crear la **encuesta CSAT de 3 preguntas**:
      1. *"¿Qué tan satisfecho quedaste con la resolución de tu caso?"* (escala 1-5).
      2. *"¿Tu problema quedó resuelto en el primer contacto?"* (Sí/No).
      3. *"¿Algo que podamos mejorar?"* (texto libre, opcional).
- [ ] **Publicar** la encuesta y obtener el **enlace anónimo**: Distributions >
      Anonymous link.
      - Anotar URL: `__________` → va en el parámetro `QUALTRICS_SURVEY_URL` del stack.

## 7. Cierre de Fase 0 — verificación

- [ ] Zendesk: puedo entrar a `https://d3v-<x>.zendesk.com/agent` y tengo API token.
- [ ] AWS: budget + billing alarm activos; sé cuándo expiran mis créditos.
- [ ] SES: 2 identidades verificadas (`aws sesv2 list-email-identities`).
- [ ] Bedrock: `list-foundation-models` muestra los Claude; model access concedido.
- [ ] Túnel: dominio estático de ngrok anotado y/o cloudflared en `~/.local/bin`.
- [ ] Qualtrics: enlace anónimo de la encuesta CSAT anotado.
- [ ] Secretos apuntados en un gestor local (NO en el repo): `ZENDESK_API_TOKEN`,
      authtoken de ngrok. Los SSM `/cxc-mvp/*` se pueblan en Fase 2 (`aws/README.md`).

Siguiente paso: Fase 1 (Laravel `orders-api/`) según el plan de
[`00-PROPUESTA-MVP.md`](./00-PROPUESTA-MVP.md), sección 5.
