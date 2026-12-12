#!/usr/bin/env python3
"""
Wallapop Scanner - Monitor de anuncios de mandos PS4/PS5 rotos o baratos.

Busca continuamente nuevos anuncios en Wallapop que cumplan tus criterios de
precio y palabras clave, filtra vendedores sospechosos (cuentas nuevas, sin
actividad de ventas, etc.) y te avisa por consola, archivo y (opcional) Telegram.

Uso:
    python wallapop_scanner.py          # modo monitor continuo
    python wallapop_scanner.py --once   # una sola pasada (útil para programar con el Task Scheduler)
    python wallapop_scanner.py --seed   # pasada de estreno: marca lo existente como visto sin avisar
    python wallapop_scanner.py --setup  # guía para configurar Telegram

Requiere: requests
    pip install requests
"""

import argparse
import json
import os
import random
import re
import sys
import time
import threading
from datetime import datetime, timezone
from urllib.parse import urlsplit

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

try:
    import requests
except ImportError:
    print("ERROR: falta el modulo 'requests'. Instalalo con: pip install requests")
    sys.exit(1)

# curl_cffi imita la huella TLS/HTTP2 de Chrome. Es opcional: si no esta
# instalado, se usa requests normal. Ayuda a que el WAF de Wallapop no nos
# confunda con un bot, aunque el bloqueo principal es por IP.
try:
    from curl_cffi import requests as curl_requests
    _HAS_CURL_CFFI = True
except Exception:
    curl_requests = None
    _HAS_CURL_CFFI = False

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")

API_BASE = "https://api.wallapop.com/api/v3"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
    "Origin": "https://es.wallapop.com",
    "Referer": "https://es.wallapop.com/",
    # IMPRESCINDIBLE: sin esta cabecera CloudFront devuelve 403.
    "X-DeviceOS": "0",
    "sec-ch-ua": '"Not_A Brand";v="8", "Chromium";v="120", "Google Chrome";v="120"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Windows"',
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-site",
}


# Proxy opcional (Cloudflare Worker) para salir con una IP que Wallapop no
# bloquee. GitHub Actions usa IPs de datacenter y CloudFront las rechaza con
# 403. El Worker hace la peticion real con la cabecera X-DeviceOS.
#   WALLAPOP_PROXY_URL   = https://mi-worker.miusuario.workers.dev
#   WALLAPOP_PROXY_TOKEN = secreto compartido (opcional pero recomendado)
PROXY_URL = (os.environ.get("WALLAPOP_PROXY_URL") or "").rstrip("/")
PROXY_TOKEN = os.environ.get("WALLAPOP_PROXY_TOKEN") or ""


class SearchBlocked(Exception):
    """Wallapop (CloudFront/WAF) devuelve 403: paramos la pasada entera."""


def wallapop_get(url, params=None, timeout=20):
    """GET contra la API de Wallapop usando la mejor huella disponible."""
    if PROXY_URL:
        headers = dict(HEADERS)
        if PROXY_TOKEN:
            headers["X-Proxy-Token"] = PROXY_TOKEN
        path = urlsplit(url).path  # p. ej. /api/v3/search
        return requests.get(f"{PROXY_URL}{path}", params=params,
                            headers=headers, timeout=timeout)
    if _HAS_CURL_CFFI:
        try:
            return curl_requests.get(
                url, params=params, headers=HEADERS, timeout=timeout,
                impersonate="chrome",
            )
        except Exception:
            # Si curl_cffi falla (red, version, etc.) probamos con requests.
            pass
    return requests.get(url, params=params, headers=HEADERS, timeout=timeout)

# Persistencia de estado en GitHub Gist (usado en GitHub Actions). Se configura
# con la variable de entorno GITHUB_TOKEN y el id de gist en config.json.
GH_STATE = {
    "gist_id": os.environ.get("WALLAPOP_GIST_ID", ""),
    "token": os.environ.get("GITHUB_TOKEN", ""),
}


def load_config():
    if not os.path.exists(CONFIG_PATH):
        print(f"ERROR: no existe {CONFIG_PATH}")
        sys.exit(1)
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def load_state(state_file):
    # Si hay Gist configurado (modo GitHub Actions), cargar desde ahi
    gist = GH_STATE.get("gist_id")
    token = GH_STATE.get("token")
    if gist and token:
        try:
            r = requests.get(
                f"https://api.github.com/gists/{gist}",
                headers={"Authorization": f"token {token}"},
                timeout=15,
            )
            if r.status_code == 200:
                files = r.json().get("files", {})
                if state_file in files:
                    return json.loads(files[state_file]["content"])
        except Exception as e:
            log_error(f"No se pudo cargar estado del Gist: {e}", key="gist_load")
    path = os.path.join(BASE_DIR, state_file)
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            try:
                return json.load(f)
            except json.JSONDecodeError:
                return {"seen": []}
    return {"seen": []}


def save_state(state_file, state):
    gist = GH_STATE.get("gist_id")
    token = GH_STATE.get("token")
    if gist and token:
        try:
            content = json.dumps(state, ensure_ascii=False, indent=2)
            r = requests.patch(
                f"https://api.github.com/gists/{gist}",
                headers={"Authorization": f"token {token}"},
                json={"files": {state_file: {"content": content}}},
                timeout=15,
            )
            if r.status_code not in (200, 201):
                log_error(f"No se pudo guardar estado en Gist: {r.status_code}", key="gist_save")
            return
        except Exception as e:
            log_error(f"Error guardando estado en Gist: {e}", key="gist_save")
    path = os.path.join(BASE_DIR, state_file)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def search_items(keywords, min_price, max_price, order_by, location):
    params = {
        "keywords": keywords,
        "min_sale_price": min_price,
        "max_sale_price": max_price,
        "order_by": order_by,
        "source": "keywords",
        "step": 1,
        "limit": 40,
        "latitude": location["latitude"],
        "longitude": location["longitude"],
        "country_code": location.get("country_code", "ES"),
    }
    data = None
    for attempt in range(3):
        try:
            r = wallapop_get(f"{API_BASE}/search", params=params, timeout=20)
            if r.status_code == 403:
                # CloudFront/WAF nos ha bloqueado: no insistir (empeora el
                # bloqueo). Abortamos la pasada entera y avisamos UNA vez.
                log_error(
                    "Wallapop esta bloqueando las peticiones (403). "
                    "Pauso los escaneos y lo reintento mas tarde.",
                    key="wallapop_blocked",
                    cooldown=21600,
                )
                raise SearchBlocked()
            if r.status_code == 429:
                wait = 5 * (attempt + 1)
                print(f"  [!] Rate limit (429) en búsqueda '{keywords}'. Esperando {wait}s...")
                time.sleep(wait)
                continue
            r.raise_for_status()
            data = r.json()
            break
        except SearchBlocked:
            raise
        except Exception as e:
            if attempt < 2:
                print(f"  [!] Error en búsqueda '{keywords}': {e}")
                time.sleep(2)
                continue
            log_error(f"Error en búsqueda '{keywords}': {e}", key=f"search:{keywords}")
            return []

    items = []
    if data:
        section = data.get("data", {}).get("section")
        if section and isinstance(section, dict):
            payload = section.get("payload", {})
            items = payload.get("items", []) if isinstance(payload, dict) else []
        # Fallback por si la estructura cambia
        if not items:
            items = data.get("data", {}).get("items", []) or data.get("search_objects", [])
    return items


def _get_json(url, retries=3):
    for attempt in range(retries):
        try:
            r = wallapop_get(url, timeout=15)
            if r.status_code == 403:
                log_error(
                    "Wallapop esta bloqueando las peticiones (403). "
                    "Pauso los escaneos y lo reintento mas tarde.",
                    key="wallapop_blocked",
                    cooldown=21600,
                )
                raise SearchBlocked()
            if r.status_code == 429:
                wait = 5 * (attempt + 1)
                print(f"  [!] Rate limit (429). Esperando {wait}s...")
                time.sleep(wait)
                continue
            r.raise_for_status()
            return r.json()
        except SearchBlocked:
            raise
        except Exception as e:
            if attempt < retries - 1:
                time.sleep(2)
                continue
            log_error(f"Error obteniendo {url}: {e}", key="api_detail")
            return None
    return None


def get_user(user_id):
    return _get_json(f"{API_BASE}/users/{user_id}")


def get_user_stats(user_id):
    return _get_json(f"{API_BASE}/users/{user_id}/stats")


def user_is_suspicious(user, stats, filters, now_ms):
    """Devuelve (es_sospechoso, motivo, contadores).

    Por defecto el filtro anti-fake esta DESACTIVADO: no se descarta a nadie,
    porque un vendedor real puede acabar de crear la cuenta para subir justo
    ese anuncio y no queremos perdernos la ganga. Los contadores del vendedor
    se siguen mostrando en el aviso para que TU decidas si escribirle.

    Para reactivarlo: pon "enable_antifake": true en config.json -> filters.
    """
    counters = {"publish": 0, "sells": 0, "buys": 0, "reviews": 0}
    if stats:
        c = stats.get("counters", {})
        if isinstance(c, dict):
            for k in counters:
                counters[k] = c.get(k, 0) or 0
        elif isinstance(c, list):
            for entry in c:
                if isinstance(entry, dict) and "type" in entry:
                    counters[entry.get("type")] = entry.get("value") or 0

    if not filters.get("enable_antifake", False):
        return False, "", counters

    published = counters["publish"]
    sells = counters["sells"]
    buys = counters["buys"]
    reviews = counters["reviews"]

    reg = user.get("register_date")
    if reg:
        age_days = (now_ms - reg) / 86400000.0
        max_new = filters.get("max_new_account_age_days", 30)
        if age_days < max_new and sells == 0 and buys == 0 and reviews == 0:
            return True, f"cuenta de solo {age_days:.0f} dias y sin actividad", counters

    min_published = filters.get("min_seller_published", 0)
    if min_published > 0 and published < min_published:
        return True, f"solo {published} anuncios publicados", counters

    if filters.get("require_top_profile_or_sales", False):
        if not user.get("is_top_profile") and sells == 0:
            return True, "sin ventas ni perfil top (posible cuenta fake)", counters

    if stats is not None and sells == 0 and buys == 0 and reviews == 0 and published == 0:
        return True, "sin historial de actividad (posible cuenta fake)", counters

    return False, "", counters


_KW_RE_CACHE = {}


def _kw_regex(kw):
    """Regex de palabra completa (con plural -s/-es) para una keyword.

    Evita los falsos positivos del matching por subcadena: 'media' ya no
    coincide con 'multimedia' ni 'gen' con 'urgente'. Las frases (con espacio)
    se buscan tal cual.
    """
    key = (kw or "").strip().lower()
    if not key:
        return None
    rx = _KW_RE_CACHE.get(key)
    if rx is None:
        if " " in key:
            rx = re.compile(re.escape(key))
        else:
            rx = re.compile(
                r"(?<![0-9a-záéíóúüñ])" + re.escape(key)
                + r"(?:s|es)?(?![0-9a-záéíóúüñ])"
            )
        _KW_RE_CACHE[key] = rx
    return rx


def text_matches(title, keywords):
    """Devuelve la primera keyword que aparece en el titulo (o None)."""
    t = (title or "").lower()
    for kw in keywords:
        rx = _kw_regex(kw)
        if rx and rx.search(t):
            return kw
    return None


def title_has_excluded(title, exclude_keywords):
    return text_matches(title, exclude_keywords)


def item_age_hours(created_at_ms, now_ms):
    return (now_ms - created_at_ms) / 3600000.0


def format_age(age_h):
    """Convierte horas (float) a texto legible: 'hace 14 h 6 min'."""
    total_min = int(age_h * 60)
    if total_min < 1:
        return "hace menos de 1 min"
    if total_min < 60:
        return f"hace {total_min} min"
    hours = total_min // 60
    minutes = total_min % 60
    if minutes == 0:
        return f"hace {hours} h"
    return f"hace {hours} h {minutes} min"


def haversine_km(lat1, lon1, lat2, lon2):
    """Distancia en km entre dos coords usando la formula de Haversine."""
    import math
    r = 6371.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return r * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def distance_from_user(item_loc, user_loc):
    """Devuelve '~NNN km' o '' si falta alguna coord."""
    try:
        lat = float(item_loc.get("latitude"))
        lon = float(item_loc.get("longitude"))
        ulat = float(user_loc.get("latitude"))
        ulon = float(user_loc.get("longitude"))
        km = haversine_km(lat, lon, ulat, ulon)
        if km < 1:
            return "a menos de 1 km"
        return f"a ~{int(round(km))} km"
    except (TypeError, ValueError, AttributeError):
        return ""


def resolve_telegram_chat_id(token):
    """Intenta obtener el chat_id del ultimo mensaje recibido por el bot."""
    try:
        r = requests.get(f"https://api.telegram.org/bot{token}/getUpdates", timeout=15)
        data = r.json()
        if data.get("ok") and data.get("result"):
            for upd in reversed(data["result"]):
                chat = (upd.get("message") or upd.get("edited_message") or {}).get("chat")
                if chat and chat.get("id"):
                    return str(chat["id"])
    except Exception:
        pass
    return None


def log_telegram(line):
    try:
        with open(os.path.join(BASE_DIR, "telegram.log"), "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def send_telegram(cfg, message, disable_notification=None):
    t = cfg.get("notifications", {}).get("telegram", {})
    if not t.get("enabled"):
        return False
    token = t.get("bot_token")
    chat_id = t.get("chat_id")
    if not token:
        return False
    if not chat_id:
        chat_id = resolve_telegram_chat_id(token)
        if chat_id:
            t["chat_id"] = chat_id
            try:
                with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                raw.setdefault("notifications", {}).setdefault("telegram", {})["chat_id"] = chat_id
                with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                    json.dump(raw, f, ensure_ascii=False, indent=2)
                print(f"  [i] chat_id de Telegram guardado: {chat_id}")
            except Exception:
                pass
    if not chat_id:
        return False
    # Por defecto: silencio nocturno de 22:00 a 08:00 (hora peninsular ES).
    # Si disable_notification=None se aplica la regla horaria;
    # si es True/False se fuerza ese valor.
    if disable_notification is None:
        es_hour = (datetime.now(timezone.utc).hour + 2) % 24
        silent = 22 <= es_hour or es_hour < 8
    else:
        silent = disable_notification
    last_err = None
    for attempt in range(3):
        try:
            r = requests.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={"chat_id": chat_id, "text": message, "parse_mode": "HTML",
                      "disable_notification": silent},
                timeout=10,
            )
            j = r.json()
            if j.get("ok"):
                return True
            last_err = j.get("description")
            log_telegram(f"FAIL {r.status_code} {j.get('description')} :: {message[:60]}")
        except Exception as e:
            last_err = str(e)
            log_telegram(f"EXC {e} :: {message[:60]}")
        time.sleep(1)
    print(f"  [!] Telegram NO enviado: {last_err}")
    return False


CFG = None
_ERROR_LAST_SENT = {}
_ERROR_COOLDOWN = 900  # 15 min entre reenvios del mismo error


def log_error(message, key=None, cooldown=None):
    """Imprime el error por consola y lo envia a Telegram en silencio (como log).

    No suena ni vibra (disable_notification=True). Errores identicos se
    reenvian como mucho una vez cada `cooldown` segundos (15 min por defecto)
    para no saturar. Los bloqueos 403 usan 6 h (1 aviso por run).
    """
    print(f"  [!] {message}")
    if CFG is None:
        return
    if key is None:
        key = message
    limit = _ERROR_COOLDOWN if cooldown is None else cooldown
    now = time.time()
    if now - _ERROR_LAST_SENT.get(key, 0) < limit:
        return
    _ERROR_LAST_SENT[key] = now
    try:
        send_telegram(CFG, f"⚠️ <b>Wallapop Scanner - error</b>\n{message}",
                      disable_notification=True)
    except Exception:
        pass


def notify(cfg, items_to_report, search_name):
    n = cfg.get("notifications", {})
    if not items_to_report:
        return

    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines = [f"[ALERTA] {ts} - {search_name} - {len(items_to_report)} nuevo(s) anuncio(s)"]
    for it in items_to_report:
        lines.append("-" * 50)
        lines.append(f"  {it['title']}")
        lines.append(f"  Precio: {it['price']} EUR  |  {it['location']}")
        lines.append(f"  Vendedor: {it['seller']}  ({it['seller_info']})")
        lines.append(f"  Publicado: {it['age']}  |  {it['shipping']}  |  {it['interest']}  |  {it['distance']}")
        lines.append(f"  {it['url']}")

    msg = "\n".join(lines)

    if n.get("console", True):
        print("\n" + msg + "\n")

    if n.get("log_file"):
        log_path = os.path.join(BASE_DIR, n["log_file"])
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(msg + "\n\n")

    if n.get("desktop", True):
        try:
            from win10toast import ToastNotifier
            ToastNotifier().show_toast(
                f"Wallapop: {search_name}",
                f"{len(items_to_report)} nuevo(s) anuncio(s). Primero: {items_to_report[0]['title'][:60]}",
                duration=10,
            )
        except Exception:
            pass

    # Telegram: UN mensaje por anuncio (enlace clicable), para que cada alerta
    # llegue por separado y se pueda tocar directo. Respeta el limite de 4096
    # chars y pausa entre envios para no saturar la API de Telegram.
    header = f"🔎 <b>Wallapop - {search_name}</b>"
    tg_sent = 0
    for it in items_to_report:
        tg = (
            f"{header}\n"
            f"────────────────────────────\n"
            f"🔔 <a href=\"{it['url']}\">{it['title']}</a>\n"
            f"💶 {it['price']} EUR   📍 {it['location']} ({it['distance']})\n"
            f"{it['shipping']}   ·   {it['interest']}\n"
            f"👤 {it['seller']} · {it['seller_info']}\n"
            f"🕒 {it['age']}\n"
            f"🔗 {it['url']}"
        )
        if len(tg) > 4000:
            tg = tg[:3990] + "..."
        ok = send_telegram(cfg, tg)
        if ok:
            tg_sent += 1
        time.sleep(0.5)
    print(f"  [i] Telegram: enviados {tg_sent}/{len(items_to_report)} para '{search_name}'")


def run_once(cfg, initial=False, seed=False):
    run_once._reports = {}
    state = load_state(cfg.get("state_file", "seen_items.json"))
    seen = set(state.get("seen", []))
    # Pasada de estreno (seed): marca como vistos los anuncios que ya existian
    # para no enviar una rafaga de anuncios viejos al anadir keywords nuevas.
    # Se activa una sola vez con "seed_on_next_run" y queda registrado en el
    # estado (Gist), asi no se repite en cada turno.
    if not seed:
        seed = bool(cfg.get("seed_on_next_run")) and not state.get("seed_done")
    if seed:
        initial = False
        print("[*] Pasada SEED: marco los anuncios existentes como vistos (sin avisar).")
    now_ms = int(time.time() * 1000)
    new_count = 0
    initial_limit = cfg.get("initial_send_count", 10)

    # Contador de pasadas independiente del latido (pass_count se resetea
    # cuando hay anuncios nuevos). Sirve para decidir cuando hacer un escaneo
    # completo con todas las keywords.
    total_passes = int(state.get("total_passes", 0)) + 1
    state["total_passes"] = total_passes
    full_every = max(1, int(cfg.get("full_scan_every_n_passes", 3)))
    full_scan = ((total_passes - 1) % full_every == 0)

    # Resolver y guardar el chat_id de Telegram al arrancar (si esta vacio)
    tcfg = cfg.get("notifications", {}).get("telegram", {})
    if tcfg.get("enabled") and tcfg.get("bot_token") and not tcfg.get("chat_id"):
        resolved = resolve_telegram_chat_id(tcfg["bot_token"])
        if resolved:
            tcfg["chat_id"] = resolved
            try:
                with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                    json.dump(cfg, f, ensure_ascii=False, indent=2)
                print(f"  [i] chat_id de Telegram guardado: {resolved}")
            except Exception:
                pass

    for s in cfg.get("searches", []):
        name = s.get("name", s.get("keywords"))
        keywords_list = s.get("keywords", [])
        # En las pasadas rapidas usamos solo las keywords prioritarias (las
        # que cubren el 90% de los anuncios). Cada N pasadas se hace un barrido
        # completo con todas las variantes como red de seguridad.
        priority = s.get("priority_keywords")
        if priority:
            if not full_scan:
                keywords_list = priority
            mode = "completa" if full_scan else "rapida"
        else:
            mode = "completa"
        min_p = s.get("min_price", 1)
        max_p = s.get("max_price", 100)
        order = s.get("order_by", "newest")
        loc = cfg.get("location", {})
        flt = cfg.get("filters", {})
        max_age = flt.get("max_item_age_hours_to_notify", 72)

        print(f"[*] Buscando: {name} ({mode}) ({keywords_list})")
        collected = {}
        for kw in keywords_list:
            for it in search_items(kw, min_p, max_p, order, loc):
                collected[it["id"]] = it
            # Pequena pausa entre keywords para no lanzar una rafaga.
            time.sleep(random.uniform(0.8, 1.8))

        for it in collected.values():
            if it["id"] in seen:
                continue

            # Filtro por edad del anuncio
            age_h = item_age_hours(it.get("created_at", now_ms), now_ms)
            if age_h > max_age:
                seen.add(it["id"])
                continue

            title = it.get("title", "") or ""

            # Modo seed: nos basta con marcar como visto lo que ya existia.
            # Dejamos sin marcar lo publicado en los ultimos minutos para que
            # la siguiente pasada normal lo avise como novedad.
            if seed:
                if age_h * 60 < float(cfg.get("seed_keep_minutes", 15)):
                    continue
                seen.add(it["id"])
                continue

            # La API a veces ignora el rango de precio pedido: guardia local.
            price = (it.get("price") or {}).get("amount")
            if price is None or price < min_p or price > max_p:
                seen.add(it["id"])
                print(f"  [-]Descartado (precio {price} fuera de {min_p}-{max_p}): {title}")
                continue

            # Solo anuncios del pais configurado (evita envios PT/IT caros).
            allowed_cc = flt.get("allowed_countries") or []
            cc = (it.get("location") or {}).get("country_code")
            if allowed_cc and cc and cc.upper() not in [c.upper() for c in allowed_cc]:
                seen.add(it["id"])
                print(f"  [-]Descartado (pais {cc}): {title}")
                continue

            # Descarta videojuegos por taxonomia: la palabra "control" del
            # titulo puede colar juegos tipo "Edge of Control". Solo se
            # conservan si el titulo menciona claramente un mando.
            tax = it.get("taxonomy")
            if isinstance(tax, list) and tax and isinstance(tax[-1], dict):
                hoja = str(tax[-1].get("name", "")).strip().lower()
                if hoja == "videojuegos":
                    fuertes = ["mando", "dualshock", "dualsense", "controlador", "sixaxis"]
                    if not text_matches(title, fuertes):
                        seen.add(it["id"])
                        print(f"  [-]Descartado (videojuego): {title}")
                        continue

            excl = title_has_excluded(title, flt.get("exclude_keywords", []))
            if excl:
                seen.add(it["id"])
                print(f"  [-]Descartado (contiene '{excl}'): {title}")
                continue

            # Filtro de relevancia: el titulo debe mencionar alguna de estas
            # palabras (util para descartar juegos/accesorios que Wallapop
            # devuelve igual con la keyword "mando ps4").
            must = flt.get("must_mention", [])
            if must and not text_matches(title, must):
                seen.add(it["id"])
                print(f"  [-]Descartado (no es mando): {title}")
                continue

            req_kw = flt.get("require_keywords_in_title", [])
            if req_kw and not text_matches(title, req_kw):
                seen.add(it["id"])
                continue

            # Filtro de originalidad: descarta mandos no oficiales / third-party
            if flt.get("require_original", False):
                non_original = [
                    "compatible", "alternativo", "alternativa", "generico", "marca",
                    "third party", "third-party", "no original", "no oficial", "reacondicionado",
                    "recambio", "universal", "clone", "clon", "fake", "imitation",
                ]
                if text_matches(title, non_original):
                    seen.add(it["id"])
                    print(f"  [-]Descartado (no original): {title}")
                    continue

            # Filtro anti-fake: inspeccionar vendedor
            uid = it.get("user_id")
            user = get_user(uid) if uid else None
            stats = get_user_stats(uid) if uid else None
            time.sleep(0.4)
            susp, reason, counters = user_is_suspicious(user, stats, flt, now_ms)
            if susp:
                seen.add(it["id"])
                print(f"  [-]Descartado (vendedor sospechoso: {reason}): {title}")
                continue

            seller_name = (user or {}).get("micro_name", "desconocido")
            seller_info = f"top={ (user or {}).get('is_top_profile') }"
            seller_info += f" | pub={counters['publish']} vend={counters['sells']} comp={counters['buys']}"

            # Modo de venta: si el vendedor NO acepta envio, es solo en persona
            # (recogida en mano). Util para descartar vendedores lejanos.
            ship = it.get("shipping", {})
            allows_shipping = ship.get("user_allows_shipping", True) if isinstance(ship, dict) else True
            shipping_tag = "📦 Envío" if allows_shipping else "🤝 Solo en persona"

            # Interes en el anuncio: la API individual devuelve 'counters' con
            # views/favorites/conversations (esto es lo que muestra la extension
            # Wallapopchattrack). Solo lo consultamos para anuncios nuevos.
            conv = views = 0
            detail = _get_json(f"{API_BASE}/items/{it['id']}")
            if isinstance(detail, dict):
                c = detail.get("counters", {})
                if isinstance(c, dict):
                    conv = c.get("conversations", 0) or 0
                    views = c.get("views", 0) or 0
            interest_tag = f"💬 {conv} contactos" + (f" · 👀 {views} vistas" if views else "")
            time.sleep(0.4)

            # Distancia desde la ubicacion base del usuario (config.location)
            user_loc = cfg.get("location", {})
            dist_tag = distance_from_user(it.get("location", {}), user_loc)

            seen.add(it["id"])
            new_count += 1
            it_url = f"https://es.wallapop.com/item/{it.get('web_slug', it['id'])}"
            report = {
                "title": title,
                "price": it.get("price", {}).get("amount"),
                "location": it.get("location", {}).get("city", "??"),
                "seller": seller_name,
                "seller_info": seller_info,
                "age": format_age(age_h),
                "url": it_url,
                "shipping": shipping_tag,
                "interest": interest_tag,
                "distance": dist_tag,
            }
            if not hasattr(run_once, "_reports"):
                run_once._reports = {}
            run_once._reports.setdefault(name, []).append(report)

    # Notificar agrupado por búsqueda
    reports = getattr(run_once, "_reports", {})
    if initial:
        # En el envio inicial mandamos los N ultimos validos como prueba,
        # sin importar si ya se habian visto.
        for sname in reports:
            reports[sname] = reports[sname][-initial_limit:]
        header_msg = (f"🚀 <b>Wallapop Scanner iniciado</b>\n"
                      f"Te enviare un maximo de {initial_limit} anuncios de prueba por busqueda. "
                      f"Luego solo te avisare de los NUEVOS cada ciclo.")
        send_telegram(cfg, header_msg)
        time.sleep(0.5)
    for sname, items in reports.items():
        print(f"  [i] Notificando {len(items)} anuncios de '{sname}'")
        notify(cfg, items, sname)
    run_once._reports = {}

    # Recortar seen para no crecer indefinidamente
    if len(seen) > 5000:
        seen = set(list(seen)[-3000:])
    state["seen"] = list(seen)
    if seed:
        state["seed_done"] = True
        print(f"[*] Seed completado: {len(seen)} anuncios en estado.")

    # Heartbeat: contamos SOLO pasadas sin novedad. Si hay anuncios nuevos,
    # reiniciamos el contador a 0 (no queremos latidos tras actividad real).
    hb = cfg.get("heartbeat", {})
    every = hb.get("every_n_passes", 6)
    if new_count == 0:
        pass_count = state.get("pass_count", 0) + 1
    else:
        pass_count = 0
    state["pass_count"] = pass_count
    save_state(cfg.get("state_file", "seen_items.json"), state)

    if hb.get("enabled") and new_count == 0 and not seed:
        if pass_count % every == 0:
            msg = (f"💓 <b>Wallapop Scanner - latido</b>\n"
                   f"Pasada #{pass_count} realizada. 0 mandos nuevos encontrados.\n"
                   f"El scanner sigue activo y vigilando.")
            ok = send_telegram(cfg, msg, disable_notification=True)
            print(f"  [i] Heartbeat enviado: {ok} (pass {pass_count}, every {every})")

    print(f"[+] Pasada completada. {new_count} nuevo(s) anuncio(s) en Total.")
    return new_count


def dispatch_successor():
    """Encadena el siguiente run de este mismo workflow, sin depender del cron.

    El planificador de GitHub no es fiable: el 11/12/2026 se salto seguidos los
    ticks de */15 (no creo ningun run) y en dias anteriores acumulo retrasos de
    1-2 h. Por eso cada turno lanza el siguiente nada mas arrancar: ese run
    queda EN COLA (grupo de concurrencia) y toma el relevo justo cuando este
    termina. El cron se mantiene solo como red de seguridad.
    GITHUB_TOKEN puede lanzar workflow_dispatch (requiere actions: write).
    """
    token = os.environ.get("GH_ACTIONS_TOKEN", "")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if not (token and repo):
        return False
    ref = os.environ.get("GITHUB_REF_NAME") or "main"
    url = f"https://api.github.com/repos/{repo}/actions/workflows/scan.yml/dispatches"
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    for attempt in range(1, 5):
        try:
            r = requests.post(url, headers=headers, json={"ref": ref}, timeout=20)
            if r.status_code in (201, 204):
                print("[*] Siguiente turno encadenado (workflow_dispatch).")
                return True
            print(f"  [!] No se pudo encadenar el siguiente turno: HTTP {r.status_code}")
            if r.status_code in (401, 403):   # token sin permiso: no insistir
                break
        except Exception as e:
            print(f"  [!] Error encadenando el siguiente turno: {e}")
        time.sleep(5 * attempt)
    log_error("No se pudo encadenar el siguiente turno del workflow", key="dispatch")
    return False


def main():
    parser = argparse.ArgumentParser(description="Wallapop Scanner")
    parser.add_argument("--once", action="store_true", help="Ejecuta una sola pasada y sale")
    parser.add_argument("--seed", action="store_true", help="Pasada de estreno: marca los anuncios existentes como vistos sin avisar")
    parser.add_argument("--initial", action="store_true", help="En la primera pasada envia los N ultimos anuncios validos como prueba")
    parser.add_argument("--setup", action="store_true", help="Ayuda para configurar Telegram")
    args = parser.parse_args()

    if args.setup:
        print("Para recibir alertas por Telegram:")
        print("1. Habla con @BotFather en Telegram y crea un bot ( /newbot ).")
        print("2. Copia el token que te da y pégalo en config.json -> notifications.telegram.bot_token")
        print("3. Escribe a @myidbot y copia tu chat_id en notifications.telegram.chat_id")
        print("4. Pon notifications.telegram.enabled = true")
        return

    cfg = load_config()
    global CFG
    CFG = cfg
    # El token de Telegram se inyecta como variable de entorno (GitHub Secret)
    # para NO commitearlo en repos publicos. Si existe la env, la usamos.
    env_token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if env_token:
        cfg.setdefault("notifications", {}).setdefault("telegram", {})["bot_token"] = env_token
    interval = cfg.get("check_interval_seconds", 60)

    print(f"=== Wallapop Scanner iniciado ===")
    print(f"Intervalo: {interval}s | Búsquedas: {len(cfg.get('searches', []))}")

    if args.once or args.seed:
        try:
            run_once(cfg, initial=args.initial, seed=args.seed)
        except SearchBlocked:
            print("  [!] Wallapop bloqueo la peticion (403). Saliendo.")
        return

    first = True
    block_strikes = 0
    BLOCK_BASE = 1800   # primera espera tras un 403: 30 min
    BLOCK_MAX = 7200    # tope: 2 h
    # Turno maximo: tras N minutos el proceso termina LIMPIAMENTE para que el
    # siguiente run del cron tome el relevo. Asi un fallo del planificador de
    # GitHub no nos deja 6 h a ciegas: como mucho se pierden unos minutos.
    max_minutes = float(os.environ.get("SCANNER_MAX_MINUTES") or 0)
    started = time.time()
    if max_minutes:
        print(f"Duración maxima de este turno: {max_minutes:.0f} min")
    # Encadenamos el siguiente turno nada mas arrancar (solo en Actions): queda
    # en cola y arranca cuando este acabe, aunque el cron de GitHub falle.
    chained = False
    if os.environ.get("GITHUB_ACTIONS") == "true":
        chained = dispatch_successor()

    def hand_off():
        # Si al arrancar no se pudo encadenar, reintentamos antes de salir.
        nonlocal chained
        if not chained:
            chained = dispatch_successor()

    # Watchdog: si una pasada se bloquea (red colgada, etc.) mas de este tiempo,
    # forzamos la salida del proceso para que GitHub Actions lo reinicie en el
    # proximo ciclo en vez de dejar un run zombie "in progress" para siempre.
    # 300s: una pasada normal tarda 10-30s, pero si hay muchos anuncios nuevos
    # consulta vendedor/detalle de cada uno y puede acercarse a 2 min.
    PASS_TIMEOUT = 300

    def _watchdog():
        print(f"[!] Watchdog: pasada bloqueada > {PASS_TIMEOUT}s. Abortando proceso.")
        log_error(f"Watchdog: pasada bloqueada > {PASS_TIMEOUT}s. Abortando proceso.", key="watchdog")
        os._exit(1)

    while True:
        timer = threading.Timer(PASS_TIMEOUT, _watchdog)
        timer.daemon = True
        timer.start()
        try:
            run_once(cfg, initial=(first and args.initial))
            block_strikes = 0
        except SearchBlocked:
            # Cortamos el watchdog antes de dormir: si no, saltaria a los 180s.
            timer.cancel()
            block_strikes += 1
            # A los 2 bloqueos bajamos el ritmo de forma permanente en este
            # proceso: probablemente la IP de salida esta marcada y machacar
            # solo empeora las cosas.
            if block_strikes >= 2 and interval < 300:
                interval = 300
                print("  [!] 2 bloqueos seguidos: bajo el intervalo a 300s.")
            wait = min(BLOCK_BASE * (2 ** (block_strikes - 1)), BLOCK_MAX)
            print(f"  [!] Wallapop devolvio 403 (WAF). "
                  f"Reintento en {wait // 60} min (intento {block_strikes}).")
            first = False
            # Si el turno se acaba durante la espera, salimos y que el cron
            # arranque uno nuevo (que reintentara con la espera ya cumplida).
            if max_minutes and (time.time() - started + wait) / 60.0 > max_minutes:
                print("[*] Turno agotado esperando tras el 403. Salgo.")
                hand_off()
                break
            time.sleep(wait)
            continue
        except Exception as e:
            log_error(f"Error inesperado: {e}", key="loop")
        finally:
            timer.cancel()
        first = False
        # Jitter: pequeña variacion aleatoria para no ir siempre a piñon fijo.
        wait_s = interval * random.uniform(0.9, 1.1)
        if max_minutes and (time.time() - started + wait_s) / 60.0 > max_minutes:
            print(f"[*] Turno completado ({(time.time() - started) / 60:.0f} min). "
                  f"Salgo para que arranque el siguiente turno.")
            hand_off()
            break
        print(f"[*] Esperando {int(wait_s)}s...\n")
        time.sleep(wait_s)


if __name__ == "__main__":
    main()
