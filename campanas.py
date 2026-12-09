"""Campañas de Content Rewards, leídas directo de su web (sin Apify).

- La lista pública (/c/discover/clipping) se lee con un navegador; no hace falta sesión.
- Cada campaña se abre y Gemini convierte su página en datos: pagos por red, pago mínimo y máximo
  por clip, presupuesto, material y TODAS las reglas como una lista que el bot puede comprobar.
- Con tu sesión (cr.py) se ven también los requisitos que Content Rewards solo enseña a quien se unió.

Puntuación de una campaña (lo que de verdad paga a una cuenta que empieza):
  tarifa x probabilidad de llegar al mínimo de vistas x presupuesto que queda / competencia
"""
import contextlib
import hashlib
import math
import os
import re

import clips

BASE = "https://contentrewards.com"
LISTA = f"{BASE}/c/discover/clipping"
FUENTE = re.compile(r"https?://(?:www\.|m\.)?(?:twitch\.tv|kick\.com|youtube\.com|youtu\.be|drive\.google\.com)/[^\s\"'<>)]+", re.I)
CAMPANA = re.compile(r"/c/campaigns/[0-9a-f-]{36}")


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def _dinero(t):
    """'$12.6K' -> 12600."""
    m = re.match(r"\$?\s*([\d.,]+)\s*([KkMm]?)", t or "")
    if not m:
        return 0.0
    v = float(m.group(1).replace(",", ""))
    return v * {"k": 1e3, "m": 1e6}.get(m.group(2).lower(), 1)


# ---------------------------------------------------------------- navegador

@contextlib.contextmanager
def navegador(con_sesion=True):
    """Página de Playwright; con tu sesión de Content Rewards si está guardada."""
    from playwright.sync_api import sync_playwright
    import cr
    with sync_playwright() as p:
        if con_sesion and os.environ.get("CR_LLAVE"):
            nav, ctx = cr.abrir(p)
        else:
            nav = p.chromium.launch(args=["--disable-blink-features=AutomationControlled"])
            ctx = nav.new_context(locale="en-US", viewport={"width": 1280, "height": 900})
        try:
            yield ctx.new_page()
            if con_sesion and os.environ.get("CR_LLAVE") and cr.cargar_sesion() is not None:
                cr.guardar_sesion(ctx.storage_state())          # la sesión se renueva al usarla
        finally:
            nav.close()


def _texto_y_enlaces(page, url, esperar=6000):
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(esperar)
    for _ in range(3):
        page.mouse.wheel(0, 3000)
        page.wait_for_timeout(800)
    texto = page.inner_text("body")
    enlaces = page.eval_on_selector_all("a[href]", "els => els.map(e => [e.innerText.trim().slice(0,80), e.href])")
    return texto, enlaces


# ---------------------------------------------------------------- lista pública

def leer_lista(page, maximo=80):
    """Tarjetas de la lista de campañas de clipping: url + datos rápidos de la tarjeta."""
    page.goto(LISTA, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(7000)
    for _ in range(8):                                      # la lista carga más al bajar
        page.mouse.wheel(0, 4000)
        page.wait_for_timeout(1200)
    # la tarjeta es el contenedor más grande que solo tiene el enlace de ESA campaña
    tarjetas = page.eval_on_selector_all("a[href*='/c/campaigns/']", """els => els.map(a => {
        const id = (a.getAttribute('href').match(/campaigns\\/([0-9a-f-]{36})/) || [])[1];
        let c = a;
        for (let i = 0; i < 8 && c.parentElement; i++) {
            const otros = [...c.parentElement.querySelectorAll("a[href*='/c/campaigns/']")]
                .filter(x => !x.getAttribute('href').includes(id));
            if (otros.length) break;
            c = c.parentElement;
        }
        return [a.href, (c.innerText || a.innerText || '').slice(0, 600)];
    })""")
    vistas, salida = set(), []
    for href, txt in tarjetas:
        m = CAMPANA.search(href or "")
        if not m or m.group(0) in vistas:
            continue
        vistas.add(m.group(0))
        tarifas = [float(x) for x in re.findall(r"\$([\d.]+)\s*(?:[–-]\s*\$[\d.]+\s*)?/\s*1K", txt, re.I)]
        tope = re.findall(r"\$[\d.,]+[KkMm]?\s*/\s*\$[\d.,]+[KkMm]?", txt)
        gastado, total = (map(_dinero, tope[0].split("/")) if tope else (0.0, 0.0))
        gente = re.findall(r"(?<![\d$.])(\d{1,5})(?![\d.KkMm%/])", txt)
        salida.append({"url": BASE + m.group(0), "texto": txt, "tarifa": max(tarifas) if tarifas else 0.0,
                       "gastado": gastado, "total": total, "creadores": int(gente[-1]) if gente else 0})
        if len(salida) >= maximo:
            break
    return salida


def prepuntuar(t):
    """Orden rápido con lo que dice la tarjeta (para no abrir todas las campañas)."""
    queda = max(0.0, t["total"] - t["gastado"]) if t["total"] else 1000.0
    if t["tarifa"] <= 0 or (t["total"] and queda < 200):
        return 0.0
    return t["tarifa"] * math.log10(queda + 10) / math.sqrt(t["creadores"] / 50 + 1)


# ---------------------------------------------------------------- análisis de una campaña

ESQUEMA = """{
 "nombre": str,
 "tipo": "clipping" | "ugc" | "logo" | "musica" | "pool" | "otro",
 "aceptando": bool,                      # acepta clips ahora (no pausada, no terminada)
 "requiere_solicitud": bool,             # hay que pedir entrar / aprobación previa
 "tarifas": {"instagram": num|null, "tiktok": num|null, "youtube": num|null, "x": num|null, "facebook": num|null},
 "pago_minimo_usd": num|null,            # lo mínimo que paga un clip (define el mínimo de vistas)
 "minimo_vistas": num|null,              # si lo dice directamente
 "pago_maximo_usd": num|null,            # tope por clip
 "presupuesto_total_usd": num|null, "presupuesto_gastado_usd": num|null,
 "creadores": num|null,
 "streamer_o_marca": str,
 "fuentes": [url],                       # dónde está el material para cortar (Twitch, Kick, YouTube, Drive)
 "reglas_visibles": bool,                # false si los requisitos están bloqueados hasta unirse
 "reglas": {
   "duracion_min_s": num|null, "duracion_max_s": num|null,
   "idioma": "en" | "es" | "cualquiera",
   "hashtags_obligatorios": [str],       # con #
   "menciones_obligatorias": [str],      # con @
   "aviso": str|null,                    # texto exacto de aviso de publicidad si lo piden
   "texto_en_pantalla": str|null,        # texto que debe verse en el vídeo
   "tarjeta_final_url": str|null,        # vídeo/imagen que hay que poner al final
   "solo_contenido_de": str|null,        # p. ej. "solo streams de xQc"
   "prohibido": [str],                   # lo que no se puede mostrar o decir
   "pruebas_manuales": bool,             # pide capturas de estadísticas, demografía, etc.
   "otras": [str]                        # cualquier otra regla, literal y breve
 },
 "encaja_con_bot": bool,                 # ¿se cumple cortando momentos de streams/vídeos de la campaña?
 "motivo": str                           # una frase en español: por qué encaja o no
}"""

SISTEMA_CAMPANA = ("Extraes datos de páginas de campañas de Content Rewards (marketplace de clipping que paga por "
                   "vistas). Copias las reglas tal cual, sin inventar nada: si un dato no aparece, null o lista vacía. "
                   "Un bot que solo corta momentos de streams o vídeos largos, les pone gancho y subtítulos y los "
                   "publica NO encaja con campañas que piden grabarse a uno mismo (UGC), crear personajes, usar "
                   "plantillas de la marca como base, hacer voz en off o editar material que no sea un stream/vídeo. "
                   "Responde solo JSON.")


def analizar(url, texto, enlaces):
    """Página -> datos y reglas (Gemini). Las fuentes se completan también con los enlaces reales."""
    lista_enlaces = "\n".join(f"{t} -> {h}" for t, h in enlaces[:120] if h and not h.startswith("javascript"))
    datos = clips.gemini(f"URL: {url}\n\nTEXTO DE LA PÁGINA:\n{texto[:14000]}\n\nENLACES:\n{lista_enlaces[:5000]}\n\n"
                         f"Devuelve este JSON:\n{ESQUEMA}", SISTEMA_CAMPANA)
    if not isinstance(datos, dict):
        raise RuntimeError("Gemini no devolvió los datos de la campaña")
    reales = {u.rstrip(").,") for _, u in enlaces if u and FUENTE.match(u)} | set(FUENTE.findall(texto))
    datos["fuentes"] = sorted({*(f for f in datos.get("fuentes") or [] if FUENTE.match(str(f))), *reales})
    datos["url"] = url
    datos["huella"] = hashlib.sha1(texto.encode()).hexdigest()[:12]
    return datos


def leer_campana(page, url, previo=None):
    """Abre la campaña y la analiza; si la página no cambió, reutiliza el análisis anterior."""
    texto, enlaces = _texto_y_enlaces(page, url)
    huella = hashlib.sha1(texto.encode()).hexdigest()[:12]
    if previo and previo.get("huella") == huella and previo.get("tipo"):
        return dict(previo)
    return analizar(url, texto, enlaces)


# ---------------------------------------------------------------- puntuación

def tarifa_para(info, redes):
    t = info.get("tarifas") or {}
    return max([_num(t.get(r)) for r in redes] or [0.0])


def redes_que_pagan(info, mis_redes=("instagram", "tiktok")):
    t = info.get("tarifas") or {}
    return [r for r in mis_redes if _num(t.get(r)) > 0]


def minimo_vistas(info, redes=("instagram", "tiktok")):
    if _num(info.get("minimo_vistas")):
        return _num(info["minimo_vistas"])
    tarifa = tarifa_para(info, redes)
    return _num(info.get("pago_minimo_usd")) / tarifa * 1000 if tarifa else 0.0


def puntuar(info, mis_redes=("instagram", "tiktok")):
    """Dólares esperados por clip (aprox.) ajustados por presupuesto y competencia. 0 = no conviene."""
    redes = redes_que_pagan(info, mis_redes)
    if not redes or info.get("tipo") != "clipping" or not info.get("encaja_con_bot") or info.get("aceptando") is False:
        return 0.0
    tarifa = tarifa_para(info, redes)
    total, gastado = _num(info.get("presupuesto_total_usd")), _num(info.get("presupuesto_gastado_usd"))
    queda = total - gastado if total else 1000.0
    if queda < 200 or (total and gastado / total >= 0.9):
        return 0.0
    esperadas = float(os.environ.get("VISTAS_ESPERADAS", "1500"))
    barra = minimo_vistas(info, redes)
    prob = 1.0 if barra <= esperadas else max(0.05, (esperadas / barra) ** 1.5)
    tope = _num(info.get("pago_maximo_usd")) or 200
    por_clip = min(tope, esperadas / 1000 * tarifa) * prob
    s = por_clip * math.log10(queda + 10) / math.sqrt(_num(info.get("creadores")) / 50 + 1)
    s *= 0.85 if info.get("requiere_solicitud") else 1
    s *= 0.6 if (info.get("reglas") or {}).get("pruebas_manuales") else 1
    s *= 1 + 0.25 * (len(redes) - 1)
    return round(s, 3)


def resumen(info, mis_redes=("instagram", "tiktok")):
    redes = redes_que_pagan(info, mis_redes)
    queda = _num(info.get("presupuesto_total_usd")) - _num(info.get("presupuesto_gastado_usd"))
    barra = minimo_vistas(info, redes or mis_redes)
    return (f"{info.get('nombre', 'Campaña')}\n"
            f"  ${tarifa_para(info, redes):.2f} por 1.000 vistas en {', '.join(redes) or '?'}"
            f" | mínimo {int(barra):,} vistas | tope ${_num(info.get('pago_maximo_usd')) or 0:.0f} por clip\n"
            f"  Quedan ${queda:,.0f} | {int(_num(info.get('creadores')))} clippers"
            f"{' | pide solicitud' if info.get('requiere_solicitud') else ''}\n"
            f"  {info.get('motivo', '')}")


# ---------------------------------------------------------------- lo que usa el bot

def buscar(mias=(), n=5, previos=None, analizar_max=12, mis_redes=("instagram", "tiktok")):
    """Las n mejores campañas que aún no tienes: [(puntos, info)]."""
    mias = {m.rstrip("/") for m in mias}
    previos = previos or {}
    with navegador(con_sesion=False) as page:
        lista = [t for t in leer_lista(page) if t["url"] not in mias]
        lista.sort(key=prepuntuar, reverse=True)
        resultados = []
        for t in [x for x in lista if prepuntuar(x) > 0][:analizar_max]:
            try:
                info = leer_campana(page, t["url"], previos.get(t["url"]))
            except Exception as e:
                print(f"[campañas] {t['url']}: {e}")
                continue
            previos[t["url"]] = info
            resultados.append((puntuar(info, mis_redes), info))
    return sorted([r for r in resultados if r[0] > 0], key=lambda r: -r[0])[:n]


def detalles(urls, previos=None):
    """Datos y reglas de tus campañas, con tu sesión si existe: {url: info}."""
    previos = previos or {}
    salida = {}
    with navegador(con_sesion=True) as page:
        for url in urls:
            try:
                salida[url] = leer_campana(page, url, previos.get(url))
            except Exception as e:
                print(f"[campañas] {url}: {e}")
    return salida
