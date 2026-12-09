"""Content Rewards con tu sesión: inicio con código por Telegram y modo explorar.

Content Rewards no usa contraseña: pide tu correo y te manda un código de 6 dígitos.
El bot pone tu correo (secreto CR_CORREO), toca "Send code", te pide el código por Telegram
y lo escribe. La sesión se guarda cifrada con tu frase secreta (CR_LLAVE) en sesion.enc,
así no te vuelve a pedir código hasta que venza.

Uso:  python cr.py --explorar    inicia sesión si hace falta y te manda capturas de las páginas
"""
import base64
import hashlib
import io
import json
import os
import re
import sys
import time
import zipfile

import requests

BASE = "https://contentrewards.com"
LOGIN = f"{BASE}/login?role=creator&next=%2Fc%2Fdiscover"
AQUI = os.path.dirname(os.path.abspath(__file__))
SESION = os.path.join(AQUI, "sesion.enc")
ESPERA_CODIGO = 10 * 60


class ErrorCR(Exception):
    pass


# ---------------------------------------------------------------- sesión cifrada

def _fernet():
    from cryptography.fernet import Fernet
    llave = os.environ.get("CR_LLAVE", "")
    if len(llave) < 12:
        raise ErrorCR("Falta el secreto CR_LLAVE (una frase de al menos 12 caracteres)")
    return Fernet(base64.urlsafe_b64encode(hashlib.pbkdf2_hmac("sha256", llave.encode(), b"clips-campanas", 300000)))


def cargar_sesion():
    try:
        with open(SESION, "rb") as f:
            return json.loads(_fernet().decrypt(f.read()))
    except Exception:
        return None                     # sin archivo, llave cambiada o sesión dañada: se inicia de nuevo


def guardar_sesion(estado_navegador):
    with open(SESION, "wb") as f:
        f.write(_fernet().encrypt(json.dumps(estado_navegador).encode()))


# ---------------------------------------------------------------- Telegram

def _tg(metodo):
    return f"https://api.telegram.org/bot{os.environ.get('TELEGRAM_TOKEN')}/{metodo}"


def avisar(texto):
    try:
        requests.post(_tg("sendMessage"), timeout=30,
                      data={"chat_id": os.environ.get("TELEGRAM_CHAT_ID"), "text": texto[:4000]})
    except requests.RequestException:
        pass


def mandar_archivo(nombre, datos, texto=""):
    try:
        requests.post(_tg("sendDocument"), timeout=120,
                      data={"chat_id": os.environ.get("TELEGRAM_CHAT_ID"), "caption": texto[:1000]},
                      files={"document": (nombre, datos)})
    except requests.RequestException:
        pass


def mandar_foto(png, texto=""):
    try:
        requests.post(_tg("sendPhoto"), timeout=120,
                      data={"chat_id": os.environ.get("TELEGRAM_CHAT_ID"), "caption": texto[:1000]},
                      files={"photo": ("captura.png", png)})
    except requests.RequestException:
        pass


def esperar_codigo(desde, offset):
    """Lee tus mensajes sin marcarlos como leídos (así el job de botones no pierde nada)
    y devuelve el primer número de 6 dígitos que mandes después de 'desde'."""
    chat = str(os.environ.get("TELEGRAM_CHAT_ID", ""))
    limite = time.time() + ESPERA_CODIGO
    while time.time() < limite:
        try:
            r = requests.get(_tg("getUpdates"), timeout=40, params={
                "offset": offset, "timeout": 25, "allowed_updates": json.dumps(["message", "callback_query"])})
            for up in r.json().get("result", []):
                m = up.get("message") or {}
                if str((m.get("chat") or {}).get("id")) != chat or m.get("date", 0) < desde - 5:
                    continue
                cod = re.search(r"\b(\d{6})\b", (m.get("text") or "").replace(" ", ""))
                if cod:
                    return cod.group(1)
        except (requests.RequestException, ValueError):
            pass
        time.sleep(3)
    raise ErrorCR("No recibí el código a tiempo (10 min)")


# ---------------------------------------------------------------- navegador

def abrir(p):
    """(navegador, contexto) con tu sesión guardada si existe."""
    nav = p.chromium.launch(args=["--disable-blink-features=AutomationControlled"])
    previa = cargar_sesion()
    ctx = nav.new_context(storage_state=previa, locale="en-US", viewport={"width": 1280, "height": 900},
                          user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                                     "Chrome/131.0 Safari/537.36")
    return nav, ctx


def dentro(page):
    """¿La sesión sigue abierta? Si al pedir el login nos manda a otra página, sí."""
    page.goto(LOGIN, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(4000)
    return "/login" not in page.url


def _captura(page, texto):
    try:
        mandar_foto(page.screenshot(full_page=False), texto)
    except Exception:
        avisar(texto)


def iniciar_sesion(page, ctx, al_pedir_codigo=None):
    """Correo -> Send code -> código por Telegram -> dentro. Guarda la sesión cifrada."""
    correo = os.environ.get("CR_CORREO", "").strip()
    if not correo:
        raise ErrorCR("Falta el secreto CR_CORREO")
    if dentro(page):
        return True
    try:
        campo = page.locator("input[type=email], input[name*=mail i], input[placeholder*=mail i], "
                             "input[autocomplete=email]").first
        campo.wait_for(timeout=20000)
        campo.fill(correo)
        offset = _offset_actual()
        desde = int(time.time())
        page.get_by_role("button", name=re.compile("send code|continue|send", re.I)).first.click()
        page.wait_for_timeout(3000)
        if al_pedir_codigo:
            al_pedir_codigo()
        avisar("Content Rewards me mandó un código a tu correo. Respóndeme aquí solo con los 6 dígitos "
               "(tienes 10 minutos).")
        codigo = esperar_codigo(desde, offset)
        casillas = page.locator("input[maxlength='1']")
        if casillas.count() >= 6:
            casillas.first.click()
            page.keyboard.type(codigo, delay=80)
        else:
            caja = page.locator("input[autocomplete=one-time-code], input[inputmode=numeric], input[name*=code i], "
                                "input[placeholder*=code i], input[type=text], input[type=tel]").first
            caja.fill(codigo)
        page.wait_for_timeout(1500)
        boton = page.get_by_role("button", name=re.compile("verify|continue|sign in|log in|submit", re.I))
        if boton.count():
            try:
                boton.first.click(timeout=5000)
            except Exception:
                pass
        page.wait_for_url(lambda u: "/login" not in u, timeout=60000)
    except Exception as e:
        _captura(page, f"No pude iniciar sesión en Content Rewards: {str(e)[:300]}")
        raise ErrorCR(f"inicio de sesión: {e}")
    guardar_sesion(ctx.storage_state())
    avisar("Listo: sesión de Content Rewards iniciada y guardada.")
    return True


def _offset_actual():
    """Último update ya confirmado por el job de botones (para no leer mensajes viejos)."""
    try:
        with open(os.path.join(AQUI, "estado.json"), encoding="utf-8") as f:
            return json.load(f).get("telegram_offset", 0)
    except (OSError, ValueError):
        return 0


# ---------------------------------------------------------------- acciones automáticas

class SinSesion(ErrorCR):
    pass


class Cuenta:
    """Navegador con tu sesión abierta durante un turno (unirse a campañas y enviar clips).
    No pide código: si la sesión venció, lanza SinSesion y el bot te avisa para correr 'explorar'."""

    def __enter__(self):
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        self.nav, self.ctx = abrir(self._pw)
        self.page = self.ctx.new_page()
        try:
            valida = cargar_sesion() is not None and dentro(self.page)
        except Exception as e:
            self.__exit__(None, None, None)
            raise ErrorCR(f"no pude abrir Content Rewards: {str(e)[:200]}")
        if not valida:
            self.__exit__(None, None, None)
            raise SinSesion("tu sesión de Content Rewards venció o no existe: corre 'explorar' para iniciarla")
        return self

    def __exit__(self, *a):
        try:
            if cargar_sesion() is not None:
                guardar_sesion(self.ctx.storage_state())
        except Exception:
            pass
        try:
            self.nav.close()
            self._pw.stop()
        except Exception:
            pass

    def _pausa(self, a=1.2, b=3.5):
        """Pausas de persona entre pasos (nada de clics instantáneos en ráfaga)."""
        import random
        self.page.wait_for_timeout(int(random.uniform(a, b) * 1000))

    def _ir(self, url):
        self.page.goto(url, wait_until="domcontentloaded", timeout=60000)
        self.page.wait_for_timeout(5000)
        self._pausa(1, 3)
        try:
            self.page.mouse.wheel(0, 600)            # baja un poco, como quien lee la campaña
            self._pausa(0.8, 2)
        except Exception:
            pass

    @staticmethod
    def ensayo():
        """CR_ENSAYO=1: hace todo menos el último clic y te manda la captura para comprobar que acierta."""
        return os.environ.get("CR_ENSAYO", "1") == "1"

    def _boton(self, patron, dentro_de=None):
        zona = dentro_de or self.page
        b = zona.get_by_role("button", name=re.compile(patron, re.I))
        if not b.count():
            b = zona.locator("a, [role=button]").filter(has_text=re.compile(patron, re.I))
        return b.first if b.count() else None

    def _marcar_casillas(self, zona):
        for sel in ("input[type=checkbox]:not(:checked)", "[role=checkbox][aria-checked=false]"):
            casillas = zona.locator(sel)
            for i in range(min(casillas.count(), 6)):
                try:
                    casillas.nth(i).click(timeout=3000)
                except Exception:
                    pass

    def _dialogo(self):
        d = self.page.locator("[role=dialog], [aria-modal=true]")
        return d.last if d.count() else self.page

    def unirse(self, url):
        """Únete a una campaña abierta. Devuelve 'ya' si ya estabas dentro o 'unido'."""
        self._ir(url)
        if self._boton(r"submit (a )?(video|clip|post)"):
            return "ya"
        b = self._boton(r"^\s*(join|join campaign|join now)\b")
        if not b:
            if self._boton(r"apply|request"):
                raise ErrorCR("esta campaña pide solicitud: no me uno solo")
            raise ErrorCR("no encontré el botón para unirme")
        if self.ensayo():
            b.scroll_into_view_if_needed()
            self.captura(f"ENSAYO: aquí me uniría a la campaña ({url}). ¿Es el botón correcto? "
                         "Si todo se ve bien, pon la variable CR_ENSAYO en 0.")
            raise ErrorCR("modo ensayo: no me uní")
        self._pausa()
        b.click()
        self.page.wait_for_timeout(3000)
        d = self._dialogo()
        self._marcar_casillas(d)
        self._pausa()
        ok = self._boton(r"^\s*(join|confirm|continue|accept|agree|i agree)\b", d)
        if ok and d is not self.page:
            ok.click()
            self.page.wait_for_timeout(4000)
        self._ir(url)
        if not self._boton(r"submit (a )?(video|clip|post)"):
            raise ErrorCR("pulsé unirme pero no aparece el botón de enviar clips")
        return "unido"

    def enviar(self, url_campana, url_post):
        """Envía el link de un post a la campaña. Devuelve el texto de confirmación que muestra la web."""
        self._ir(url_campana)
        b = self._boton(r"submit (a )?(video|clip|post)")
        if not b:
            raise ErrorCR("no encontré el botón 'Submit' en la campaña (¿no estás unido?)")
        b.click()
        self.page.wait_for_timeout(3000)
        d = self._dialogo()
        campo = d.locator("input[type=url], input[placeholder*=link i], input[placeholder*=url i], "
                          "input[name*=url i], input[name*=link i], textarea, input[type=text]").first
        campo.wait_for(timeout=15000)
        self._pausa(0.8, 2)
        campo.click()
        campo.type(url_post, delay=35)
        self._pausa(1, 2.5)
        # a veces hay que elegir la cuenta o la red en un desplegable: el post ya dice cuál es
        self._marcar_casillas(d)
        ok = self._boton(r"^\s*(submit|confirm|send|continue)\b", d)
        if not ok:
            raise ErrorCR("no encontré el botón para confirmar el envío")
        if self.ensayo():
            self.captura(f"ENSAYO: así quedaría el envío de {url_post}. Si el enlace y las casillas están bien, "
                         "pon la variable CR_ENSAYO en 0. Este lo envías tú.")
            raise ErrorCR("modo ensayo: no lo envié")
        self._pausa()
        ok.click()
        self.page.wait_for_timeout(6000)
        texto = self.page.inner_text("body")[:20000]
        mal = re.search(r"(already been submitted|not (linked|connected|verified)|older than|too old|"
                        r"invalid (link|url)|error|failed|couldn.t|could not)[^\n]{0,120}", texto, re.I)
        bien = re.search(r"(submitted|success|under review|pending review|received)[^\n]{0,80}", texto, re.I)
        if mal:                                   # "already been submitted" también contiene "submitted"
            raise ErrorCR("Content Rewards rechazó el envío: " + mal.group(0)[:200])
        if not bien:
            raise ErrorCR("no vi la confirmación del envío")
        return bien.group(0)[:120]

    def captura(self, texto):
        _captura(self.page, texto)


# ---------------------------------------------------------------- explorar

def _enlaces(page):
    return page.eval_on_selector_all(
        "a[href]", "els => els.map(e => [e.innerText.trim().slice(0,80), e.getAttribute('href')])")


def explorar(campanas_mias=()):
    """Recorre las páginas clave y te manda un ZIP (HTML + capturas + enlaces) para que me lo reenvíes."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        nav, ctx = abrir(p)
        page = ctx.new_page()
        iniciar_sesion(page, ctx, al_pedir_codigo=_marcar_espera)
        paginas = [("discover", f"{BASE}/c/discover")]
        paginas += [(f"mi_campana_{i + 1}", u) for i, u in enumerate(list(campanas_mias)[:2])]
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            vistos = set()
            for nombre, url in paginas:
                _visitar(page, z, nombre, url, vistos)
            # menú de la cuenta: tus campañas, envíos, ganancias...
            for texto, href in _enlaces(page):
                if href and href.startswith("/c/") and href not in vistos and len(vistos) < 12 and \
                        re.search(r"campaign|submission|earning|payout|dashboard|account|clips|stats", href + texto, re.I):
                    _visitar(page, z, re.sub(r"\W+", "_", href.strip("/"))[:40], BASE + href, vistos)
            # una campaña cualquiera de discover (si no diste ninguna)
            if not campanas_mias:
                page.goto(f"{BASE}/c/discover", wait_until="domcontentloaded")
                page.wait_for_timeout(5000)
                ej = next((h for _, h in _enlaces(page) if h and "/c/campaigns/" in h), None)
                if ej:
                    _visitar(page, z, "campana_ejemplo", ej if ej.startswith("http") else BASE + ej, vistos)
        guardar_sesion(ctx.storage_state())
        nav.close()
    mandar_archivo("exploracion_contentrewards.zip", buf.getvalue(),
                   "Exploración lista. Reenvíale este archivo a Claude para que escriba los lectores.")


def _visitar(page, z, nombre, url, vistos):
    vistos.add(url.replace(BASE, ""))
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(6000)
        page.mouse.wheel(0, 4000)
        page.wait_for_timeout(2000)
        z.writestr(f"{nombre}.html", page.content())
        z.writestr(f"{nombre}.png", page.screenshot(full_page=True))
        z.writestr(f"{nombre}_enlaces.txt", "\n".join(f"{t} -> {h}" for t, h in _enlaces(page)))
        z.writestr(f"{nombre}_url.txt", page.url)
    except Exception as e:
        z.writestr(f"{nombre}_error.txt", f"{url}\n{e}")


def _marcar_espera():
    """Avisa al job de botones (por el repo) de que no lea Telegram mientras espero tu código."""
    try:
        import bot
        est = bot.cargar_estado()
        est["esperando_codigo"] = time.time()
        bot.guardar_estado(est)
        if os.environ.get("GITHUB_ACTIONS"):
            bot.guardar_en_git()
    except Exception as e:
        print("[cr] no pude marcar la espera:", e)


if __name__ == "__main__":
    if "--explorar" in sys.argv:
        try:
            import bot
            mias = [c["url"] for c in bot.cargar_campanas({})]
        except Exception:
            mias = []
        try:
            explorar(mias)
        except ErrorCR as e:
            avisar(f"Exploración de Content Rewards: {e}")
            sys.exit(1)
