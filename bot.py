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
import hashlib
import json
import os
import random
import re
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


def automatico():
    """AUTOMATICO=1: elige y se une a campañas, publica y envía los links a Content Rewards solo."""
    return os.environ.get("AUTOMATICO", "1") == "1" and bool(os.environ.get("CR_CORREO"))


_CR = {"cuenta": None, "fallo": None}


def cuenta_cr(est):
    """Navegador con tu sesión de Content Rewards, abierto una vez por turno (o None si no se puede)."""
    if _CR["cuenta"] or _CR["fallo"]:
        return _CR["cuenta"]
    try:
        import cr
        _CR["cuenta"] = cr.Cuenta().__enter__()
    except Exception as e:
        _CR["fallo"] = str(e)
        avisar_una_vez(est, "cr_auto", f"No puedo actuar solo en Content Rewards: {e}. Mientras tanto te mando "
                       "los links para que los envíes tú.")
    return _CR["cuenta"]


def cerrar_cuenta_cr():
    if _CR["cuenta"]:
        _CR["cuenta"].__exit__(None, None, None)
    _CR.update(cuenta=None, fallo=None)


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
    def _uno(x, y):
        if x is None:
            return y
        if y is None:
            return x
        if isinstance(x, dict) or isinstance(y, dict):
            return x if isinstance(x, dict) else y          # registros: gana la versión de este proceso
        try:
            return max(x, y)                                # fechas y números: el más nuevo
        except TypeError:
            return x
    for k in ("avisos", "cuentas_mal", "reglas_ok", "reglas_pend", "primer_post", "cache_campanas", "auto_campanas"):
        da, db = a.get(k) or {}, b.get(k) or {}
        r[k] = {x: _uno(da.get(x), db.get(x)) for x in {**db, **da}}
    r["primer_post"] = {x: min(v for v in (a.get("primer_post", {}).get(x), b.get("primer_post", {}).get(x)) if v)
                        for x in r["primer_post"]}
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


def avisar_una_vez(est, clave, texto, botones=None, callbacks=None, nunca_repetir=False):
    """El mismo aviso como mucho una vez al día (o una sola vez si nunca_repetir)."""
    avisos = est.setdefault("avisos", {})
    if avisos.get(clave) != hoy() and not (nunca_repetir and clave in avisos):
        avisos[clave] = hoy()
        publicar.telegram(texto, botones, callbacks=callbacks)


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
    vistas = {c["url"] for c in lista}
    for url, a in (est.get("auto_campanas") or {}).items():         # campañas a las que el bot se unió solo
        if url not in vistas:
            lista.append({"url": url, "nombre": a.get("nombre") or url.split("/")[-1], "auto": True})
    return lista


def _firma_reglas(c):
    return hashlib.sha1(json.dumps([c.get("regla"), sorted(c["redes"]), c.get("aviso")], sort_keys=True,
                                   ensure_ascii=False).encode()).hexdigest()[:10]


def _resumen_reglas(c, d):
    r = c.get("regla") or {}
    lineas = [f"Campaña: {c['nombre']}",
              f"Redes donde publico: {', '.join(c['redes'])}",
              f"Duración de los clips: {c['duracion']:.0f} s"
              + (f" (la campaña pide {r.get('duracion_min_s') or '?'}-{r.get('duracion_max_s') or '?'} s)"
                 if r.get("duracion_min_s") or r.get("duracion_max_s") else ""),
              f"Idioma del gancho y el texto: {c.get('idioma', 'en')}",
              f"Aviso al inicio del vídeo y del texto: {c.get('aviso')}",
              f"Hashtags y menciones que pongo siempre: {' '.join(c.get('obligatorios') or []) or 'ninguno'}"]
    if c.get("texto_pantalla"):
        lineas.append(f"Texto fijo en pantalla: {c['texto_pantalla']}")
    if c.get("tarjeta_final"):
        lineas.append(f"Tarjeta final: {c['tarjeta_final']}")
    if r.get("solo_contenido_de"):
        lineas.append(f"Solo contenido de: {r['solo_contenido_de']}")
    for x in (r.get("prohibido") or [])[:8]:
        lineas.append(f"Prohibido: {x}")
    for x in (r.get("otras") or [])[:8]:
        lineas.append(f"Otra regla: {x}")
    lineas.append("Material: " + (", ".join(c["fuentes"][:4]) or "ninguno"))
    if d and not d.get("reglas_visibles", True):
        lineas.append("OJO: no pude ver los requisitos (están bloqueados sin sesión). Revisa la campaña antes de aprobar.")
    return "\n".join(lineas)


def completar_con_detalles(lista, est, prueba=False):
    """Lee cada campaña (con tu sesión si hay) y convierte sus reglas en ajustes que el bot cumple.
    Una campaña nueva o con reglas cambiadas no se usa hasta que apruebas el resumen en Telegram."""
    det = est.setdefault("detalles", {})
    viejas = [c["url"] for c in lista if time.time() - det.get(c["url"], {}).get("leido", 0) > 86400]
    if viejas and os.environ.get("GEMINI_API_KEY"):
        try:
            for url, d in campanas.detalles(viejas, previos=det).items():
                d["leido"] = time.time()
                det[url] = d
        except Exception as e:
            avisar_una_vez(est, "leer_campanas", f"No pude leer tus campañas en Content Rewards: {e}")
        for url in viejas:                       # aunque falle, no repetir hasta mañana
            det.setdefault(url, {})["leido"] = time.time()
    listas = []
    for c in lista:
        d = det.get(c["url"], {})
        r = d.get("reglas") or {}
        if d.get("aceptando") is False:
            (est.get("auto_campanas") or {}).pop(c["url"], None)
            avisar_una_vez(est, "fin_" + c["url"], f"La campaña {c['nombre']} no está aceptando clips (terminó, "
                           "pausada o sin presupuesto). La salto.", [("Ver campaña", c["url"])], nunca_repetir=True)
            continue
        if d.get("tipo") and (d.get("tipo") != "clipping" or d.get("encaja_con_bot") is False) and not c.get("forzar"):
            (est.get("auto_campanas") or {}).pop(c["url"], None)
            avisar_una_vez(est, "noencaja_" + c["url"], f"La campaña {c['nombre']} no encaja con el bot: "
                           f"{d.get('motivo') or d.get('tipo')}. No hago clips para ella (pon forzar: true en "
                           "campanas.yml si quieres intentarlo igual).", [("Ver campaña", c["url"])], nunca_repetir=True)
            continue
        if r.get("pruebas_manuales") and not c.get("permitir_pruebas"):
            (est.get("auto_campanas") or {}).pop(c["url"], None)
            avisar_una_vez(est, "pruebas_" + c["url"], f"La campaña {c['nombre']} pide pruebas manuales (capturas "
                           "de estadísticas o demografía) que el bot no puede mandar. La salto; pon permitir_pruebas: "
                           "true en campanas.yml si tú las vas a enviar.", [("Ver campaña", c["url"])], nunca_repetir=True)
            continue
        c["regla"] = r
        reglas_txt = [c.get("reglas") or ""]
        if r.get("solo_contenido_de"):
            reglas_txt.append(f"Solo contenido de: {r['solo_contenido_de']}")
        reglas_txt += [f"Prohibido: {x}" for x in r.get("prohibido") or []]
        reglas_txt += list(r.get("otras") or [])
        c["reglas"] = "\n".join(x for x in reglas_txt if x)
        c["fuentes"] = c.get("fuentes") or d.get("fuentes") or []
        activas = publicar.redes_activas()
        c["redes"] = [x.lower() for x in (c.get("plataformas") or campanas.redes_que_pagan(d, activas)
                                         or (activas if not d.get("tarifas") else [])) if x.lower() in activas]
        if not c["redes"]:
            (est.get("auto_campanas") or {}).pop(c["url"], None)
            avisar_una_vez(est, "redes_" + c["url"], f"La campaña {c['nombre']} no paga en "
                           f"{' ni '.join(activas)}, que es donde publica el bot. La salto.",
                           [("Ver campaña", c["url"])], nunca_repetir=True)
            continue
        c["pago"] = campanas.tarifa_para(d, c["redes"]) if d else 0
        # duración: la tuya si la pusiste; si no, 30 s dentro de lo que pida la campaña
        dmin, dmax = campanas._num(r.get("duracion_min_s")), campanas._num(r.get("duracion_max_s"))
        dur = float(c.get("duracion") or 30)
        dur = max(dur, dmin + 2) if dmin else dur
        dur = min(dur, dmax - 2) if dmax else dur
        c["duracion"], c["duracion_min"], c["duracion_max"] = dur, dmin or 0, dmax or 0
        if r.get("idioma") in ("en", "es") and not c.get("idioma"):
            c["idioma"] = r["idioma"]
        c["aviso"] = c.get("aviso") or r.get("aviso") or "#ad"
        obligatorios = [x if x.startswith(("#", "@")) else "#" + x for x in
                        (r.get("hashtags_obligatorios") or []) + (r.get("menciones_obligatorias") or []) if x]
        c["obligatorios"] = list(dict.fromkeys(obligatorios))
        c["texto_pantalla"] = c.get("texto_pantalla") or r.get("texto_en_pantalla")
        c["tarjeta_final"] = c.get("tarjeta_final") or r.get("tarjeta_final_url")
        if not c["fuentes"]:
            avisar_una_vez(est, "sinfuente_" + c["url"],
                           f"La campaña {c['nombre']} no tiene de dónde sacar clips. Agrega en campanas.yml, en "
                           "'fuentes', el canal de Twitch, Kick o YouTube (o el vídeo de Drive) que pide la campaña.",
                           [("Ver campaña", c["url"])])
            continue
        # solo se puede cortar lo que la campaña nombra: avisar si tus fuentes no coinciden con las suyas
        suyas = {re.sub(r"https?://(www\.)?", "", u).split("?")[0].rstrip("/").lower() for u in d.get("fuentes") or []}
        mias = {re.sub(r"https?://(www\.)?", "", u).split("?")[0].rstrip("/").lower() for u in c.get("fuentes") or []}
        if suyas and mias and not any(m.startswith(x) or x.startswith(m) for m in mias for x in suyas):
            avisar_una_vez(est, "fuentes_" + c["url"], f"Ojo: en campanas.yml pusiste para {c['nombre']} fuentes que no "
                           "coinciden con el material que nombra la campaña. Los clips de streams que la campaña no "
                           "nombra no se pagan. Revisa 'fuentes'.", [("Ver campaña", c["url"])], nunca_repetir=True)
        if d and d.get("reglas_visibles") is False and os.environ.get("CR_CORREO"):
            avisar_una_vez(est, "sesion_cr", "No pude ver los requisitos de tus campañas: tu sesión de Content Rewards "
                           "venció o no existe. Corre el workflow con 'explorar' para iniciarla de nuevo (te pido el "
                           "código por aquí).")
        firma = _firma_reglas(c)
        if (not prueba and not automatico() and os.environ.get("APROBAR_REGLAS", "1") == "1"
                and est.get("reglas_ok", {}).get(c["url"]) != firma):
            rid = hashlib.sha1(c["url"].encode()).hexdigest()[:8]
            est.setdefault("reglas_pend", {})[rid] = {"url": c["url"], "firma": firma}
            avisar_una_vez(est, f"reglas_{c['url']}_{firma}",
                           "Antes de publicar, confirma que entendí bien las reglas:\n\n" + _resumen_reglas(c, d),
                           [("Ver campaña", c["url"])], callbacks=[("Aprobar reglas", f"reg:{rid}:{firma}")])
            continue
        listas.append(c)
    return listas


def busqueda_diaria(est, mias, forzar=False):
    if not os.environ.get("GEMINI_API_KEY") or (not forzar and (est.get("ultima_busqueda") == hoy()
                                                               or ahora().hour < 9)):
        return
    est["ultima_busqueda"] = hoy()
    cache = est.setdefault("cache_campanas", {})
    try:
        mejores = campanas.buscar(mias, n=int(env_num("CAMPANAS_EN_AVISO", 5)), previos=cache,
                                  mis_redes=tuple(publicar.redes_activas()))
    except Exception as e:
        publicar.telegram(f"No pude buscar campañas hoy: {e}")
        return
    finally:
        viejo = time.time() - 7 * 86400
        est["cache_campanas"] = dict(list({k: v for k, v in cache.items() if v.get("leido", time.time()) > viejo}
                                          .items())[-60:])
        for v in est["cache_campanas"].values():
            v.setdefault("leido", time.time())
    if not mejores:
        publicar.telegram("Hoy no encontré campañas nuevas que encajen con el bot (clips de streams que paguen en "
                          f"{' o '.join(publicar.redes_activas())}, con presupuesto y un mínimo de vistas alcanzable).")
        return
    if automatico():
        unirse_a_mejores(est, mejores, mias)
        return
    publicar.telegram("Campañas recomendadas de hoy (de mejor a peor). Si te unes a alguna, pega su enlace en "
                      "campanas.yml:\n\n" + "\n\n".join(f"{i + 1}. {campanas.resumen(c, tuple(publicar.redes_activas()))}"
                                                        for i, (_, c) in enumerate(mejores)),
                      [(f"{i + 1}. Abrir", c.get("url")) for i, (_, c) in enumerate(mejores)])


def unirse_a_mejores(est, mejores, mias):
    """Se une a las mejores campañas abiertas hasta tener CAMPANAS_MAX activas."""
    autos = est.setdefault("auto_campanas", {})
    activas = len(set(mias) | set(autos))
    # como mucho 2 campañas nuevas al día: unirse a muchas de golpe no lo hace una persona
    hueco = min(int(env_num("CAMPANAS_MAX", 4)) - activas, int(env_num("UNIRSE_MAX_DIA", 2)))
    hechas = []
    for puntos, info in mejores:
        if hueco <= 0:
            break
        if info.get("requiere_solicitud") or info["url"] in autos:
            continue
        cu = cuenta_cr(est)
        if not cu:
            break
        try:
            r = cu.unirse(info["url"])
        except Exception as e:
            print(f"[unirse] {info['url']}: {e}")
            continue
        autos[info["url"]] = {"nombre": info.get("nombre"), "unido": time.time(), "puntos": puntos}
        est.setdefault("detalles", {})[info["url"]] = dict(info, leido=time.time())
        hechas.append(f"{campanas.resumen(info, tuple(publicar.redes_activas()))}" + (" (ya estabas dentro)" if r == "ya" else ""))
        hueco -= 1
    if hechas:
        publicar.telegram("Me uní a estas campañas y empiezo a hacer clips para ellas:\n\n" + "\n\n".join(hechas))
    elif _CR["fallo"] and mejores:          # sin sesión: al menos te las recomiendo para que te unas tú
        publicar.telegram("No pude unirme solo (sesión de Content Rewards). Estas son las mejores de hoy; si te "
                          "unes, pega su enlace en campanas.yml:\n\n" + "\n\n".join(
                              f"{i + 1}. {campanas.resumen(c, tuple(publicar.redes_activas()))}"
                              for i, (_, c) in enumerate(mejores)),
                          [(f"{i + 1}. Abrir", c.get("url")) for i, (_, c) in enumerate(mejores)])
    elif hueco > 0 and not mejores:
        publicar.telegram("Hoy no encontré campañas nuevas que encajen para unirme.")


# ---------------------------------------------------------------- cuentas y reparto

def todas_las_cuentas(est):
    redes = publicar.redes_activas()
    cuentas = publicar.cuentas_instagram() if "instagram" in redes else []
    if "tiktok" in redes:
        try:
            cuentas += publicar.cuentas_tiktok()
        except Exception as e:
            avisar_una_vez(est, "zernio_cuentas", f"No pude leer tus cuentas de TikTok en Zernio: {e}")
    for c in cuentas:
        c["clave"] = f"{c['red']}:{c['nombre']}"
    return cuentas


def cuentas_libres(est):
    """Cuentas que aún pueden publicar hoy, que no publicaron hace poco y sin clips esperando botón."""
    # separación mínima entre posts de una misma cuenta: el horario repartido entre los clips del día
    horas = max(1.0, env_num("HORA_FIN", 22) - env_num("HORA_INICIO", 10))
    separacion = min(env_num("INTERVALO_HORAS", 2), horas / max(1, int(env_num("MAX_DIA_CUENTA", 5)))) * 3600 * 0.8
    libres = []
    for c in todas_las_cuentas(est):
        if est.get("cuentas_mal", {}).get(c["clave"]) == hoy():
            continue
        mias = [p for p in est.get("publicaciones", []) if p.get("cuenta") == c["clave"]]
        max_dia = limite_diario(est, c["clave"])
        esperando = sum(1 for p in est.get("pendientes", {}).values() if p.get("cuenta") == c["clave"])
        if esperando or sum(1 for p in mias if p["fecha"].startswith(hoy())) >= max_dia:
            continue
        if mias and time.time() - mias[-1].get("ts", 0) < separacion:
            continue
        libres.append(c)
    random.shuffle(libres)
    return libres


def limite_diario(est, clave):
    """Cuentas nuevas empiezan suave: 2 clips al día la primera semana, 3 la segunda, luego MAX_DIA_CUENTA.
    Publicar mucho desde el primer día en una cuenta recién creada es lo que más la expone a bloqueos."""
    tope = int(env_num("MAX_DIA_CUENTA", 5))
    if os.environ.get("RAMPA_CUENTAS_NUEVAS", "0") != "1":
        return tope
    primera = est.setdefault("primer_post", {}).get(clave)
    if not primera:
        return min(2, tope)
    dias = (time.time() - primera) / 86400
    return min(tope, 2 if dias < 7 else 3 if dias < 14 else tope)


def orden_campanas(lista, est):
    """Primero la que menos se ha usado; a igualdad, la de más prioridad y la que mejor paga."""
    uso = est.get("uso_campanas", {})
    return sorted(lista, key=lambda c: (uso.get(c["url"], 0) - 2 * float(c.get("prioridad", 0)), -c.get("pago", 0)))


def texto_post(camp, clip):
    """Aviso primero, luego la descripción, el crédito y los hashtags/menciones obligatorios."""
    aviso = camp.get("aviso") or "#ad"
    partes = [f"{aviso} {clip['descripcion'] or clip['gancho'].capitalize()}".strip()]
    if camp.get("credito"):
        partes.append(str(camp["credito"]))
    etiquetas = str(camp.get("hashtags", "#gta6 #gaming #clips")).split()
    etiquetas = list(dict.fromkeys(list(camp.get("obligatorios") or []) + etiquetas))
    partes.append(" ".join(etiquetas))
    return "\n\n".join(partes)


def revisar_clip(camp, clip, texto, red):
    """Última comprobación contra las reglas antes de publicar. Devuelve la lista de problemas."""
    problemas = []
    dur = clip["fin"] - clip["inicio"] + clip.get("extra_s", 0)
    if camp.get("duracion_min") and dur < camp["duracion_min"]:
        problemas.append(f"dura {dur:.0f} s y la campaña pide al menos {camp['duracion_min']:.0f} s")
    if camp.get("duracion_max") and dur > camp["duracion_max"]:
        problemas.append(f"dura {dur:.0f} s y la campaña permite hasta {camp['duracion_max']:.0f} s")
    bajo = texto.lower()
    for x in camp.get("obligatorios") or []:
        if x.lower() not in bajo:
            problemas.append(f"falta {x} en el texto")
    if not texto.strip().lower().startswith((camp.get("aviso") or "#ad").lower()):
        problemas.append("el aviso no va al principio del texto")
    if not clip.get("aviso_en_video"):
        problemas.append("el vídeo no lleva el aviso al inicio")
    if red not in camp.get("redes", []):
        problemas.append(f"la campaña no paga en {red}")
    if camp.get("tarjeta_final") and not clip.get("con_tarjeta"):
        problemas.append("falta la tarjeta final que pide la campaña")
    return problemas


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
    est.setdefault("primer_post", {}).setdefault(cta["clave"], time.time())
    guardar_estado(est)                  # anotado al momento: aunque algo falle después, no se repite
    if automatico() and enlace:
        cu = cuenta_cr(est)
        if cu:
            try:
                confirmacion = cu.enviar(camp_url, enlace)
                for p in est["publicaciones"]:
                    if p["id"] == pid:
                        p["enviado"] = True
                        p["enviado_auto"] = True
                guardar_estado(est)
                publicar.telegram(f"Publicado y enviado a Content Rewards: {cta['red']} @{cta['nombre']}\n"
                                  f"{camp_nombre}\n\"{gancho}\"\n{enlace}\n({confirmacion})",
                                  [("Abrir post", enlace)])
                return True
            except Exception as e:
                try:
                    cu.captura(f"No pude enviar este clip solo: {e}")
                except Exception:
                    pass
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
    lista = completar_con_detalles(lista_yml, est, prueba=prueba)
    if not lista:
        print("No hay campañas listas (sin material, sin aprobar reglas o que no encajan).")
        return est
    if prueba:
        cuentas = [{"red": r, "nombre": "prueba", "clave": f"{r}:prueba"} for r in publicar.redes_activas()]
    else:
        cuentas = cuentas_libres(est)[: int(env_num("CLIPS_POR_TURNO", 10))]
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
            problemas = revisar_clip(camp, clip, texto, cta["red"])
            if problemas:
                publicar.telegram(f"No publico un clip de {camp['nombre']} porque no cumple las reglas: "
                                  + "; ".join(problemas))
                continue
            if prueba:
                publicar.telegram_video(clip["archivo"],
                                        f"PRUEBA (no publicado) - {camp['nombre']}\nFormato: {clip['formato']}\n"
                                        f"Gancho: {clip['gancho']}\nNota IA: {clip['puntuacion']}\n\n{texto}")
                hechos += 1
                continue
            try:
                # Instagram sube el archivo directo a Meta; el modo botón y TikTok necesitan un enlace
                url_video = publicar.alojar(clip["archivo"]) if (modo() == "boton" or cta["red"] != "instagram") \
                    else clip["archivo"]
            except Exception as e:
                publicar.telegram(f"No pude preparar el clip de {camp['nombre']} para publicarlo: {e}")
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
        intervalo = env_num("INTERVALO_HORAS", 2)
        # el workflow corre cada hora: un poco menos del intervalo para no saltarse una hora entera
        espera = max(3000, intervalo * 3600 - 900) + random.randint(0, 300) if hechos else 3000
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
        if accion == "reg":
            rid, _, firma = pid.partition(":")
            pend = est.get("reglas_pend", {}).get(rid)
            if pend and pend.get("firma") == firma:
                est.setdefault("reglas_ok", {})[pend["url"]] = firma
                est["reglas_pend"].pop(rid, None)
                publicar.responder_boton(cb["id"], "Reglas aprobadas: empiezo con esta campaña")
            else:
                publicar.responder_boton(cb["id"], "Esas reglas cambiaron; espera el resumen nuevo")
            continue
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
    if "tiktok" in publicar.redes_activas():
        prueba("Zernio (TikTok)", lambda: ", ".join(c["nombre"] for c in publicar.cuentas_tiktok()) or "sin cuentas de TikTok")
    else:
        res.append("--  TikTok apagado (REDES=" + ",".join(publicar.redes_activas()) + ")")
    for c in publicar.cuentas_instagram():
        prueba(f"Instagram {c['nombre']}", lambda c=c: publicar.comprobar_instagram(c))
    if os.environ.get("CR_CORREO"):
        import cr
        prueba("Sesión de Content Rewards", lambda: "guardada" if cr.cargar_sesion() else
               "aún no (corre 'explorar' para iniciarla con el código)")
    else:
        res.append("--  Content Rewards: sin CR_CORREO (leo solo lo público; las reglas bloqueadas no las veo)")
    if lista:
        prueba("Lectura de campañas", lambda: "; ".join(f"{d.get('nombre', u)}: {d.get('motivo', '')}"[:120]
                                                        for u, d in campanas.detalles([c['url'] for c in lista][:2]).items()))
    for c in completar_con_detalles(lista, est, prueba=True):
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
        cerrar_cuenta_cr()
        if est is not None:
            guardar_estado(est)
