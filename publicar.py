"""Publicación: Instagram con tu app de Meta (subida directa a Meta) y TikTok con Zernio. Avisos por Telegram.

REDES (variable): redes donde trabaja el bot, p. ej. "instagram" o "instagram,tiktok".

Instagram (secreto IG_CUENTAS, una lista JSON):
  [{"nombre": "gta_clips1", "ig_id": "1784...", "token": "TOKEN_DE_PAGINA"}, ...]
TikTok: ZERNIO_API_KEY. Las cuentas de TikTok se leen solas de Zernio. Admite varias claves separadas
por coma (una por cuenta de Zernio): cada TikTok se publica con la clave de la cuenta donde está conectado.
El vídeo se sube una vez al almacenamiento de Zernio y ese enlace lo usan las dos redes.
"""
import json
import os
import time

import requests

ZERNIO = "https://zernio.com/api/v1"
GRAPH = "https://graph.facebook.com/" + os.environ.get("GRAPH_VERSION", "v21.0")


class ErrorPublicar(Exception):
    pass


# ---------------------------------------------------------------- Zernio

def claves_zernio():
    return [c.strip() for c in os.environ.get("ZERNIO_API_KEY", "").replace(";", ",").replace("\n", ",").split(",")
            if c.strip()]


def _z(metodo, ruta, reintentar=True, clave=None, **kw):
    """reintentar=False en lo que crea un post: repetirlo podría publicar el mismo clip dos veces."""
    clave = clave or (claves_zernio() or [""])[0]
    if not clave:
        raise ErrorPublicar("Falta ZERNIO_API_KEY")
    intentos = 4 if reintentar else 1
    for intento in range(intentos):
        try:
            r = requests.request(metodo, ZERNIO + ruta, headers={"Authorization": f"Bearer {clave}"}, timeout=120, **kw)
        except requests.RequestException as e:
            if intento == intentos - 1:
                raise ErrorPublicar(f"Zernio {ruta}: sin conexión ({e})")
            time.sleep(10 * (intento + 1))
            continue
        if r.status_code in (429, 500, 502, 503, 504) and intento < intentos - 1:
            time.sleep(15 * (intento + 1))
            continue
        break
    if r.status_code >= 400:
        raise ErrorPublicar(f"Zernio {ruta}: HTTP {r.status_code} {r.text[:300]}")
    return r.json() if r.content else {}


def cuentas_tiktok():
    """[{nombre, account_id, profile_id}] de las cuentas de TikTok conectadas en Zernio."""
    cuentas, vistas = [], set()
    for i, clave in enumerate(claves_zernio()):
        datos = _z("GET", "/accounts", clave=clave)
        lista = datos.get("accounts", datos.get("data", [])) if isinstance(datos, dict) else datos
        for a in lista:
            if a.get("platform") != "tiktok" or not a.get("isActive", True) or a["_id"] in vistas:
                continue
            vistas.add(a["_id"])
            cuentas.append({"red": "tiktok", "nombre": a.get("username") or a.get("displayName") or a["_id"],
                            "account_id": a["_id"], "profile_id": a.get("profileId"), "zernio": i})
    return cuentas


def _clave(i):
    claves = claves_zernio()
    return claves[int(i or 0)] if claves and int(i or 0) < len(claves) else (claves or [None])[0]


def redes_activas():
    return [r.strip().lower() for r in os.environ.get("REDES", "instagram").split(",") if r.strip()]


def alojar(archivo):
    """Enlace público al clip para publicarlo más tarde (modo botón o TikTok).
    Con Zernio usa su almacenamiento; sin Zernio, un release del propio repositorio (público)."""
    if claves_zernio():
        return subir(archivo)
    repo, token = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GH_TOKEN")
    if not repo or not token:
        raise ErrorPublicar("No hay dónde alojar el clip: falta ZERNIO_API_KEY o GH_TOKEN")
    import subprocess
    nombre = os.path.basename(archivo)
    subprocess.run(["gh", "release", "view", "clips", "-R", repo], capture_output=True) \
        .returncode == 0 or subprocess.run(["gh", "release", "create", "clips", "-R", repo, "--title", "Clips pendientes",
                                            "--notes", "Clips esperando el botón Publicar"], check=True)
    subprocess.run(["gh", "release", "upload", "clips", archivo, "-R", repo, "--clobber"], check=True)
    return f"https://github.com/{repo}/releases/download/clips/{nombre}"


def subir(archivo):
    """Sube el MP4 a Zernio y devuelve un enlace público al vídeo."""
    p = _z("POST", "/media/presign", json={"filename": os.path.basename(archivo), "contentType": "video/mp4"})
    with open(archivo, "rb") as f:
        r = requests.put(p["uploadUrl"], data=f, headers={"Content-Type": "video/mp4"}, timeout=900)
    if r.status_code >= 400:
        raise ErrorPublicar(f"subida a Zernio: HTTP {r.status_code}")
    return p["publicUrl"]


def _buscar_url(obj, dominio):
    """Busca en la respuesta cualquier enlace del post (Zernio no siempre lo pone en el mismo sitio)."""
    if isinstance(obj, str):
        return obj if dominio in obj and any(x in obj for x in ("/video/", "/p/", "/reel")) else None
    if isinstance(obj, dict):
        for k in ("publishedUrl", "platformPostUrl", "postUrl", "url"):
            v = _buscar_url(obj.get(k), dominio) if isinstance(obj.get(k), str) else None
            if v:
                return v
        obj = list(obj.values())
    if isinstance(obj, list):
        for v in obj:
            u = _buscar_url(v, dominio)
            if u:
                return u
    return None


def _fallido(obj):
    """Motivo del fallo si algún destino del post quedó en 'failed'."""
    if isinstance(obj, dict):
        if str(obj.get("status", "")).lower() in ("failed", "error"):
            return str(obj.get("errorMessage") or obj.get("error") or obj.get("reason") or "sin motivo")[:300]
        obj = list(obj.values())
    if isinstance(obj, list):
        for v in obj:
            m = _fallido(v)
            if m:
                return m
    return None


def publicar_tiktok(cuenta, video_url, texto):
    cuerpo = {
        "content": texto[:2200],
        "mediaItems": [{"type": "video", "url": video_url}],
        "platforms": [{"platform": "tiktok", "accountId": cuenta["account_id"]}],
        "publishNow": True,
        "tiktokSettings": {
            "privacy_level": "PUBLIC_TO_EVERYONE", "allow_comment": True, "allow_duet": True, "allow_stitch": True,
            "commercial_content_type": os.environ.get("TIKTOK_CONTENIDO_COMERCIAL", "brand_content"),
            "content_preview_confirmed": True, "express_consent_given": True,
            "media_type": "video", "auto_add_music": False, "video_made_with_ai": False,
        },
    }
    if cuenta.get("profile_id"):
        cuerpo["profileId"] = cuenta["profile_id"]
    clave = _clave(cuenta.get("zernio"))
    r = _z("POST", "/posts", reintentar=False, clave=clave, json=cuerpo)
    post = r.get("post", r) if isinstance(r, dict) else {}
    post_id = post.get("_id") or post.get("id")
    # TikTok tarda en procesar: esperar el enlace ~3 min; si no llega, el job de botones lo sigue buscando
    for _ in range(12):
        url = _buscar_url(r, "tiktok.com")
        if url:
            return url
        time.sleep(15)
        if post_id:
            try:
                r = _z("GET", f"/posts/{post_id}", clave=clave)
            except ErrorPublicar:
                pass
            fallo = _fallido(r)
            if fallo:
                raise ErrorPublicar(f"TikTok rechazó el vídeo: {fallo}")
    return {"pendiente": f"{cuenta.get('zernio') or 0}:{post_id}"}


def enlace_tiktok(ref):
    """Enlace de un post de TikTok que aún no lo tenía (lo usa el job de botones). ref = 'clave:post'."""
    i, _, post_id = str(ref).rpartition(":")
    r = _z("GET", f"/posts/{post_id}", clave=_clave(i or 0))
    fallo = _fallido(r)
    if fallo:
        raise ErrorPublicar(f"TikTok rechazó el vídeo: {fallo}")
    return _buscar_url(r, "tiktok.com")


# ---------------------------------------------------------------- Instagram

def cuentas_instagram():
    try:
        lista = json.loads(os.environ.get("IG_CUENTAS", "[]") or "[]")
    except ValueError:
        raise ErrorPublicar("IG_CUENTAS no es un JSON válido")
    return [{"red": "instagram", "nombre": c.get("nombre") or c["ig_id"], "ig_id": str(c["ig_id"]),
             "token": c["token"]} for c in lista if c.get("ig_id") and c.get("token")]


def _g(metodo, ruta, token, **datos):
    for intento in range(4):
        r = requests.request(metodo, f"{GRAPH}/{ruta}", timeout=120,
                             data={**datos, "access_token": token} if metodo == "POST" else None,
                             params={**datos, "access_token": token} if metodo == "GET" else None)
        if r.status_code in (429, 500, 502, 503, 504) and intento < 3 and not ruta.endswith("media_publish"):
            time.sleep(20 * (intento + 1))      # media_publish no se repite: podría salir dos veces
            continue
        break
    try:
        j = r.json() if r.content else {}
    except ValueError:
        j = {"error": {"message": r.text[:200]}}
    if r.status_code >= 400 or "error" in j:
        e = j.get("error", {})
        cod = f" (código {e.get('code')})" if e.get("code") else ""
        raise ErrorPublicar(f"Instagram {ruta.split('/')[-1]}: {e.get('message', r.text[:200])}{cod}")
    return j


def _subida_directa(tk, ig, video, texto):
    """Subida reanudable de Meta: crea el contenedor y manda el vídeo a rupload.facebook.com
    (desde el archivo del bot o desde un enlace). No hace falta Zernio ni alojar el vídeo."""
    c = _g("POST", f"{ig}/media", tk, media_type="REELS", upload_type="resumable", caption=texto[:2200],
           share_to_feed="true")
    uri = c.get("uri") or f"https://rupload.facebook.com/ig-api-upload/{GRAPH.rsplit('/', 1)[1]}/{c['id']}"
    cab = {"Authorization": f"OAuth {tk}"}
    if os.path.exists(str(video)):
        cab.update({"offset": "0", "file_size": str(os.path.getsize(video))})
        with open(video, "rb") as f:
            r = requests.post(uri, headers=cab, data=f, timeout=900)
    else:
        cab["file_url"] = video
        r = requests.post(uri, headers=cab, timeout=300)
    try:
        j = r.json()
    except ValueError:
        j = {}
    if r.status_code >= 400 or (isinstance(j, dict) and j.get("success") is False) or "error" in (j or {}):
        msg = (j.get("debug_info") or j.get("error") or {}) if isinstance(j, dict) else {}
        raise ErrorPublicar(f"Instagram subida: HTTP {r.status_code} {str(msg)[:200] or r.text[:200]}")
    return c["id"]


def publicar_instagram(cuenta, video, texto):
    """Reel por la Content Publishing API: subida directa -> esperar -> publicar -> enlace.
    'video' puede ser el archivo local del clip o un enlace público."""
    tk, ig = cuenta["token"], cuenta["ig_id"]
    cont = _subida_directa(tk, ig, video, texto)
    for _ in range(30):                       # hasta 10 min de procesado
        time.sleep(20)
        estado = _g("GET", cont, tk, fields="status_code,status").get("status_code")
        if estado == "FINISHED":
            break
        if estado in ("ERROR", "EXPIRED"):
            raise ErrorPublicar(f"Instagram no pudo procesar el vídeo ({estado})")
    else:
        raise ErrorPublicar("Instagram tardó demasiado en procesar el vídeo")
    media = _g("POST", f"{ig}/media_publish", tk, creation_id=cont)["id"]
    return _g("GET", media, tk, fields="permalink").get("permalink")


def comprobar_instagram(cuenta):
    """Para el diagnóstico: el token sirve y cuántas publicaciones por API le quedan hoy."""
    d = _g("GET", cuenta["ig_id"], cuenta["token"], fields="username")
    try:
        uso = _g("GET", f"{cuenta['ig_id']}/content_publishing_limit", cuenta["token"], fields="quota_usage")
        usadas = (uso.get("data") or [{}])[0].get("quota_usage", "?")
    except ErrorPublicar:
        usadas = "?"
    return f"@{d.get('username', '?')} conectado, {usadas} publicaciones por API en las últimas 24 h"


def publicar(cuenta, video, texto):
    """video: archivo local o enlace. Devuelve (enlace o None, id en Zernio si el enlace llegará más tarde)."""
    if cuenta["red"] == "instagram":
        return publicar_instagram(cuenta, video, texto), None
    if os.path.exists(str(video)):
        video = subir(video)                        # TikTok por Zernio necesita un enlace
    r = publicar_tiktok(cuenta, video, texto)
    return (None, r["pendiente"]) if isinstance(r, dict) else (r, None)


# ---------------------------------------------------------------- Telegram

def _teclado(botones=None, callbacks=None):
    filas = [[{"text": t, "url": u}] for t, u in (botones or []) if u]
    if callbacks:
        filas.append([{"text": t, "callback_data": d} for t, d in callbacks])
    return json.dumps({"inline_keyboard": filas}) if filas else None


def _tg(metodo):
    return f"https://api.telegram.org/bot{os.environ.get('TELEGRAM_TOKEN')}/{metodo}"


def telegram(texto, botones=None, callbacks=None):
    tk, chat = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not tk or not chat:
        print("[telegram]", texto)
        return
    datos = {"chat_id": chat, "text": texto[:4000], "disable_web_page_preview": True}
    teclado = _teclado(botones, callbacks)
    if teclado:
        datos["reply_markup"] = teclado
    try:
        requests.post(_tg("sendMessage"), data=datos, timeout=30)
    except requests.RequestException as e:
        print("[telegram] no se pudo enviar:", e)


def telegram_video(archivo, texto, callbacks=None):
    """Manda el clip a Telegram (modo prueba). Telegram acepta vídeos de hasta 50 MB."""
    tk, chat = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not tk or not chat:
        print("[telegram]", texto, archivo)
        return
    try:
        with open(archivo, "rb") as f:
            datos = {"chat_id": chat, "caption": texto[:1000], "supports_streaming": "true"}
            teclado = _teclado(None, callbacks)
            if teclado:
                datos["reply_markup"] = teclado
            r = requests.post(_tg("sendVideo"), timeout=300, data=datos,
                              files={"video": (os.path.basename(archivo), f, "video/mp4")})
        if r.status_code >= 400:
            telegram(texto + f"\n\n(No pude adjuntar el vídeo: {r.text[:150]})", callbacks=callbacks)
    except requests.RequestException as e:
        print("[telegram] no se pudo enviar el vídeo:", e)


def actualizaciones(offset):
    """Botones tocados desde la última vez. Usa un bot de Telegram propio para este proyecto:
    si otro bot tuyo también lee getUpdates con el mismo token, se roban los botones."""
    if not os.environ.get("TELEGRAM_TOKEN"):
        return []
    try:
        r = requests.get(_tg("getUpdates"), timeout=40,
                         params={"offset": offset, "timeout": 0, "allowed_updates": json.dumps(["callback_query", "message"])})
        return r.json().get("result", []) if r.status_code == 200 else []
    except (requests.RequestException, ValueError):
        return []


def responder_boton(id_callback, texto):
    try:
        requests.post(_tg("answerCallbackQuery"), data={"callback_query_id": id_callback, "text": texto}, timeout=30)
    except requests.RequestException:
        pass
