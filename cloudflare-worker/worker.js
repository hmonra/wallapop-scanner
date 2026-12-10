// ============================================================================
//  Proxy para la API de Wallapop  -  Cloudflare Worker (plan gratuito)
// ============================================================================
//  Por que hace falta: GitHub Actions usa IPs de datacenter y el WAF de
//  Wallapop (CloudFront) las corta con 403. Este Worker hace la peticion real
//  desde la red de Cloudflare y le pone la cabecera X-DeviceOS, que es
//  obligatoria. El escaner solo cambia la URL base; la logica es la misma.
//
//  Coste: 0. Plan gratuito de Workers = 100.000 peticiones/dia.
//  El escaner hace ~15 peticiones cada 5 min = ~4.300/dia. Sobra.
//
//  Como desplegarlo (2 minutos, sin tarjeta):
//    1. Crea una cuenta gratis en https://dash.cloudflare.com/sign-up
//    2. Workers & Pages  ->  Create  ->  Worker  ->  Deploy
//    3. "Edit code", borra TODO y pega este archivo. Deploy.
//    4. Settings -> Variables and Secrets -> Add:
//         Type: Secret   Name: PROXY_TOKEN   Value: <una frase larga tuya>
//    5. Copia la URL: https://<nombre>.<tu-subdominio>.workers.dev
//
//  En GitHub: Settings -> Secrets and variables -> Actions -> New secret
//    WALLAPOP_PROXY_URL   = https://<nombre>.<tu-subdominio>.workers.dev
//    WALLAPOP_PROXY_TOKEN = <la misma frase larga>
// ============================================================================

const UPSTREAM = "https://api.wallapop.com";

const UA =
  "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 " +
  "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36";

// Solo se permite /api/v3/... para que el Worker no sirva como proxy abierto.
const ALLOWED_PREFIX = "/api/v3/";

export default {
  async fetch(request, env) {
    const url = new URL(request.url);

    if (request.method !== "GET") {
      return new Response("method not allowed", { status: 405 });
    }
    if (!url.pathname.startsWith(ALLOWED_PREFIX)) {
      return new Response("not found", { status: 404 });
    }
    // Si has configurado el secreto, solo responde a quien lo conozca.
    if (env.PROXY_TOKEN && request.headers.get("x-proxy-token") !== env.PROXY_TOKEN) {
      return new Response("forbidden", { status: 403 });
    }

    let res;
    try {
      res = await fetch(UPSTREAM + url.pathname + url.search, {
        method: "GET",
        headers: {
          "User-Agent": UA,
          Accept: "application/json, text/plain, */*",
          "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
          Origin: "https://es.wallapop.com",
          Referer: "https://es.wallapop.com/",
          // IMPRESCINDIBLE: sin esta cabecera CloudFront devuelve 403.
          "X-DeviceOS": "0",
          "sec-ch-ua": '"Not_A Brand";v="8", "Chromium";v="120", "Google Chrome";v="120"',
          "sec-ch-ua-mobile": "?0",
          "sec-ch-ua-platform": '"Windows"',
          "Sec-Fetch-Dest": "empty",
          "Sec-Fetch-Mode": "cors",
          "Sec-Fetch-Site": "same-site",
        },
        redirect: "follow",
      });
    } catch (e) {
      return new Response(
        JSON.stringify({ error: "upstream_failed", detail: String(e) }),
        { status: 502, headers: { "content-type": "application/json" } }
      );
    }

    const headers = new Headers();
    headers.set(
      "content-type",
      res.headers.get("content-type") || "application/json"
    );
    // Nunca cachear: aqui importa que el anuncio sea el mas reciente.
    headers.set("cache-control", "no-store");
    headers.set("x-proxy-status", String(res.status));

    return new Response(res.body, { status: res.status, headers });
  },
};
