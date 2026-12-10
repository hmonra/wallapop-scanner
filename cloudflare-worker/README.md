# Proxy gratuito para el scanner (Cloudflare Worker)

GitHub Actions usa IPs de datacenter y el WAF de Wallapop (CloudFront) las
bloquea con **403**. Este Worker hace la petición real desde la red de
Cloudflare, que no está bloqueada, y añade la cabecera obligatoria
`X-DeviceOS: 0`.

**Coste: 0 €.** Plan gratuito de Cloudflare Workers = 100 000 peticiones/día.
El scanner hace ~15 peticiones cada 5 min ≈ 4 300/día. Ni te acercas.

Latencia añadida: ~100-200 ms por petición. No afecta a quién llega primero.

---

## Estado actual (2026-12-10): DESPLEGADO Y FUNCIONANDO

- Worker: `wallapop-proxy` en la cuenta Cloudflare del usuario.
- URL: `https://wallapop-proxy.hmonra.workers.dev`
- Token: guardado como secreto `PROXY_TOKEN` en el Worker y como secreto
  `WALLAPOP_PROXY_TOKEN` en GitHub. **No se escribe en el repo.**
- Secretos de GitHub ya configurados: `WALLAPOP_PROXY_URL` y
  `WALLAPOP_PROXY_TOKEN`.
- Verificado contra la API real: 200 + JSON con 40 anuncios en ~300 ms.
- Verificado en GitHub Actions: pasada completa, sin 403, alertas enviadas.

Los pasos de abajo solo hacen falta si algún día hay que recrearlo (cuenta
nueva, cambio de subdominio, etc.).

---

## 1. Crear el Worker (2 minutos, sin tarjeta)

1. Crea una cuenta gratis: <https://dash.cloudflare.com/sign-up>
2. Menú izquierdo: **Workers & Pages** → **Create** → **Worker** → **Deploy**.
3. Botón **Edit code**. Borra todo el contenido y pega el archivo
   [`worker.js`](worker.js) de esta carpeta. Pulsa **Deploy**.
4. Anota la URL que te da, del estilo:
   `https://wallapop-proxy.tuusuario.workers.dev`
5. **Settings** → **Variables and Secrets** → **Add**:
   - Type: **Secret**
   - Name: `PROXY_TOKEN`
   - Value: una frase larga inventada, p. ej. `wllp-8f3k2m9xq1turbo`
   
   Después de añadirlo, pulsa **Deploy** otra vez para que se aplique.

## 2. Probar que funciona

Abre en el navegador (cambiando la URL y el token):

```
https://wallapop-proxy.tuusuario.workers.dev/api/v3/search?keywords=mando%20ps4%20roto&min_sale_price=1&max_sale_price=15&order_by=newest&source=keywords&step=1&limit=10&country_code=ES
```

No se puede poner la cabecera del token desde el navegador, así que la forma
fácil es desde PowerShell:

```powershell
curl.exe -s -H "X-Proxy-Token: wllp-8f3k2m9xq1turbo" `
  "https://wallapop-proxy.tuusuario.workers.dev/api/v3/search?keywords=mando%20ps4%20roto&min_sale_price=1&max_sale_price=15&order_by=newest&source=keywords&step=1&limit=5&country_code=ES"
```

- **`{"data":{"section":...}}`** → funciona. ✅
- **`{"error":"upstream_failed"...}` o HTML de CloudFront** → Cloudflare
  también está bloqueada; habría que ir al plan B (móvil/PC en casa).

## 3. Conectarlo al scanner

En GitHub → repo → **Settings** → **Secrets and variables** → **Actions**:

| Secret | Valor |
|---|---|
| `WALLAPOP_PROXY_URL` | `https://wallapop-proxy.tuusuario.workers.dev` |
| `WALLAPOP_PROXY_TOKEN` | la misma frase del paso 1.5 |

El scanner detecta esas variables automáticamente (`wallapop_get()` en
`wallapop_scanner.py`) y manda todas las peticiones por el Worker. No hay que
tocar el código.

## 4. Verificar

Actions → **Wallapop Scanner** → **Run workflow** y mira el log:

- `[*] Buscando: PS4 rotos/baratos ...` con anuncios y descartes → ✅
- `[!] Wallapop esta bloqueando las peticiones (403)` → el Worker también
  está bloqueado.
