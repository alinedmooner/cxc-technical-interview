# CXC - Estado de orden (ZAF app, ticket sidebar)

App de Zendesk (ZAF v2) escrita a mano, sin scaffolding: muestra en el sidebar
del ticket el estado, monto y fecha de cierre de la orden asociada, consultando
la API de ordenes (`GET {base_url}/api/orders/{order_number}` con Bearer token).

```
sidebar-app/
├── manifest.json          # ZAF v2: location, parameters (secure), domainWhitelist
└── assets/
    ├── iframe.html        # UI minima (CSS inline)
    └── app.js             # logica: ZAF SDK 2.0 + client.request() seguro
```

## Requisitos

- Node **20.17+** (zcli lo exige).
- zcli via npx (no requiere instalacion global): `npx @zendesk/zcli`.
- Una instancia de Zendesk con sesion de agente/admin iniciada.
- La API de ordenes accesible por **HTTPS con SSL valido**: el proxy de Zendesk
  (necesario para los secure settings) rechaza certificados invalidos. Un tunel
  (cloudflared / ngrok) lo resuelve; `http://localhost` NO sirve para
  `secure: true`.

## Configuracion previa (2 reemplazos)

1. **`assets/app.js`**: reemplazar `ORDER_FIELD_ID = 'XXXXX'` por el id real del
   custom field "Order ID" (salida de `../provisioning/create_order_field.py`).
2. **`manifest.json`**: reemplazar `REEMPLAZAR-tunel.trycloudflare.com` en
   `domainWhitelist` por el dominio real del tunel de la API de ordenes
   (solo dominio, sin `https://`).

## Settings de la app

| Setting | Tipo | Descripcion |
|---|---|---|
| `orders_api_base_url` | text | Base de la API, ej. `https://mi-tunel.trycloudflare.com` (la app le agrega `/api/orders/{id}`) |
| `orders_api_token` | text, **secure** | Token Bearer de la API (`ORDERS_API_TOKEN`). Nunca llega al navegador: el proxy de Zendesk sustituye `{{setting.orders_api_token}}` en el header Authorization |

## Demo local con zcli

```bash
cd mvp/zendesk/sidebar-app

# 1. Validar el manifest (opcional pero recomendado)
npx @zendesk/zcli apps:validate .

# 2. Servir la app localmente (pide los valores de los settings la primera vez
#    y los guarda en zcli.apps.config.json — ese archivo esta en .gitignore)
npx @zendesk/zcli apps:server .
```

3. Abrir un ticket en el agente y agregar `?zcli_apps=true` a la URL:

```
https://TU_SUBDOMINIO.zendesk.com/agent/tickets/123?zcli_apps=true
```

4. La app aparece en el sidebar derecho del ticket. Si no aparece, recargar con
   el query param presente y revisar que `zcli apps:server` siga corriendo
   (sirve en `http://localhost:4567`; el navegador puede pedir aceptar contenido
   mixto/inseguro la primera vez).

## Limitaciones conocidas (MVP)

- **Secure settings en local**: la sustitucion de `{{setting.orders_api_token}}`
  la hace el proxy de Zendesk y exige `secure: true` + dominio en
  `domainWhitelist`. Si en la demo local el proxy rechaza el request, las
  opciones son: (a) instalar la app como privada (`zcli apps:create .`), o
  (b) SOLO para la demo, poner `"secure": false` en el parametro y quitar
  `secure: true` en `app.js` (el token viajaria por el navegador: no usar asi
  en produccion).
- **Moneda**: el contrato expone `amount` como float sin moneda; cual moneda es
  (MXN/COP/CLP) es pregunta abierta de discovery, por eso se muestra el monto
  sin simbolo.
- **Fecha**: `closed_at` es Unix en segundos; se renderiza en la zona horaria
  local del agente (multi-pais: cada agente la ve en su hora).
- El fallback cuando el ticket no tiene Order ID solo **muestra** el email del
  solicitante; la API del MVP se consulta por numero de orden, no por email.

## Validaciones ejecutadas

```bash
python3 -m json.tool manifest.json   # manifest JSON valido
node --check assets/app.js           # sintaxis JS valida
```
