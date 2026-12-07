"""Bot de clips para Content Rewards.

Turno (el workflow lo lanza cada hora y el bot decide si le toca):
  1. Una vez al día manda a Telegram las mejores campañas nuevas.
  2. Refresca las reglas y el material de tus campañas (campanas.yml).
  3. Dentro del horario y pasado el intervalo, hace un clip distinto para cada cuenta libre y:
     - MODO_PUBLICACION=auto  -> lo publica y te manda el enlace para enviarlo a Content Rewards.
     - MODO_PUBLICACION=boton -> te manda el clip con un botón "Publicar": se publica cuando tú
       lo tocas, así siempre estás ahí para enviarlo antes de 30 minutos.
Botones (cada 10 min): atiende "Publicar", "Descartar" y "Ya lo envié", recuerda los envíos
pendientes a los 20 min y manda un resumen al final del día.

Uso:  python bot.py [--forzar | --prueba | --buscar | --botones | --diagnostico | --guardar]
"""
import copy
import json
import os
import random
import shutil
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import yaml

import campanas
import clips
import publicar

AQUI = os.path.dirname(os.path.abspath(__file__))
ESTADO = os.path.join(AQUI, "estado.json")
TZ = ZoneInfo(os.environ.get("ZONA_HORARIA", "America/Santo_Domingo"))


def env_num(nombre, defecto):
    try:
        return float(os.environ.get(nombre) or defecto)
    except ValueError:
        return float(defecto)


def modo():
    return "boton" if os.environ.get("MODO_PUBLICACION", "auto").strip().lower().startswith("bot") else "auto"


def ahora():
    return datetime.now(TZ)


def hoy():
    return ahora().strftime("%Y-%m-%d")


# ---------------------------------------------------------------- estado

def cargar_estado(ruta=ESTADO):
    try:
        with open(ruta, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def guardar_estado(est, ruta=ESTADO):
    est["publicaciones"] = est.get("publicaciones", [])[-400:]
    viejo = time.time() - 30 * 86400                  # grabaciones de hace más de un mes: ya no se usan
    est["vods"] = {k: v for k, v in est.get("vods", {}).items() if v.get("ts", time.time()) > viejo}
    est["cerrados"] = est.get("cerrados", [])[-300:]
    with open(ruta, "w", encoding="utf-8") as f:
        json.dump(est, f, ensure_ascii=False, indent=1)


def fusionar(a, b):
    """Une dos versiones del estado (el turno y los botones guardan a la vez sin pisarse)."""
    r = copy.deepcopy(a)
    for k in ("siguiente_turno", "telegram_offset", "esperando_codigo"):
        r[k] = max(a.get(k, 0), b.get(k, 0))
    for k in ("ultima_busqueda", "resumen_dia"):
        r[k] = max(a.get(k, ""), b.get(k, ""))
    for k in ("avisos", "cuentas_mal"):
        r[k] = {**a.get(k, {}), **{x: max(v, a.get(k, {}).get(x, "")) for x, v in b.get(k, {}).items()}}
    r["uso_campanas"] = {x: max(a.get("uso_campanas", {}).get(x, 0), b.get("uso_campanas", {}).get(x, 0))
                         for x in {**a.get("uso_campanas", {}), **b.get("uso_campanas", {})}}
    det = dict(a.get("detalles", {}))
    for u, d in b.get("detalles", {}).items():
        if d.get("leido", 0) >= det.get(u, {}).get("leido", 0):
            det[u] = d
    r["detalles"] = det
    vods = copy.deepcopy(a.get("vods", {}))
    for v, d in b.get("vods", {}).items():
        x = vods.setdefault(v, {})
        tramos = {tuple(t) for t in x.get("tramos", [])} | {tuple(t) for t in d.get("tramos", [])}
        x["tramos"] = sorted([list(t) for t in tramos])
        x["agotado"] = x.get("agotado") or d.get("agotado", False)
        x["fallos"] = max(x.get("fallos", 0), d.get("fallos", 0))
        x["ts"] = max(x.get("ts", 0), d.get("ts", 0))
    r["vods"] = vods
    pubs = {p.get("id") or f"{p.get('ts')}-{p.get('cuenta')}": dict(p) for p in a.get("publicaciones", [])}
    for p in b.get("publicaciones", []):
        k = p.get("id") or f"{p.get('ts')}-{p.get('cuenta')}"
        if k in pubs:
            for f in ("enviado", "recordado", "url", "sin_enlace"):
                pubs[k][f] = pubs[k].get(f) or p.get(f)
        else:
            pubs[k] = dict(p)
    r["publicaciones"] = sorted(pubs.values(), key=lambda p: p.get("ts", 0))
    cerrados = list(dict.fromkeys(a.get("cerrados", []) + b.get("cerrados", [])))
    r["cerrados"] = cerrados
    pend = {**b.get("pendientes", {}), **a.get("pendientes", {})}
    r["pendientes"] = {k: v for k, v in pend.items() if k not in set(cerrados)}
    return r


def guardar_en_git():
    """Fusiona con lo último del repo y lo sube. Lo usa el workflow al terminar cada tarea."""
    rama = os.environ.get("GITHUB_REF_NAME", "main")
    for intento in range(5):
        subprocess.run(["git", "fetch", "-q", "origin", rama], check=False)
        remoto = subprocess.run(["git", "show", f"origin/{rama}:estado.json"], capture_output=True, text=True)
        local = cargar_estado()
        if remoto.returncode == 0 and remoto.stdout.strip():
            try:
                local = fusionar(local, json.loads(remoto.stdout))
            except ValueError:
                pass
        guardar_estado(local)
        subprocess.run(["git", "reset", "-q", "--mixed", f"origin/{rama}"], check=False)   # solo se sube estado.json
        subprocess.run(["git", "add", "estado.json"], check=True)
        if os.path.exists(os.path.join(AQUI, "sesion.enc")):
            subprocess.run(["git", "add", "sesion.enc"], check=True)     # cifrada con tu CR_LLAVE
        if subprocess.run(["git", "diff", "--cached", "--quiet"]).returncode == 0:
            return
        subprocess.run(["git", "commit", "-q", "-m", "estado [skip ci]"], check=True)
        if subprocess.run(["git", "push", "-q", "origin", f"HEAD:{rama}"]).returncode == 0:
            return
        time.sleep(3 + 4 * intento)
    raise SystemExit("No pude guardar el estado en el repositorio")


def avisar_una_vez(est, clave, texto, botones=None):
    """El mismo aviso como mucho una vez al día."""
    avisos = est.setdefault("avisos", {})
    if avisos.get(clave) != hoy():
        avisos[clave] = hoy()
        publicar.telegram(texto, botones)


# ---------------------------------------------------------------- campañas

def cargar_campanas(est):
    try:
        with open(os.path.join(AQUI, "campanas.yml"), encoding="utf-8") as f:
            datos = yaml.safe_load(f) or {}
    except yaml.YAMLError as e:
        marca = getattr(e, "problem_mark", None)
        linea = f" en la línea {marca.line + 1}" if marca else ""
        avisar_una_vez(est, "yaml_roto", f"campanas.yml tiene un error de escritura{linea}, así que no puedo leer "
                       "tus campañas. Revisa sangrías, dos puntos y comillas (los enlaces van solos en su línea, "
                       f"después de un guion). Detalle: {str(e)[:300]}")
        return []
    except OSError:
        return []
    lista = []
    for c in (datos.get("campanas") or []) if isinstance(datos, dict) else []:
        if not isinstance(c, dict) or not c.get("url") or c.get("activa") is False:
            continue
        c["url"] = str(c["url"]).strip().rstrip("/")
        if "PEGA-AQUI" in c["url"]:
            continue
        c.setdefault("nombre", c["url"].split("/")[-1])
        if isinstance(c.get("fuentes"), str):
            c["fuentes"] = [c["fuentes"]]
        if isinstance(c.get("plataformas"), str):
            c["plataformas"] = [c["plataformas"]]
        lista.append(c)
    return lista


def completar_con_detalles(lista, est):
    """Pega a cada campaña sus reglas, redes y material (Apify, como mucho 1 vez al día por campaña)."""
    det = est.setdefault("detalles", {})
    viejas = [c["url"] for c in lista if time.time() - det.get(c["url"], {}).get("leido", 0) > 86400]
    if viejas and os.environ.get("APIFY_TOKEN"):
        try:
            for url, d in campanas.detalles(viejas).items():
                d["leido"] = time.time()
                det[url] = d
        except Exception as e:
            avisar_una_vez(est, "apify_detalles", f"No pude leer las reglas de tus campañas en Apify: {e}")
        for url in viejas:                       # aunque no vuelva, no repetir hasta mañana
            det.setdefault(url, {})["leido"] = time.time()
    listas = []
    for c in lista:
        d = det.get(c["url"], {})
        if d.get("activa") is False or d.get("gastado", 0) >= 98:
            avisar_una_vez(est, "fin_" + c["url"], f"La campaña {c['nombre']} terminó o se quedó sin presupuesto. "
                           "La salto. Quítala de campanas.yml cuando quieras.", [("Ver campaña", c["url"])])
            continue
        c["reglas"] = "\n".join(x for x in (c.get("reglas"), d.get("reglas")) if x)
        c["fuentes"] = c.get("fuentes") or d.get("fuentes") or []
        c["redes"] = [r.lower() for r in (c.get("plataformas") or d.get("redes") or ["instagram", "tiktok"])]
        c["pago"] = d.get("pago", 0)
        if not c["fuentes"]:
            avisar_una_vez(est, "sinfuente_" + c["url"],
                           f"La campaña {c['nombre']} no tiene de dónde sacar clips. Agrega en campanas.yml, en "
                           "'fuentes', el canal de Twitch, Kick o YouTube (o el vídeo de Drive) que pide la campaña.",
                           [("Ver campaña", c["url"])])
            continue
        listas.append(c)
    return listas


def busqueda_diaria(est, mias, forzar=False):
    if not os.environ.get("APIFY_TOKEN") or (not forzar and (est.get("ultima_busqueda") == hoy()
                                                            or ahora().hour < 9)):
        return
    est["ultima_busqueda"] = hoy()
    try:
        mejores = campanas.buscar(mias, n=int(env_num("CAMPANAS_EN_AVISO", 5)))
    except Exception as e:
        publicar.telegram(f"No pude buscar campañas hoy: {e}")
        return
    if not mejores:
        publicar.telegram("Hoy no encontré campañas nuevas que encajen (stream o gaming, Instagram o TikTok).")
        return
    publicar.telegram("Campañas recomendadas de hoy (de mejor a peor). Si te unes a alguna, pega su enlace en "
                      "campanas.yml:\n\n" + "\n\n".join(f"{i + 1}. {campanas.resumen(c)}"
                                                        for i, (_, c) in enumerate(mejores)),
                      [(f"{i + 1}. Abrir", c.get("campaignUrl")) for i, (_, c) in enumerate(mejores)])


# ---------------------------------------------------------------- cuentas y reparto

def todas_las_cuentas(est):
    cuentas = publicar.cuentas_instagram()
    try:
        cuentas += publicar.cuentas_tiktok()
    except Exception as e:
        avisar_una_vez(est, "zernio_cuentas", f"No pude leer tus cuentas de TikTok en Zernio: {e}")
    for c in cuentas:
        c["clave"] = f"{c['red']}:{c['nombre']}"
    return cuentas


def cuentas_libres(est):
    """Cuentas que aún pueden publicar hoy, que no publicaron hace poco y sin clips esperando botón."""
    max_dia = int(env_num("MAX_DIA_CUENTA", 3))
    separacion = env_num("INTERVALO_HORAS", 3) * 3600 * 0.8
    libres = []
    for c in todas_las_cuentas(est):
        if est.get("cuentas_mal", {}).get(c["clave"]) == hoy():
            continue
        mias = [p for p in est.get("publicaciones", []) if p.get("cuenta") == c["clave"]]
        esperando = sum(1 for p in est.get("pendientes", {}).values() if p.get("cuenta") == c["clave"])
        if esperando or sum(1 for p in mias if p["fecha"].startswith(hoy())) >= max_dia:
            continue
        if mias and time.time() - mias[-1].get("ts", 0) < separacion:
            continue
        libres.append(c)
    random.shuffle(libres)
    return libres


def orden_campanas(lista, est):
    """Primero la que menos se ha usado; a igualdad, la de más prioridad y la que mejor paga."""
    uso = est.get("uso_campanas", {})
    return sorted(lista, key=lambda c: (uso.get(c["url"], 0) - 2 * float(c.get("prioridad", 0)), -c.get("pago", 0)))


def texto_post(camp, clip):
    aviso = camp.get("aviso", "#ad")
    partes = [f"{aviso} {clip['descripcion'] or clip['gancho'].capitalize()}".strip()]
    if camp.get("credito"):
        partes.append(str(camp["credito"]))
    partes.append(camp.get("hashtags", "#gta6 #gaming #clips"))
    return "\n\n".join(partes)


def _error_cuenta(est, cta, e):
    """Token vencido o cuenta bloqueada: se aparta hasta mañana y se avisa una vez."""
    t = str(e).lower()
    if any(x in t for x in ("access token", "session has expired", "(código 190)", "(código 10)", "(código 200)",
                            "permission", "http 401", "http 403", "unauthorized")):
        est.setdefault("cuentas_mal", {})[cta["clave"]] = hoy()
        avisar_una_vez(est, "cuenta_" + cta["clave"], f"La cuenta {cta['clave']} no me deja publicar: {e}\n"
                       "Revisa su token o su conexión. La aparto hasta mañana.")
        return True
    return False


def publicar_y_avisar(est, cta, camp_url, camp_nombre, url_video, texto, gancho, extra=None):
    """Publica, guarda el registro y manda el enlace con la hora límite. Devuelve True si salió."""
    try:
        enlace, ref = publicar.publicar(cta, url_video, texto)
    except Exception as e:
        if not _error_cuenta(est, cta, e):
            publicar.telegram(f"No pude publicar en {cta['clave']} ({camp_nombre}): {e}")
        return False
    pid = uuid.uuid4().hex[:10]
    est.setdefault("publicaciones", []).append({
        "id": pid, "fecha": ahora().strftime("%Y-%m-%d %H:%M"), "ts": time.time(), "cuenta": cta["clave"],
        "campana": camp_url, "url": enlace, "ref": ref, "gancho": gancho, **(extra or {})})
    uso = est.setdefault("uso_campanas", {})
    uso[camp_url] = uso.get(camp_url, 0) + 1
    guardar_estado(est)                  # anotado al momento: aunque algo falle después, no se repite
    limite = ahora() + timedelta(minutes=30)
    publicar.telegram(
        f"Publicado en {cta['red']} @{cta['nombre']}\n{camp_nombre}\n\"{gancho}\"\n\n"
        f"Envíalo a Content Rewards antes de las {limite:%H:%M}:\n"
        f"{enlace or '(TikTok aún lo procesa: te mando el enlace en cuanto lo tenga; si tarda, cópialo de la app)'}",
        [("Abrir post", enlace), ("Enviar en Content Rewards", camp_url)],
        callbacks=[("Ya lo envié", f"env:{pid}")])
    return True


# ---------------------------------------------------------------- turno

def turno(forzar=False, prueba=False):
    est = cargar_estado()
    lista_yml = cargar_campanas(est)
    busqueda_diaria(est, [c["url"] for c in lista_yml])
    publicar_activo = os.environ.get("ACTIVAR_PUBLICACION", "0") == "1" and not prueba
    if not publicar_activo and not prueba:
        print("Publicación apagada (ACTIVAR_PUBLICACION=0). Usa 'prueba' para ver clips sin publicar.")
        return est
    h = ahora().hour + ahora().minute / 60
    if not forzar and not prueba:
        if not env_num("HORA_INICIO", 10) <= h < env_num("HORA_FIN", 22):
            print(f"Fuera de horario ({ahora():%H:%M}).")
            return est
        if time.time() < est.get("siguiente_turno", 0):
            print("Aún no toca: siguiente turno", datetime.fromtimestamp(est["siguiente_turno"], TZ).strftime("%H:%M"))
            return est
    lista = completar_con_detalles(lista_yml, est)
    if not lista:
        print("No hay campañas activas con material en campanas.yml")
        return est
    if prueba:
        cuentas = [{"red": r, "nombre": "prueba", "clave": f"{r}:prueba"} for r in ("instagram", "tiktok")]
    else:
        cuentas = cuentas_libres(est)[: int(env_num("CLIPS_POR_TURNO", 6))]
    if not cuentas:
        print("Todas las cuentas llegaron a su límite de hoy, publicaron hace poco o tienen clips esperando.")
        est["siguiente_turno"] = time.time() + 3600
        return est
    carpeta = os.path.join(AQUI, "trabajo")
    usados = copy.deepcopy(est.get("vods", {})) if prueba else est.setdefault("vods", {})
    pendientes = list(cuentas)
    hechos = 0
    for camp in orden_campanas(lista, est):
        ctas = [c for c in pendientes if c["red"] in camp["redes"]]
        if prueba:
            ctas = ctas[:1]
        if not ctas:
            continue
        try:
            nuevos, vod = clips.producir(camp, len(ctas), carpeta, usados)
        except Exception as e:
            avisar_una_vez(est, "error_" + camp["url"], f"Falló la producción de clips de {camp['nombre']}: {e}")
            continue
        finally:
            if not prueba:
                guardar_estado(est)
        if not nuevos:
            avisar_una_vez(est, "sinclips_" + camp["url"],
                           f"No salieron clips nuevos de {camp['nombre']} (sin grabaciones recientes o ya usé "
                           "sus mejores momentos). Sigo con tus otras campañas.", [("Ver campaña", camp["url"])])
            continue
        for cta, clip in zip(ctas, nuevos):
            pendientes.remove(cta)
            texto = texto_post(camp, clip)
            extra = {"vod": vod["url"], "inicio": clip["inicio"]}
            if prueba:
                publicar.telegram_video(clip["archivo"],
                                        f"PRUEBA (no publicado) - {camp['nombre']}\nFormato: {clip['formato']}\n"
                                        f"Gancho: {clip['gancho']}\nNota IA: {clip['puntuacion']}\n\n{texto}")
                hechos += 1
                continue
            try:
                url_video = publicar.subir(clip["archivo"])
            except Exception as e:
                publicar.telegram(f"No pude subir el clip de {camp['nombre']} a Zernio: {e}")
                continue
            if modo() == "boton":
                pid = uuid.uuid4().hex[:10]
                est.setdefault("pendientes", {})[pid] = {
                    "cuenta": cta["clave"], "campana": camp["url"], "nombre": camp["nombre"], "video": url_video,
                    "texto": texto, "gancho": clip["gancho"], "creado": time.time(), **extra}
                publicar.telegram_video(clip["archivo"],
                                        f"Listo para {cta['red']} @{cta['nombre']} - {camp['nombre']}\n"
                                        f"\"{clip['gancho']}\" (nota IA {clip['puntuacion']})\n\n"
                                        "Tócalo cuando puedas enviarlo a Content Rewards en los 30 min siguientes.",
                                        callbacks=[("Publicar ahora", f"pub:{pid}"), ("Descartar", f"no:{pid}")])
                hechos += 1
            elif publicar_y_avisar(est, cta, camp["url"], camp["nombre"], url_video, texto, clip["gancho"], extra):
                hechos += 1
            guardar_estado(est)
        if not pendientes:
            break
    if not prueba:
        espera = env_num("INTERVALO_HORAS", 3) * 3600 + random.randint(0, 40 * 60) if hechos else 3600
        est["siguiente_turno"] = time.time() + espera
    print(f"Turno terminado: {hechos} clip(s).")
    shutil.rmtree(carpeta, ignore_errors=True)
    return est


# ---------------------------------------------------------------- botones

def botones():
    """Atiende los botones de Telegram, recuerda envíos y manda el resumen del día."""
    est = cargar_estado()
    chat = str(os.environ.get("TELEGRAM_CHAT_ID", ""))
    cuentas = None
    esperando = time.time() - est.get("esperando_codigo", 0) < 15 * 60
    if esperando:
        print("Esperando tu código de Content Rewards: no leo Telegram para no quitárselo.")
    for up in ([] if esperando else publicar.actualizaciones(est.get("telegram_offset", 0))):
        est["telegram_offset"] = up["update_id"] + 1
        cb = up.get("callback_query")
        if not cb:
            continue
        if str(cb.get("from", {}).get("id")) != chat and str((cb.get("message") or {}).get("chat", {}).get("id")) != chat:
            publicar.responder_boton(cb["id"], "No autorizado")
            continue
        accion, _, pid = (cb.get("data") or "").partition(":")
        if accion == "env":
            for p in est.get("publicaciones", []):
                if p.get("id") == pid:
                    p["enviado"] = True
            publicar.responder_boton(cb["id"], "Anotado")
            continue
        pend = est.get("pendientes", {}).get(pid)
        if not pend or pid in est.get("cerrados", []):
            publicar.responder_boton(cb["id"], "Ese clip ya no está pendiente")
            continue
        est.setdefault("cerrados", []).append(pid)
        est["pendientes"].pop(pid, None)
        if accion == "no":
            publicar.responder_boton(cb["id"], "Descartado")
            continue
        publicar.responder_boton(cb["id"], "Publicando...")
        if cuentas is None:
            cuentas = {c["clave"]: c for c in todas_las_cuentas(est)}
        cta = cuentas.get(pend["cuenta"])
        if not cta:
            publicar.telegram(f"La cuenta {pend['cuenta']} ya no está conectada. No publiqué el clip.")
            continue
        publicar_y_avisar(est, cta, pend["campana"], pend["nombre"], pend["video"], pend["texto"], pend["gancho"],
                          {"vod": pend.get("vod"), "inicio": pend.get("inicio")})
        guardar_estado(est)
    # caducar clips que nadie tocó en 24 h
    for pid, p in list(est.get("pendientes", {}).items()):
        if time.time() - p.get("creado", 0) > 86400:
            est["pendientes"].pop(pid)
            est.setdefault("cerrados", []).append(pid)
    # enlaces de TikTok que llegaron tarde
    for p in est.get("publicaciones", []):
        if not p.get("url") and p.get("ref") and time.time() - p.get("ts", 0) < 30 * 60 and not p.get("sin_enlace"):
            try:
                p["url"] = publicar.enlace_tiktok(p["ref"])
            except Exception as e:
                p["sin_enlace"] = True
                publicar.telegram(f"{p['cuenta']}: {e}. Ese clip no salió; no hace falta enviarlo.")
                continue
            if p["url"]:
                publicar.telegram(f"Ya está el enlace de {p['cuenta']}. Envíalo a Content Rewards:\n{p['url']}",
                                  [("Enviar en Content Rewards", p.get("campana"))],
                                  callbacks=[("Ya lo envié", f"env:{p['id']}")])
    # recordatorio a los 18-28 min si no tocaste "Ya lo envié"
    for p in est.get("publicaciones", []):
        edad = time.time() - p.get("ts", 0)
        if (18 * 60 <= edad <= 28 * 60 and not p.get("enviado") and not p.get("recordado") and p.get("id")
                and not p.get("sin_enlace")):
            p["recordado"] = True
            quedan = max(1, int(30 - edad / 60))
            publicar.telegram(f"Recordatorio: te quedan unos {quedan} min para enviar este post a Content Rewards.\n"
                              f"{p.get('url') or ''}", [("Enviar en Content Rewards", p.get("campana"))],
                              callbacks=[("Ya lo envié", f"env:{p['id']}")])
    resumen_del_dia(est)
    return est


def resumen_del_dia(est):
    if ahora().hour < int(env_num("HORA_FIN", 22)) or est.get("resumen_dia") == hoy():
        return
    est["resumen_dia"] = hoy()
    de_hoy = [p for p in est.get("publicaciones", []) if p.get("fecha", "").startswith(hoy())]
    if not de_hoy and not est.get("pendientes"):
        return
    enviados = sum(1 for p in de_hoy if p.get("enviado"))
    por_cuenta = {}
    for p in de_hoy:
        por_cuenta[p["cuenta"]] = por_cuenta.get(p["cuenta"], 0) + 1
    lineas = "\n".join(f"  {c}: {n}" for c, n in sorted(por_cuenta.items()))
    publicar.telegram(f"Resumen de hoy: {len(de_hoy)} clips publicados, {enviados} marcados como enviados a "
                      f"Content Rewards, {len(est.get('pendientes', {}))} esperando botón.\n{lineas}")


# ---------------------------------------------------------------- diagnóstico

def diagnostico():
    """Prueba cada conexión y manda el resultado a Telegram."""
    est = cargar_estado()
    res = []

    def prueba(nombre, fn):
        try:
            res.append(f"OK  {nombre}: {fn()}")
        except Exception as e:
            res.append(f"MAL {nombre}: {str(e)[:200]}")
    lista = cargar_campanas(est)
    prueba("campanas.yml", lambda: f"{len(lista)} campaña(s) activa(s)")
    prueba("Gemini", lambda: "responde" if clips.gemini('Responde ["ok"]', "Responde solo JSON.") is not None else "")
    prueba("Zernio (TikTok)", lambda: ", ".join(c["nombre"] for c in publicar.cuentas_tiktok()) or "sin cuentas de TikTok")
    for c in publicar.cuentas_instagram():
        prueba(f"Instagram {c['nombre']}", lambda c=c: publicar.comprobar_instagram(c))
    if os.environ.get("APIFY_TOKEN"):
        prueba("Apify", lambda: f"{len(campanas.detalles([c['url'] for c in lista][:3]))} campaña(s) leída(s)"
               if lista else "token presente (sin campañas que leer)")
    else:
        res.append("--  Apify: sin APIFY_TOKEN (no busco campañas ni leo reglas)")
    for c in completar_con_detalles(lista, est):
        prueba(f"Material de {c['nombre']}", lambda c=c: clips.probar_fuentes(c["fuentes"]))
    res.append(f"Modo: {modo()} | publicación {'activada' if os.environ.get('ACTIVAR_PUBLICACION') == '1' else 'APAGADA'}"
               f" | horario {env_num('HORA_INICIO', 10):g}-{env_num('HORA_FIN', 22):g} h")
    publicar.telegram("Diagnóstico del bot de clips\n\n" + "\n".join(res))
    print("\n".join(res))
    return est


if __name__ == "__main__":
    if "--guardar" in sys.argv:
        guardar_en_git()
        sys.exit(0)
    est = None
    try:
        if "--buscar" in sys.argv:
            est = cargar_estado()
            busqueda_diaria(est, [c["url"] for c in cargar_campanas(est)], forzar=True)
        elif "--botones" in sys.argv:
            est = botones()
        elif "--diagnostico" in sys.argv:
            est = diagnostico()
        else:
            est = turno(forzar="--forzar" in sys.argv, prueba="--prueba" in sys.argv)
    finally:
        if est is not None:
            guardar_estado(est)
