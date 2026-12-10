# Wallapop Scanner 🎮

Script en Python que monitoriza Wallapop y te avisa de nuevos anuncios de
**mandos de PS4 / PS5 rotos o baratos** antes que nadie, filtrando vendedores
sospechosos (cuentas fake / inactivas).

## Qué hace

- Busca continuamente anuncios nuevos (`order_by=newest`) dentro de tu rango de
  precio y palabras clave.
- Descarta anuncios de vendedores sospechosos usando señales públicas de la API
  (cuenta recién creada, sin historial de ventas/compras, sin valoraciones).
- Te avisa por **consola**, **archivo de log** y (opcional) **Telegram / notificación
  de Windows**.

> ⚠️ Nota sobre el filtro "última conexión": Wallapop **no expone** la última
> conexión del vendedor en su API pública (solo aparece en la app móvil). Por eso
> el script usa proxies: cuenta recién creada + cero actividad = muy probablemente
> fake/inactiva. Esto captura la mayoría de los casos que describes.

## Requisitos

- Python 3.10+
- `requests`: `pip install requests`
- `curl_cffi` (recomendado): `pip install curl_cffi` — imita la huella TLS de
  Chrome y reduce el riesgo de que CloudFront/Wallapop bloquee las peticiones.
  Si no está instalado, el script funciona igual con `requests`.
- (Opcional) notificaciones de Windows: `pip install win10toast`

## Instalación

```powershell
cd "D:\Proyecto Walla-Scanner"
pip install requests curl_cffi
```

## Uso

Una sola pasada (ideal para programar con el Task Scheduler):

```powershell
python wallapop_scanner.py --once
```

Modo monitor continuo (se queda corriendo, revisando cada `check_interval_seconds`):

```powershell
python wallapop_scanner.py
```

Configurar Telegram:

```powershell
python wallapop_scanner.py --setup
```

## Configuración (`config.json`)

- `check_interval_seconds`: cada cuánto revisa (en segundos). Por defecto 180
  (3 min). Si se acumulan 2 bloqueos 403 seguidos, el script baja solo a 300 s
  (5 min) para no empeorar el bloqueo.
- Las keywords están agrupadas por PS4/PS5 y son deliberadamente específicas
  ("roto", "piezas", "averiado", "drift"): así los juegos y accesorios no
  ocupan los 40 resultados. Cada keyword extra es una petición más por pasada.
- `location`: lat/lng para centrar la búsqueda (por defecto Madrid, España).
- `searches`: lista de búsquedas. Cada una con `keywords` (puedes poner varias
  variantes), `min_price`, `max_price`, `order_by`.
- `filters`:
  - `min_seller_published`: mínimo de anuncios publicados por el vendedor.
  - `max_seller_account_age_days`: descarta cuentas más viejas que esto (posible inactiva).
  - `require_top_profile_or_sales`: exige perfil top o al menos 1 venta.
  - `exclude_keywords`: descarta títulos que contengan estas palabras.
  - `max_item_age_hours_to_notify`: solo avisa de anuncios más nuevos que esto.
- `notifications`: activa/desactiva consola, log, escritorio y Telegram.

## Automatización (sin dejar la ventana abierta)

Crea una tarea en el **Programador de tareas de Windows** que ejecute:

```
python "D:\Proyecto Walla-Scanner\wallapop_scanner.py" --once
```

cada minuto. De ese modo el script corre en segundo plano y las alertas se
acumulan en `alerts.log` y/o te llegan por Telegram.

## Cómo ajustar tus búsquedas

Edita `config.json` -> `searches`. Ejemplo para mandos PS4 a 5€ o menos y PS5 a
15-18€:

```json
{
  "name": "PS4 baratos",
  "keywords": ["mando ps4", "mando ps4 roto", "ps4 drift"],
  "min_price": 1, "max_price": 5, "order_by": "newest"
}
```

## Si Wallapop devuelve 403

El 403 lo genera CloudFront/WAF de Wallapop. **GitHub Actions usa IPs de
datacenter y están bloqueadas**, así que la solución pasa por salir con otra IP
sin gastar dinero:

### Opción A — Proxy propio en Cloudflare Workers (gratis, mantiene 24/7)

Sigue [`cloudflare-worker/README.md`](cloudflare-worker/README.md). Son 2
minutos y no pide tarjeta: creas un Worker que reenvía las peticiones a
Wallapop añadiendo `X-DeviceOS: 0`, y defines en GitHub los secretos
`WALLAPOP_PROXY_URL` y `WALLAPOP_PROXY_TOKEN`. El scanner los detecta solos.

Coste: 0 €. Límite gratuito: 100 000 peticiones/día (usamos ~4 300).

### Opción B — Ejecutarlo en casa (IP residencial, 100 % seguro)

Móvil Android viejo con Termux, Raspberry Pi o el PC de casa. No hay bloqueo,
pero solo funciona cuando el dispositivo está encendido.

### Qué hace el script si aun así recibe 403

- Aborta la pasada al primer 403 (no insiste ni reintenta en bucle).
- Manda **un solo** aviso silencioso a Telegram (1 por hora como máximo).
- Espera 30 min (luego 60, luego 120) antes de reintentar.

## Notas legales

Wallapop no tiene API pública oficial; este script usa endpoints no documentados
a modo de investigación personal. No hagas demasiadas peticiones seguidas (respeta
el `check_interval_seconds`) para no saturar el servicio. Úsalo bajo tu propia
responsabilidad y respeta los Términos de Servicio de Wallapop.
