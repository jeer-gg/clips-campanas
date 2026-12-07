"""Campañas de Content Rewards: busca las mejores y lee las reglas de las tuyas.

Usa el actor de Apify "lurkapi/whop-clipping-content-rewards-scraper" (secreto APIFY_TOKEN).
Coste aproximado: 1 búsqueda al día de 100 campañas + detalles de las tuyas ≈ 3-4 USD al mes,
que entran en los 5 USD gratis que Apify da cada mes.
"""
import math
import os
import re

import requests

ACTOR = "lurkapi~whop-clipping-content-rewards-scraper"
CLIPABLE = re.compile(r"stream|twitch|kick|gaming|game|gta|clip|podcast|vod|irl", re.I)
FUENTE = re.compile(r"https?://(?:www\.|m\.)?(?:twitch\.tv|kick\.com|youtube\.com|youtu\.be|drive\.google\.com)/\S+", re.I)


def _apify(entrada, timeout=300):
    token = os.environ.get("APIFY_TOKEN", "").strip()
    if not token:
        raise RuntimeError("Falta APIFY_TOKEN")
    r = requests.post(f"https://api.apify.com/v2/acts/{ACTOR}/run-sync-get-dataset-items",
                      params={"token": token}, json=entrada, timeout=timeout)
    if r.status_code >= 400:
        raise RuntimeError(f"Apify HTTP {r.status_code}: {r.text[:300]}")
    return r.json()


def _num(c, *claves):
    for k in claves:
        v = c.get(k)
        if isinstance(v, (int, float)):
            return float(v)
        try:
            return float(str(v).replace("$", "").replace(",", ""))
        except (TypeError, ValueError):
            continue
    return 0.0


def _nombre(c):
    return c.get("title") or c.get("name") or c.get("campaignName") or c.get("brand") or "Campaña"


def _plataformas(c):
    return {str(p).lower() for p in (c.get("socialPlatforms") or c.get("platforms") or [])}


def puntuar(c, mis_redes=("instagram", "tiktok")):
    """Paga bien, le queda presupuesto, poca competencia, y se puede clipear de un stream."""
    pago = _num(c, "rewardPerThousandUsd")
    queda = _num(c, "budgetLeftUsd")
    gastado = _num(c, "progressPercentage")
    creadores = _num(c, "creatorsCount")
    if pago <= 0 or queda < 300 or gastado >= 85:
        return 0.0
    redes = _plataformas(c) & set(mis_redes)
    if _plataformas(c) and not redes:
        return 0.0
    texto = " ".join(str(c.get(k, "")) for k in ("title", "name", "category", "campaignType", "description"))
    if re.search(r"\bugc\b", texto, re.I) and not CLIPABLE.search(texto):
        return 0.0                                  # pide grabarte tú: el bot no puede
    s = pago * math.log10(queda + 10) * (1 - gastado / 100) / math.sqrt(creadores / 50 + 1)
    s *= 1.5 if CLIPABLE.search(texto) else 0.6
    s *= 1 + 0.25 * (len(redes) - 1) if redes else 1
    return round(s, 2)


def buscar(mias=(), n=5):
    """Las n mejores campañas activas que aún no tienes. Devuelve [(puntos, campaña)]."""
    datos = _apify({"status": "active", "maxItems": int(os.environ.get("APIFY_MAX_CAMPANAS", "100")),
                    "includeDetails": False})
    mias = {m.rstrip("/") for m in mias}
    lista = [(puntuar(c), c) for c in datos if (c.get("campaignUrl") or "").rstrip("/") not in mias]
    return sorted([x for x in lista if x[0] > 0], key=lambda x: -x[0])[:n]


def resumen(c):
    return (f"{_nombre(c)}\n"
            f"  ${_num(c, 'rewardPerThousandUsd'):.2f} por 1.000 vistas | quedan ${_num(c, 'budgetLeftUsd'):,.0f} "
            f"({_num(c, 'progressPercentage'):.0f}% gastado) | {int(_num(c, 'creatorsCount'))} clippers\n"
            f"  Redes: {', '.join(sorted(_plataformas(c))) or '?'}")


def detalles(urls):
    """Reglas y material de tus campañas: {url: {"reglas", "fuentes", "redes", "pago", "activa"}}."""
    if not urls:
        return {}
    datos = _apify({"startUrls": list(urls), "includeDetails": True, "status": "all", "maxItems": len(urls)})
    salida = {}
    for c in datos:
        url = (c.get("campaignUrl") or "").rstrip("/")
        reglas = []
        for r in c.get("requirements") or []:
            t = r.get("text") if isinstance(r, dict) else str(r)
            if t:
                reglas.append(("(obligatorio) " if isinstance(r, dict) and r.get("isMandatory") else "") + t)
        recursos = " ".join(f"{r.get('url', '')} {r.get('description', '')}" for r in c.get("resources") or []
                            if isinstance(r, dict))
        fuentes = sorted({u.rstrip(").,") for u in FUENTE.findall(recursos + " " + str(c.get("description", "")))})
        salida[url] = {
            "nombre": _nombre(c),
            "reglas": "\n".join(reglas) or str(c.get("description", ""))[:2000],
            "fuentes": fuentes,
            "redes": sorted(_plataformas(c)),
            "pago": _num(c, "rewardPerThousandUsd"),
            "activa": str(c.get("sourceStatus") or c.get("status") or "active").lower() not in ("completed", "paused"),
            "gastado": _num(c, "progressPercentage"),
        }
    return salida
