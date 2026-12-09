"""Fábrica de clips: busca material, elige los mejores momentos y monta el vertical 9:16.

Flujo por campaña:
  1. elegir_vod()       -> grabación reciente de las fuentes de la campaña
  2. bajar_audio()      -> solo el audio (rápido y ligero)
  3. candidatos()       -> picos de volumen comparados con el nivel normal de la zona
  4. transcribir()      -> Whisper solo en los candidatos (no en las horas de stream)
  5. elegir_momentos()  -> Gemini elige los que se entienden sin contexto y escribe el gancho
  6. bajar_tramo() + montar() -> solo los segundos elegidos, en 9:16 con gancho y subtítulos
"""
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time

import numpy as np
import requests

ANCHO, ALTO = 1080, 1920
CAM_ALTO = 704                     # franja de la cámara en el formato dividido
JUEGO_ALTO = ALTO - CAM_ALTO
AQUI = os.path.dirname(os.path.abspath(__file__))
FUENTES_DIR = os.path.join(AQUI, "recursos")   # Anton y el modelo de caras (los baja el workflow)
COOKIES = None


# ---------------------------------------------------------------- utilidades

def run(cmd, timeout=1800, check=True):
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, timeout=timeout)
    if check and r.returncode != 0:
        raise RuntimeError(f"{os.path.basename(str(cmd[0]))} falló: {(r.stderr or r.stdout)[-600:]}")
    return r.stdout


def _cookies():
    """YT_COOKIES (texto de cookies.txt) solo se usa con YouTube."""
    global COOKIES
    if COOKIES is None:
        txt = os.environ.get("YT_COOKIES", "").strip()
        COOKIES = ""
        if txt:
            COOKIES = os.path.join(tempfile.gettempdir(), "yt_cookies.txt")
            with open(COOKIES, "w") as f:
                f.write(txt.replace("\\n", "\n") + "\n")
    return COOKIES


def ytdlp(url, *args, timeout=900):
    cmd = ["yt-dlp", "--no-warnings", "--socket-timeout", "30", "--retries", "3"]
    if "youtu" in url:
        cmd += ["--js-runtimes", "deno"]
        if _cookies():
            cmd += ["--cookies", _cookies()]
    return run(cmd + list(args) + [url], timeout=timeout)


def duracion(path):
    out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path], 60)
    return float(out.strip() or 0)


# ---------------------------------------------------------------- 1. material

_DRIVE = re.compile(r"drive\.google\.com")


_KICK_CANAL = re.compile(r"(?i)^https?://(?:www\.)?kick\.com/([\w-]+)/?(?:videos/?)?(?:[?#].*)?$")
_KICK_VIDEO = re.compile(r"(?i)^https?://(?:www\.)?kick\.com/video/([0-9a-f-]{36})")
_NAVEGADOR = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                            "Chrome/131.0 Safari/537.36", "Accept": "application/json"}


def _fecha_iso(t):
    from datetime import datetime, timezone
    try:
        return datetime.strptime(str(t)[:19].replace("T", " "), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return 0


def _kick_canal(slug, n):
    """Grabaciones de un canal de Kick por su API web (yt-dlp no lista canales de Kick).
    Kick solo abre las grabaciones con su identificador nuevo, que es el que da esta API."""
    canal = requests.get(f"https://kick.com/api/v2/channels/{slug}", headers=_NAVEGADOR, timeout=20).json()
    datos = requests.get(f"https://web.kick.com/api/v1/channels/{canal['id']}/videos", headers=_NAVEGADOR,
                         timeout=20).json()
    videos = []
    for x in (datos.get("data") or [])[:n]:
        d = float(x.get("duration") or 0)
        videos.append({"url": f"https://kick.com/{slug}/videos/{x['id']}", "id": f"Kick:{x['id']}",
                       "titulo": x.get("title") or x.get("session_title") or "", "canal": slug,
                       "fecha": _fecha_iso(x.get("start_time") or x.get("created_at")),
                       "duracion": d / 1000 if d > 200000 else d})
    return videos


def listar_videos(fuente, n=6):
    """Últimas grabaciones de un canal (Twitch, Kick, YouTube) o un vídeo suelto."""
    m = _KICK_VIDEO.match(fuente)
    if m:                                           # yt-dlp solo entiende kick.com/<canal>/videos/<id>
        fuente = f"https://kick.com/kick/videos/{m.group(1)}"
    m = _KICK_CANAL.match(fuente)
    if m and m.group(1).lower() not in ("video", "kick", "categories", "browse"):
        try:
            return _kick_canal(m.group(1), n)
        except Exception as e:
            print(f"[fuente] Kick no me dejó listar {m.group(1)} ({e}); pruebo con yt-dlp")
    try:
        datos = json.loads(ytdlp(fuente, "--flat-playlist", "-J", "--playlist-end", str(n), timeout=300))
    except Exception as e:
        print(f"[fuente] no pude leer {fuente}: {e}")
        return []
    entradas = datos.get("entries")
    if entradas is None:
        entradas = [datos]
    videos = []
    for e in entradas:
        if not e:
            continue
        url = e.get("webpage_url") or e.get("url") or ""
        if url and not url.startswith("http"):
            url = e.get("original_url") or fuente
        if e.get("live_status") in ("is_live", "is_upcoming"):
            continue           # un directo en curso no se puede cortar todavía
        videos.append({
            "url": url,
            "id": f"{e.get('extractor_key') or e.get('ie_key') or 'v'}:{e.get('id')}",
            "titulo": e.get("title") or "",
            "canal": e.get("channel") or e.get("uploader") or datos.get("uploader") or "",
            "fecha": e.get("timestamp") or e.get("release_timestamp") or 0,
            "duracion": e.get("duration") or 0,
        })
    return videos


def info_video(url):
    d = json.loads(ytdlp(url, "-J", "--no-playlist", timeout=300))
    return {
        "url": d.get("webpage_url") or url,
        "id": f"{d.get('extractor_key', 'v')}:{d.get('id')}",
        "titulo": d.get("title") or "",
        "canal": d.get("channel") or d.get("uploader") or "",
        "fecha": d.get("timestamp") or d.get("release_timestamp") or 0,
        "duracion": d.get("duration") or 0,
    }


def elegir_vods(fuentes, usados, max_edad_dias=14, min_min=10, n=3):
    """Hasta n grabaciones, de la más nueva a la más vieja, que aún tengan momentos sin usar."""
    salida = []
    vistos = set()
    while len(salida) < n:
        v = elegir_vod(fuentes, {**usados, **{x: {"agotado": True} for x in vistos}}, max_edad_dias, min_min)
        if not v:
            break
        vistos.add(v["id"])
        salida.append(v)
    return salida


def probar_fuentes(fuentes):
    """Para el diagnóstico: ¿se pueden listar y bajar las grabaciones desde aquí?"""
    v = elegir_vod(fuentes, {}, max_edad_dias=3650, min_min=0)
    if not v:
        raise RuntimeError("no encontré grabaciones en " + ", ".join(fuentes))
    if v["id"].startswith("drive:"):
        return "vídeo de Drive (se baja al usarlo)"
    ytdlp(v["url"], "-g", "-f", "bestaudio/audio_only/Audio_Only/worst", "--no-playlist")
    return f"OK, última: {v['titulo'][:60]}"


def elegir_vod(fuentes, usados, max_edad_dias=14, min_min=10):
    """La grabación más nueva que aún tenga momentos sin usar."""
    ahora = time.time()
    lista = []
    for f in fuentes:
        if _DRIVE.search(f):
            lista.append({"url": f, "id": "drive:" + f, "titulo": "", "canal": "", "fecha": ahora, "duracion": 0})
            continue
        lista += listar_videos(f)
    lista.sort(key=lambda v: v.get("fecha") or 0, reverse=True)
    for v in lista:
        if usados.get(v["id"], {}).get("agotado") or usados.get(v["id"], {}).get("fallos", 0) >= 3:
            continue
        if v.get("fecha") and ahora - v["fecha"] > max_edad_dias * 86400:
            continue
        if v.get("duracion") and v["duracion"] < min_min * 60:
            continue
        if not v.get("duracion") and not v["id"].startswith("drive:"):
            try:
                v.update({k: x for k, x in info_video(v["url"]).items() if x})
            except Exception as e:
                print(f"[fuente] {v['url']}: {e}")
                continue
        return v
    return None


def _drive_local(url, carpeta):
    import gdown
    destino = os.path.join(carpeta, "drive_fuente.mp4")
    if not os.path.exists(destino):
        if "/folders/" in url:
            raise RuntimeError("Pon en la campaña el enlace de un vídeo de Drive, no de la carpeta")
        gdown.download(url=url, output=destino, quiet=True, fuzzy=True)
    return destino


def bajar_audio(vod, carpeta, max_horas=6):
    """Solo el audio, mono y comprimido. Un stream de 6 h ocupa unos 40 MB."""
    salida = os.path.join(carpeta, "audio.ogg")
    limite = ["-t", str(int(max_horas * 3600))]
    if vod["id"].startswith("drive:"):
        origen = _drive_local(vod["url"], carpeta)
        run(["ffmpeg", "-y", "-v", "error", "-i", origen, *limite, "-vn", "-ac", "1", "-ar", "16000",
             "-c:a", "libopus", "-b:a", "24k", salida], timeout=3600)
        return salida
    url_audio = ytdlp(vod["url"], "-g", "-f", "bestaudio/audio_only/Audio_Only/worst", "--no-playlist").split()[0]
    run(["ffmpeg", "-y", "-v", "error", "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "10",
         "-i", url_audio, *limite, "-vn", "-ac", "1", "-ar", "16000", "-c:a", "libopus", "-b:a", "24k", salida],
        timeout=5400)
    return salida


def bajar_tramo(vod, inicio, fin, carpeta, nombre):
    """Solo los segundos del clip (con 3 s de margen a cada lado) a 1080p como máximo.
    --force-keyframes-at-cuts corta en el segundo exacto: así los subtítulos no se desfasan."""
    salida = os.path.join(carpeta, nombre + ".mp4")
    ini, fin = max(0.0, inicio - 3), fin + 3
    if vod["id"].startswith("drive:"):
        origen = _drive_local(vod["url"], carpeta)
        run(["ffmpeg", "-y", "-v", "error", "-ss", f"{ini:.2f}", "-i", origen, "-t", f"{fin - ini:.2f}",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-c:a", "aac", salida], timeout=1800)
        return salida, inicio - ini
    ytdlp(vod["url"], "--no-playlist", "-f", "bv*[height<=1080]+ba/b[height<=1080]/b",
          "--download-sections", f"*{ini:.1f}-{fin:.1f}", "--force-keyframes-at-cuts", "--merge-output-format", "mp4",
          "-o", salida, "--force-overwrites", timeout=1800)
    if not os.path.exists(salida):
        raise RuntimeError("yt-dlp no dejó el tramo descargado")
    return salida, inicio - ini


# ---------------------------------------------------------------- 2. momentos

def niveles_audio(audio, bloque=0.5):
    """Volumen en dB cada medio segundo."""
    sr = 8000
    n = int(sr * bloque)
    p = subprocess.Popen(["ffmpeg", "-v", "error", "-i", audio, "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    niveles, resto = [], b""
    while True:
        trozo = p.stdout.read(n * 2 * 600)
        if not trozo:
            break
        trozo = resto + trozo
        util = len(trozo) // (n * 2) * (n * 2)
        resto = trozo[util:]
        x = np.frombuffer(trozo[:util], dtype=np.int16).astype(np.float32).reshape(-1, n) / 32768.0
        niveles.extend((20 * np.log10(np.sqrt((x * x).mean(axis=1)) + 1e-5)).tolist())
    p.wait()
    return np.array(niveles, dtype=np.float32)


def _robusto(x):
    med = np.median(x)
    mad = np.median(np.abs(x - med)) * 1.4826 + 1e-6
    return (x - med) / mad


def candidatos(audio, dur_clip, n, excluir=(), saltar_inicio=300):
    """Ventanas donde el streamer sube la voz respecto a lo normal en esos minutos.
    Compara con la mediana de los 3 minutos alrededor: un grito en una partida tranquila
    cuenta igual que uno en una persecución."""
    db = niveles_audio(audio)
    if len(db) < 120:
        return []
    seg = db[: len(db) // 2 * 2].reshape(-1, 2).max(axis=1)          # 1 valor por segundo
    k = 181
    pad = np.pad(seg, k // 2, mode="edge")
    base = np.array([np.median(pad[i:i + k]) for i in range(0, len(seg), 5)])
    base = np.interp(np.arange(len(seg)), np.arange(0, len(seg), 5), base)
    rel = seg - base
    silencio = base < -50                                              # pantallas de espera sin voz
    z = np.clip(_robusto(rel), 0, 8)
    z[silencio] = 0
    señal = np.convolve(z, np.ones(4) / 4, mode="same")               # picos sostenidos, no clics
    # actividad: un momento con varios picos seguidos vale más que un grito aislado
    actividad = np.convolve((z > 2).astype(np.float32), np.ones(20) / 20, mode="same")
    señal = señal + 3 * actividad
    señal[: min(len(señal), saltar_inicio)] = 0                         # intro y menús del principio
    orden = np.argsort(-señal)
    elegidos = []
    for i in orden:
        if señal[i] <= 0.5 or len(elegidos) >= n:
            break
        ini = max(0, i - 0.6 * dur_clip)
        if any(abs(i - j) < dur_clip * 1.5 for j in elegidos):
            continue
        if any(ini < b and ini + dur_clip > a for a, b in excluir):
            continue
        elegidos.append(int(i))
    return [{"pico": i, "inicio": max(0.0, i - 0.6 * dur_clip), "fin": max(0.0, i - 0.6 * dur_clip) + dur_clip,
             "score_audio": round(float(señal[i]), 2)} for i in elegidos]


# ---------------------------------------------------------------- 3. transcripción

_MODELO = None


def transcribir(audio, inicio, fin, idioma=None):
    """Palabras con su tiempo (s del vídeo original). Solo del tramo pedido."""
    global _MODELO
    from faster_whisper import WhisperModel
    if _MODELO is None:
        _MODELO = WhisperModel(os.environ.get("WHISPER_MODELO", "small"), device="cpu", compute_type="int8")
    wav = os.path.join(tempfile.gettempdir(), "tramo.wav")
    run(["ffmpeg", "-y", "-v", "error", "-ss", f"{inicio:.2f}", "-i", audio, "-t", f"{fin - inicio:.2f}",
         "-ac", "1", "-ar", "16000", wav], 300)
    partes, _ = _MODELO.transcribe(wav, language=idioma, word_timestamps=True, vad_filter=True, beam_size=1)
    palabras = []
    for p in partes:
        for w in p.words or []:
            t = w.word.strip()
            if t:
                palabras.append({"t": round(inicio + w.start, 2), "f": round(inicio + w.end, 2), "w": t})
    return palabras


EMOCION = re.compile(
    r"\b(no way|oh my god|omg|wtf|what the|holy|bro+|dude|let'?s go+|yo+|nah+|run|help|wait|insane|crazy|"
    r"oh no|jaja+|haha+|lol|lmao|no puede ser|vamos+|corre|ayuda|espera|dios|qu[eé]|madre m[ií]a)\b", re.I)


def puntuar_texto(palabras, inicio, fin):
    """Exclamaciones, risas y ritmo de habla en la ventana."""
    w = [p["w"] for p in palabras if inicio <= p["t"] <= fin]
    if not w:
        return 0.0
    texto = " ".join(w)
    emo = len(EMOCION.findall(texto))
    risa = len(re.findall(r"(ja){2,}|(ha){2,}|\[laugh", texto, re.I))
    mayus = sum(1 for x in w if x.isupper() and len(x) > 2)
    ritmo = len(w) / max(1.0, fin - inicio)
    return 0.8 * emo + 1.0 * risa + 0.3 * mayus + 0.5 * min(ritmo, 4)


def texto(palabras, inicio, fin):
    return " ".join(p["w"] for p in palabras if inicio <= p["t"] <= fin)


# ---------------------------------------------------------------- 4. Gemini

SISTEMA = """Eres editor de clips virales de streams de videojuegos para TikTok e Instagram Reels.
De una lista de momentos candidatos eliges los que funcionan SIN CONTEXTO: alguien que no conoce
el stream entiende qué pasa en los 3 primeros segundos y reacciona.
Prioriza: reacción fuerte del streamer (grito, risa, susto, enfado), algo inesperado, fails,
momentos graciosos o polémicos, frases memorables.
Descarta: charla tranquila, menús, pantallas de carga, publicidad, momentos que dependen de algo anterior,
y cualquier cosa que incumpla las reglas de la campaña.
Además escribes el APORTE PROPIO del editor, lo que hace que el clip no sea un simple repost:
- "contexto": lo que el espectador NO sabe y necesita para que el momento pegue más (qué estaba intentando,
  cuánto llevaba, qué había en juego). Nunca describas lo que ya se ve en pantalla.
- "comentarios": 1 a 3 comentarios cortos del editor en momentos clave: un dato, una ironía, el remate, una
  pregunta al público. Deben añadir algo; repetir lo que dice el streamer no vale.
Nunca inventes hechos que no salgan del título del stream o de la transcripción.
Responde solo con JSON válido."""


def _prompt(cands, n, vod, camp):
    filas = [json.dumps({"id": i, "inicio": round(c["inicio"], 1), "fin": round(c["fin"], 1),
                         "intensidad": c["score"], "transcripcion": (c.get("texto") or "(sin voz)")[:700]},
                        ensure_ascii=False) for i, c in enumerate(cands)]
    lengua = "inglés de EE. UU." if camp.get("idioma", "en") == "en" else "español latino"
    reglas = (camp.get("reglas") or "").strip()[:2500]
    return f"""Stream: "{vod.get('titulo', '')}" de {vod.get('canal') or 'el streamer'}.
Campaña: {camp.get('nombre', '')}.
Reglas de la campaña (obligatorias): {reglas or 'sin reglas extra'}
Candidatos:
{chr(10).join(filas)}

Elige hasta {n} candidatos (solo los que valgan la pena; si ninguno sirve, devuelve []).
Para cada uno: {{"id", "puntuacion" (0-100 potencial viral), "ajuste_inicio" y "ajuste_fin" (segundos entre -8 y 8
para empezar justo antes de la acción y cortar justo después del remate),
"gancho" (MAYÚSCULAS, {lengua}, 3 a 7 palabras, nombra lo concreto que pasa o al streamer, nunca genérico como
"THIS IS CRAZY", sin emojis), "descripcion" ({lengua}, 1 o 2 frases para el post que aporten opinión o contexto
y terminen con una pregunta al público, sin hashtags),
"contexto" ({lengua}, 3 a 9 palabras, se ve los 2 primeros segundos; "" si no hace falta),
"comentarios" (lista de 1 a 3 {{"t": segundo del stream entre inicio y fin, "texto": {lengua}, 2 a 7 palabras}})}}.
Devuelve un array JSON ordenado de mejor a peor."""


def _claves_gemini():
    """Una o varias claves (separadas por coma, espacio o salto de línea), como en tus otros bots."""
    raw = os.environ.get("GEMINI_API_KEY", "").translate(dict.fromkeys(map(ord, "\ufeff\u200b\u200c\u200d\u2060")))
    return list(dict.fromkeys(x.strip("\"'[] ") for x in re.split(r"[\s,;]+", raw) if x.strip("\"'[] ")))


def gemini(prompt, sistema=SISTEMA):
    claves = _claves_gemini()
    if not claves:
        raise RuntimeError("Falta GEMINI_API_KEY")
    modelos = [m.strip() for m in (os.environ.get("GEMINI_MODELO") or
               "gemini-3.8-flash,gemini-3.5-flash-lite,gemini-2.5-flash").split(",") if m.strip()]
    ultimo = None
    for m in modelos:
        for intento in range(2 * len(claves) + 1):
            clave = claves[intento % len(claves)]       # si una clave se queda sin cupo, prueba la siguiente
            r = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent",
                headers={"x-goog-api-key": clave},
                json={"systemInstruction": {"parts": [{"text": sistema}]},
                      "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                      "generationConfig": {"responseMimeType": "application/json", "temperature": 0.4}},
                timeout=120)
            if r.status_code == 200:
                try:
                    return json.loads(r.json()["candidates"][0]["content"]["parts"][0]["text"])
                except Exception as e:
                    ultimo = f"{m}: respuesta rara ({e})"
                    break
            ultimo = f"{m}: HTTP {r.status_code} {r.text[:200]}"
            if r.status_code in (429, 500, 503):
                time.sleep(5 if r.status_code == 429 and len(claves) > 1 else 20 * (intento + 1))
                continue
            break                                  # 404 u otro: probar el siguiente modelo
    raise RuntimeError(f"Gemini no respondió: {ultimo}")


def _gancho_simple(c, camp):
    """Plan B sin IA: la frase más gritada del momento."""
    frases = re.split(r"(?<=[.!?])\s+", c.get("texto") or "")
    mejor = max(frases, key=lambda f: len(EMOCION.findall(f)) + f.count("!"), default="")
    palabras = re.sub(r"[^\w' ?!¿¡]", "", mejor).split()[:7]
    if len(palabras) >= 3:
        return " ".join(palabras).upper()
    return "WAIT FOR IT..." if camp.get("idioma", "en") == "en" else "MIRA LO QUE PASA..."


def _es_num(x):
    try:
        float(x)
        return True
    except (TypeError, ValueError):
        return False


def elegir_momentos(cands, n, vod, camp):
    """Gemini elige y escribe el gancho. Si Gemini falla, gana el que más puntúe."""
    try:
        datos = gemini(_prompt(cands, n, vod, camp))
        if isinstance(datos, dict):
            datos = next((v for v in datos.values() if isinstance(v, list)), [])
        elegidos = []
        for d in datos:
            try:
                c = cands[int(d["id"])]
            except Exception:
                continue
            if c in [e["cand"] for e in elegidos] or int(d.get("puntuacion", 50)) < int(camp.get("puntuacion_minima", 55)):
                continue
            elegidos.append({"cand": c, "puntuacion": int(d.get("puntuacion", 50)),
                             "ai": max(-8.0, min(8.0, float(d.get("ajuste_inicio") or 0))),
                             "af": max(-8.0, min(8.0, float(d.get("ajuste_fin") or 0))),
                             "gancho": str(d.get("gancho", "")).strip().upper()[:70] or _gancho_simple(c, camp),
                             "descripcion": str(d.get("descripcion", "")).strip()[:400],
                             "contexto": str(d.get("contexto") or "").strip()[:80],
                             "comentarios": [{"t": float(x.get("t")), "texto": str(x.get("texto", "")).strip()[:60]}
                                             for x in (d.get("comentarios") or [])[:3]
                                             if isinstance(x, dict) and x.get("texto") and _es_num(x.get("t"))]})
            if len(elegidos) >= n:
                break
        return elegidos
    except Exception as e:
        print(f"[gemini] {e} -> elijo sin IA")
        mejores = sorted(cands, key=lambda c: -c["score"])[:n]
        return [{"cand": c, "puntuacion": 50, "ai": 0, "af": 0, "gancho": _gancho_simple(c, camp),
                 "descripcion": ""} for c in mejores]


# ---------------------------------------------------------------- 5. encuadre

def _fotogramas(video, desfase, dur, n=10):
    import cv2
    cap = cv2.VideoCapture(video)
    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    frames = []
    for k in range(n):
        t = desfase + dur * (k + 0.5) / n
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(t * fps))
        ok, f = cap.read()
        if ok:
            frames.append(f)
    cap.release()
    return frames


def _detector_caras():
    """YuNet (recursos/caras.onnx, lo baja el workflow) y si no, el clásico de OpenCV."""
    import cv2
    modelo = os.path.join(FUENTES_DIR, "caras.onnx")
    if os.path.exists(modelo) and hasattr(cv2, "FaceDetectorYN"):
        det = cv2.FaceDetectorYN.create(modelo, "", (320, 320), 0.75)

        def yunet(img):
            det.setInputSize((img.shape[1], img.shape[0]))
            _, caras = det.detect(img)
            return [tuple(c[:4]) for c in caras] if caras is not None else []
        return yunet
    ruta = os.path.join(getattr(getattr(cv2, "data", None), "haarcascades", ""), "haarcascade_frontalface_default.xml")
    if os.path.exists(ruta):
        casc = cv2.CascadeClassifier(ruta)
        return lambda img: list(casc.detectMultiScale(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), 1.1, 6, minSize=(28, 28)))
    print("[caras] sin detector: todos los clips salen en formato juego")
    return None


def analizar_imagen(video, desfase, dur):
    """Decide el formato: 'split' (cámara arriba, juego abajo), 'cara' (cámara a pantalla
    completa) o 'juego'. También avisa si el tramo es un menú quieto o está a oscuras."""
    import cv2
    frames = _fotogramas(video, desfase, dur)
    if not frames:
        return {"formato": "juego", "malo": "no pude leer el vídeo"}
    h, w = frames[0].shape[:2]
    grises = [cv2.cvtColor(f, cv2.COLOR_BGR2GRAY) for f in frames]
    if np.mean([g.mean() for g in grises]) < 18:
        return {"formato": "juego", "malo": "pantalla oscura"}
    cambio = np.mean([cv2.absdiff(a, b).mean() for a, b in zip(grises, grises[1:])]) if len(grises) > 1 else 10
    if cambio < 1.5:
        return {"formato": "juego", "malo": "imagen quieta (menú o pausa)"}
    detectar = _detector_caras()
    if detectar is None:
        return {"formato": "juego"}
    caras = []
    for f in frames:
        peq = cv2.resize(f, (960, int(960 * h / w)))
        esc = w / 960
        enc = detectar(peq)
        if len(enc):
            x, y, cw, ch = max(enc, key=lambda b: b[2] * b[3])
            caras.append((x * esc, y * esc, cw * esc, ch * esc))
    if len(caras) < len(grises) * 0.5:
        return {"formato": "juego"}
    caras = np.array(caras)
    cx, cy = np.median(caras[:, 0] + caras[:, 2] / 2), np.median(caras[:, 1] + caras[:, 3] / 2)
    disp = np.median(np.hypot(caras[:, 0] + caras[:, 2] / 2 - cx, caras[:, 1] + caras[:, 3] / 2 - cy))
    tam = float(np.median(caras[:, 2]))
    if disp > tam * 1.2:                     # caras que saltan: son del juego, no de una webcam
        return {"formato": "juego"}
    if tam > w * 0.16:
        return {"formato": "cara", "cara": (cx, cy, tam)}
    return {"formato": "split", "cara": (cx, cy, tam)}


def _par(x):
    return int(x) // 2 * 2


def filtro_video(info, w, h):
    """Filtro de ffmpeg que deja el lienzo 1080x1920."""
    if info["formato"] == "split":
        cx, cy, tam = info["cara"]
        cw = min(w, max(tam * 3.4, w * 0.18))
        ch = cw * CAM_ALTO / ANCHO
        if ch > h:
            ch, cw = h, h * ANCHO / CAM_ALTO
        x = min(max(0, cx - cw / 2), w - cw)
        y = min(max(0, cy - ch * 0.45), h - ch)
        gw = min(w, h * ANCHO / JUEGO_ALTO)
        gx = (w - gw) / 2
        return (f"[0:v]split[a][b];[a]crop={_par(cw)}:{_par(ch)}:{_par(x)}:{_par(y)},scale={ANCHO}:{CAM_ALTO},setsar=1[cam];"
                f"[b]crop={_par(gw)}:{_par(h)}:{_par(gx)}:0,scale={ANCHO}:{JUEGO_ALTO},setsar=1[juego];"
                f"[cam][juego]vstack[lienzo]")
    if info["formato"] == "cara":
        cx, _, _ = info["cara"]
        cw = min(w, h * ANCHO / ALTO)
        x = min(max(0, cx - cw / 2), w - cw)
        return f"[0:v]crop={_par(cw)}:{_par(h)}:{_par(x)}:0,scale={ANCHO}:{ALTO},setsar=1[lienzo]"
    # juego: centro en 3:4 grande sobre el mismo vídeo desenfocado
    gw = min(w, h * 0.75)
    return (f"[0:v]split[a][b];[a]scale={ANCHO}:{ALTO}:force_original_aspect_ratio=increase,crop={ANCHO}:{ALTO},"
            f"boxblur=24:2,eq=brightness=-0.08[fondo];[b]crop={_par(gw)}:{_par(h)}:{_par((w - gw) / 2)}:0,"
            f"scale={ANCHO}:-2,setsar=1[centro];[fondo][centro]overlay=0:(H-h)/2[lienzo]")


# ---------------------------------------------------------------- 6. textos (ASS)

def _ass_t(s):
    s = max(0.0, s)
    return f"{int(s // 3600)}:{int(s % 3600 // 60):02d}:{s % 60:05.2f}"


def _limpio(s):
    return re.sub(r"[{}\\]", "", s).replace("\n", " ").strip()


def grupos_subtitulos(palabras, inicio, fin):
    """De 1 a 3 palabras por pantalla; corta en pausas y signos."""
    ws = [p for p in palabras if inicio - 0.05 <= p["t"] < fin]
    grupos, actual = [], []
    for i, p in enumerate(ws):
        actual.append(p)
        pausa = i + 1 < len(ws) and ws[i + 1]["t"] - p["f"] > 0.35
        if len(actual) == 3 or pausa or re.search(r"[.!?,]$", p["w"]) or i == len(ws) - 1:
            grupos.append(actual)
            actual = []
    return grupos


def crear_ass(ruta, formato, gancho, palabras, inicio, dur, aviso="", texto_fijo="", contexto="", comentarios=()):
    """Gancho en caja blanca con letras negras + subtítulos con la palabra que suena en amarillo."""
    y_gancho = CAM_ALTO if formato == "split" else int(ALTO * 0.2)
    y_subs = int(CAM_ALTO + JUEGO_ALTO * 0.56) if formato == "split" else int(ALTO * 0.68)
    cab = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {ANCHO}
PlayResY: {ALTO}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Gancho,Anton,92,&H00000000,&H00000000,&H00FFFFFF,&H00FFFFFF,0,0,0,0,100,100,0,0,3,18,0,5,110,110,0,1
Style: Sub,Anton,112,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,0,0,0,0,100,100,1,0,1,7,3,5,60,60,0,1
Style: Aviso,Anton,62,&H00000000,&H00000000,&H00FFFFFF,&H00FFFFFF,0,0,0,0,100,100,1,0,3,12,0,7,40,40,40,1
Style: Fijo,Anton,46,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,0,0,0,0,100,100,1,0,3,10,0,2,60,60,150,1
Style: Contexto,Anton,74,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,1,0,3,22,0,5,90,90,0,1
Style: Comentario,Anton,62,&H00000000,&H00000000,&H0000D4FF,&H0000D4FF,0,0,0,0,100,100,1,0,3,14,0,5,120,120,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = []
    if gancho:
        ev.append(f"Dialogue: 2,{_ass_t(0)},{_ass_t(dur)},Gancho,,0,0,0,,{{\\pos({ANCHO // 2},{y_gancho})}}{_limpio(gancho)}")
    if aviso:
        # aviso de publicidad bien visible (caja blanca, arriba a la izquierda) en los primeros 4 s
        ev.append(f"Dialogue: 3,{_ass_t(0)},{_ass_t(min(4.0, dur))},Aviso,,0,0,0,,{_limpio(aviso)}")
    if texto_fijo:
        ev.append(f"Dialogue: 3,{_ass_t(0)},{_ass_t(dur)},Fijo,,0,0,0,,{_limpio(texto_fijo)}")
    # aporte propio: contexto al principio y comentarios del editor en los momentos clave
    y_aporte = CAM_ALTO + 230 if formato == "split" else int(ALTO * 0.44)
    fin_contexto = 0.0
    if contexto:
        fin_contexto = min(2.4, dur - 1)
        ev.append(f"Dialogue: 4,{_ass_t(0)},{_ass_t(fin_contexto)},Contexto,,0,0,0,,"
                  f"{{\\pos({ANCHO // 2},{y_aporte})\\fad(0,200)}}{_limpio(contexto).upper()}")
    ocupado = fin_contexto
    for k, c in enumerate(sorted(comentarios or [], key=lambda x: x["t"])):
        t0 = max(c["t"], ocupado + 0.3, 0.5)
        if t0 > dur - 1.2:
            break
        t1 = min(t0 + 2.0, dur - 0.2)
        giro = -3 if k % 2 else 3
        ev.append(f"Dialogue: 4,{_ass_t(t0)},{_ass_t(t1)},Comentario,,0,0,0,,"
                  f"{{\\pos({ANCHO // 2},{y_aporte})\\frz{giro}\\fscx70\\fscy70\\t(0,120,\\fscx100\\fscy100)}}"
                  f"{_limpio(c['texto']).upper()}")
        ocupado = t1
    for g in grupos_subtitulos(palabras, inicio, inicio + dur):
        fin_grupo = g[-1]["f"]
        for k, p in enumerate(g):
            t0 = p["t"] - inicio
            t1 = (g[k + 1]["t"] if k + 1 < len(g) else fin_grupo) - inicio
            if t1 <= t0:
                t1 = t0 + 0.2
            trozos = []
            for j, q in enumerate(g):
                w = _limpio(q["w"]).upper().strip(",.")
                trozos.append("{\\c&H0000FFFF&}" + w + "{\\c&H00FFFFFF&}" if j == k else w)
            ev.append(f"Dialogue: 1,{_ass_t(t0)},{_ass_t(min(t1, dur))},Sub,,0,0,0,,"
                      f"{{\\pos({ANCHO // 2},{y_subs})}}{' '.join(trozos)}")
    with open(ruta, "w", encoding="utf-8") as f:
        f.write(cab + "\n".join(ev) + "\n")


# ---------------------------------------------------------------- 7. montaje

def montar(video, desfase, dur, salida, gancho, palabras, inicio, aviso="", pico=None, texto_fijo="", tarjeta=None,
           contexto="", comentarios=()):
    """Monta el clip. Devuelve (formato, segundos extra de la tarjeta final) o lanza ValueError si no sirve.
    Además del gancho y los subtítulos añade un zoom corto en el momento fuerte y una barra de progreso:
    ediciones propias que Instagram y TikTok piden para no tratar el clip como contenido reciclado."""
    info = analizar_imagen(video, desfase, dur)
    if info.get("malo"):
        raise ValueError(info["malo"])
    out = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
               "-of", "csv=p=0", video], 60).strip().split(",")
    w, h = int(out[0]), int(out[1])
    ass = salida[:-4] + ".ass"
    crear_ass(ass, info["formato"], gancho, palabras, inicio, dur, aviso, texto_fijo, contexto, comentarios)
    esc = lambda p: os.path.abspath(p).replace("\\", "/").replace(":", "\\:").replace("'", "")
    zoom = ""
    if pico is not None and 1 < pico < dur - 1:
        z = f"1+0.10*max(0,1-abs(it-{pico:.2f})/0.6)"
        zoom = (f",zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={ANCHO}x{ALTO}:fps=30")
    filtro = (filtro_video(info, w, h) + f";[lienzo]fps=30{zoom},ass='{esc(ass)}':fontsdir='{esc(FUENTES_DIR)}'[t];"
              f"color=c=0xFFD400:s={ANCHO}x10:r=30[barra];"
              f"[t][barra]overlay=x='-w+w*t/{dur:.2f}':y=H-10:shortest=1,format=yuv420p[v]")
    principal = salida if not tarjeta else salida[:-4] + "_sin_tarjeta.mp4"
    run(["ffmpeg", "-y", "-v", "error", "-ss", f"{desfase:.2f}", "-i", os.path.abspath(video), "-t", f"{dur:.2f}",
         "-filter_complex", filtro, "-map", "[v]", "-map", "0:a:0?", "-r", "30", "-t", f"{dur:.2f}",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-profile:v", "high", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-af", "loudnorm=I=-14:TP=-1.5:LRA=11",
         "-movflags", "+faststart", os.path.abspath(principal)], timeout=1800)
    _cwd_cleanup(ass)
    extra = 0.0
    if tarjeta:
        extra = pegar_tarjeta(principal, tarjeta, salida)
        _cwd_cleanup(principal)
    return info["formato"], extra


def bajar_tarjeta(url, carpeta):
    """La tarjeta final que entrega la campaña (vídeo o imagen), una vez por turno."""
    destino = os.path.join(carpeta, "tarjeta_" + hashlib.sha1(url.encode()).hexdigest()[:8])
    previos = [f for f in os.listdir(carpeta) if f.startswith(os.path.basename(destino))] if os.path.isdir(carpeta) else []
    if previos:
        return os.path.join(carpeta, previos[0])
    if _DRIVE.search(url):
        import gdown
        ruta = gdown.download(url=url, output=destino, quiet=True, fuzzy=True)
    else:
        r = requests.get(url, timeout=120)
        r.raise_for_status()
        tipo = r.headers.get("content-type", "")
        ruta = destino + (".png" if "image" in tipo else ".mp4")
        with open(ruta, "wb") as f:
            f.write(r.content)
    if not ruta or not os.path.exists(ruta):
        raise RuntimeError("no pude bajar la tarjeta final de la campaña")
    return ruta


def _tiene_audio(ruta):
    return bool(run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                     "-of", "csv=p=0", ruta], 60, check=False).strip())


def pegar_tarjeta(principal, tarjeta, salida, segundos_imagen=2.5):
    """Añade la tarjeta final (vertical, con su audio o en silencio). Devuelve los segundos añadidos."""
    es_imagen = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_name",
                     "-of", "csv=p=0", tarjeta], 60).strip() in ("png", "mjpeg", "webp", "bmp")
    largo = segundos_imagen if es_imagen else duracion(tarjeta)
    entrada = ["-loop", "1", "-t", f"{largo:.2f}", "-i", tarjeta] if es_imagen else ["-i", tarjeta]
    norma = "aresample=44100,aformat=channel_layouts=stereo"
    a_main = f"[0:a]{norma}[ma]" if _tiene_audio(principal) else \
        f"anullsrc=r=44100:cl=stereo,atrim=0:{duracion(principal):.2f}[ma]"
    a_card = f"[1:a]{norma},atrim=0:{largo:.2f}[ta]" if (not es_imagen and _tiene_audio(tarjeta)) else \
        f"anullsrc=r=44100:cl=stereo,atrim=0:{largo:.2f}[ta]"
    filtro = (f"[1:v]scale={ANCHO}:{ALTO}:force_original_aspect_ratio=decrease,pad={ANCHO}:{ALTO}:(ow-iw)/2:(oh-ih)/2,"
              f"setsar=1,fps=30,format=yuv420p,trim=0:{largo:.2f},setpts=PTS-STARTPTS[tv];"
              f"[0:v]setsar=1,fps=30,format=yuv420p[mv];{a_main};{a_card};"
              f"[mv][ma][tv][ta]concat=n=2:v=1:a=1[v][a]")
    run(["ffmpeg", "-y", "-v", "error", "-i", principal, *entrada, "-filter_complex", filtro, "-map", "[v]", "-map", "[a]",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
         "-ar", "44100", "-movflags", "+faststart", salida], timeout=900)
    return duracion(salida) - duracion(principal)


def _cwd_cleanup(p):
    try:
        os.remove(p)
    except OSError:
        pass


# ---------------------------------------------------------------- todo junto

def producir(camp, n, carpeta, usados):
    """Hasta n clips nuevos de una campaña. Devuelve (clips, vod)."""
    os.makedirs(carpeta, exist_ok=True)
    dur = float(camp.get("duracion", 30))
    ultimo_error = None
    # los momentos fuertes los cortan muchos clippers en horas: primero lo más reciente
    for vod in elegir_vods(camp.get("fuentes") or [], usados, camp.get("max_edad_dias", 3)):
        print(f"[{camp['nombre']}] VOD: {vod['titulo'][:80]} ({vod['url']})")
        try:
            clips, hubo = _producir_de(vod, camp, n, carpeta, usados, dur)
        except Exception as e:                     # VOD de suscriptores, borrado, bloqueado...
            ultimo_error = e
            usados.setdefault(vod["id"], {})["fallos"] = usados.get(vod["id"], {}).get("fallos", 0) + 1
            print(f"[{camp['nombre']}] no pude usar ese VOD: {e}")
            continue
        if clips or hubo:
            return clips, vod
    if ultimo_error:
        raise ultimo_error
    print(f"[{camp['nombre']}] no hay grabaciones nuevas en sus fuentes")
    return [], None


def _producir_de(vod, camp, n, carpeta, usados, dur):
    """Clips de una grabación. Devuelve (clips, quedaban_momentos)."""
    usados.setdefault(vod["id"], {})["ts"] = time.time()
    previos = [tuple(x) for x in usados.get(vod["id"], {}).get("tramos", [])]
    audio = bajar_audio(vod, carpeta, float(os.environ.get("MAX_HORAS_ANALISIS", "6")))
    cands = candidatos(audio, dur, max(8, n * 4), excluir=previos)
    if not cands:
        usados.setdefault(vod["id"], {})["agotado"] = True
        return [], False
    # transcribir solo los candidatos (con margen para que Gemini entienda el contexto)
    idioma = camp.get("idioma_stream") or None
    for c in cands:
        c["palabras"] = transcribir(audio, max(0, c["inicio"] - 8), c["fin"] + 8, idioma)
        c["texto"] = texto(c["palabras"], c["inicio"] - 8, c["fin"] + 8)
        c["score"] = round(c["score_audio"] + puntuar_texto(c["palabras"], c["inicio"], c["fin"]), 2)
        # música de fondo: riesgo de derechos (Content Rewards te hace responsable) -> fuera
        c["musica"] = bool(re.search(r"♪|\[(music|música|musica)|\((music|música)", c["texto"], re.I))
    sin_musica = [c for c in cands if not c["musica"]]
    if len(sin_musica) < len(cands):
        print(f"[clips] {len(cands) - len(sin_musica)} momento(s) con música descartados")
        for c in cands:
            if c["musica"]:
                usados.setdefault(vod["id"], {}).setdefault("tramos", []).append([c["inicio"], c["fin"]])
    cands = sorted(sin_musica, key=lambda c: -c["score"])[: max(6, n * 3)]
    if not cands:
        return [], False
    elegidos = elegir_momentos(cands, n + 2, vod, camp)          # 2 de reserva por si alguno no sirve
    tramos = usados.setdefault(vod["id"], {}).setdefault("tramos", [])
    elegidas = [e["cand"] for e in elegidos]
    for c in cands:                      # lo que la IA ya descartó no se vuelve a analizar
        if c not in elegidas:
            tramos.append([c["inicio"], c["fin"]])
    tarjeta = None
    if camp.get("tarjeta_final"):
        try:
            tarjeta = bajar_tarjeta(camp["tarjeta_final"], carpeta)
        except Exception as e:
            raise RuntimeError(f"la campaña pide tarjeta final y no pude bajarla: {e}")
    largo_tarjeta = 3.0 if tarjeta else 0.0
    minimo = max(12.0, dur - 10, float(camp.get("duracion_min") or 0) - largo_tarjeta + 0.5)
    maximo = min(90.0, dur + 15, (float(camp.get("duracion_max") or 999)) - largo_tarjeta - 0.5)
    clips = []
    for k, e in enumerate(elegidos):
        if len(clips) >= n:
            break
        c = e["cand"]
        ini = max(0.0, c["inicio"] + e["ai"])
        fin = c["fin"] + e["af"]
        fin = min(max(fin, ini + minimo), ini + max(minimo, maximo))
        nombre = f"clip_{int(time.time())}_{k}"
        try:
            tramo, desfase = bajar_tramo(vod, ini, fin, carpeta, nombre + "_raw")
            salida = os.path.join(carpeta, nombre + ".mp4")
            formato, extra = montar(tramo, desfase, fin - ini, salida, e["gancho"], c["palabras"], ini,
                                    camp.get("aviso") or "#ad", pico=c["pico"] - ini,
                                    texto_fijo=camp.get("texto_pantalla") or "", tarjeta=tarjeta,
                                    contexto=e.get("contexto", ""),
                                    comentarios=[{"t": x["t"] - ini, "texto": x["texto"]} for x in e.get("comentarios", [])
                                                 if ini <= x["t"] <= fin])
            _cwd_cleanup(tramo)
        except ValueError as malo:
            print(f"[clip] descartado ({malo})")
            tramos.append([ini, fin])
            continue
        except Exception as err:
            print(f"[clip] error: {err}")
            continue
        tramos.append([ini, fin])
        clips.append({"archivo": salida, "gancho": e["gancho"], "descripcion": e["descripcion"],
                      "puntuacion": e["puntuacion"], "formato": formato, "inicio": ini, "fin": fin,
                      "extra_s": extra, "con_tarjeta": bool(tarjeta),
                      "aviso_en_video": bool(camp.get("aviso") or "#ad")})
    if not clips and len(cands) < 3:
        usados.setdefault(vod["id"], {})["agotado"] = True
    return clips, bool(clips)
