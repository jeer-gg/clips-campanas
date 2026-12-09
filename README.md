# Bot de clips para Content Rewards

Corta clips de los streams de tus campañas, los monta en 9:16 (cámara arriba y juego abajo,
gancho en caja blanca, subtítulos con la palabra que suena en amarillo), los publica en tus
cuentas de Instagram y TikTok, y te manda el enlace por Telegram para enviarlo a Content Rewards
antes de 30 minutos.

## Archivos

| Archivo | Qué hace |
|---|---|
| `bot.py` | Turnos, horario, reparto de cuentas, botones de Telegram, diagnóstico y memoria |
| `clips.py` | Busca la grabación (Twitch, Kick, YouTube, Drive), elige momentos y monta el clip |
| `publicar.py` | Instagram (tu app de Meta, subida directa a Meta), TikTok (Zernio, opcional) y Telegram |
| `campanas.py` | Lee Content Rewards directo: busca las mejores campañas y convierte las reglas de las tuyas en ajustes |
| `cr.py` | Tu sesión de Content Rewards (código por Telegram, guardada cifrada) y modo explorar |
| `campanas.yml` | **Tus campañas.** Lo único que editas a mano |
| `estado.json` | Memoria del bot (la crea y guarda él solo) |

## Puesta en marcha (en este orden)

1. **Telegram:** crea un bot NUEVO solo para este proyecto con @BotFather. No reutilices el de
   explicativos-bot: los dos leerían los mismos botones y se los robarían.
2. **Secretos** (Settings > Secrets and variables > Actions > Secrets): ver tabla.
3. **Actions > Bot de clips > Run workflow > `diagnostico`:** te llega a Telegram qué conexión
   funciona y cuál no.
4. **Run workflow > `explorar`:** inicia tu sesión de Content Rewards (te pide el código por Telegram).
5. **Únete a una campaña** y pega su enlace en `campanas.yml`. El bot te manda el resumen de sus reglas: apruébalo.
6. **Run workflow > `prueba`:** te manda 1 o 2 clips a Telegram sin publicar nada.
7. Cuando te gusten: variable `ACTIVAR_PUBLICACION` = `1`. Desde ahí trabaja solo.

## Secretos

| Secreto | De dónde sale |
|---|---|
| `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID` | El bot nuevo de Telegram y tu chat |
| `GEMINI_API_KEY` | La misma de tus otros bots (admite varias separadas por coma) |
| `ZERNIO_API_KEY` | Solo si usas TikTok (`REDES=instagram,tiktok`). zernio.com > Dashboard > API keys; varias claves separadas por coma |
| `IG_CUENTAS` | Lista JSON de tus cuentas de Instagram (ver abajo) |
| `CR_CORREO` | El correo de tu cuenta de Content Rewards |
| `CR_LLAVE` | Una frase larga inventada; cifra tu sesión de Content Rewards |
| `YT_COOKIES` | Opcional, solo si una campaña usa YouTube (el mismo de tu bot de Alofoke) |
| `WORKFLOW_TOKEN` | Opcional, para que el ZIP también actualice los workflows |

`IG_CUENTAS`: cada cuenta de Instagram tiene que ser de creador o empresa y estar vinculada a
su propia página de Facebook. El token es el de esa página, sacado con tu app de Meta
("Videos Plus") con los permisos `instagram_basic`, `instagram_content_publish` y
`pages_read_engagement`.

```json
[
  {"nombre": "gtaclips1", "ig_id": "17841400000000001", "token": "EAAG..."},
  {"nombre": "gtaclips2", "ig_id": "17841400000000002", "token": "EAAG..."}
]
```

## Variables (pestaña Variables, todas opcionales)

| Variable | Por defecto | Qué hace |
|---|---|---|
| `AUTOMATICO` | `1` | Con tu sesión de Content Rewards: se une solo a las mejores campañas abiertas (sin solicitud), publica y envía cada link a Content Rewards. Si un envío falla, te manda el link para que lo envíes tú. `0` = solo recomienda y tú te unes y envías |
| `CR_ENSAYO` | `1` | Modo ensayo: en Content Rewards hace todo menos el último clic y te manda la captura. Cuando veas que acierta, ponlo en `0` |
| `CAMPANAS_MAX` | `4` | Cuántas campañas activas a la vez (las tuyas de campanas.yml + las que el bot elige) |
| `REDES` | `instagram` | Dónde publica el bot: `instagram`, o `instagram,tiktok` para volver a usar TikTok con Zernio. Solo elige campañas que paguen en esas redes |
| `ACTIVAR_PUBLICACION` | `0` | `0` = no publica nada (solo busca campañas). `1` = trabaja |
| `MODO_PUBLICACION` | `auto` | `auto` publica solo. `boton` te manda el clip y se publica cuando tocas "Publicar ahora" |
| `HORA_INICIO`, `HORA_FIN` | `10`, `22` | Horario de publicación (hora de RD) |
| `INTERVALO_HORAS` | `2` | Horas entre turnos (más unos minutos al azar) |
| `MAX_DIA_CUENTA` | `5` | Clips al día por cuenta (después de la rampa) |
| `CLIPS_POR_TURNO` | `10` | Tope de clips por turno |
| `WHISPER_MODELO` | `small` | `base` es más rápido, `medium` más preciso |
| `TIKTOK_CONTENIDO_COMERCIAL` | `brand_content` | Etiqueta de contenido de marca en TikTok (`none`, `brand_organic` o `brand_content`) |
| `APROBAR_REGLAS` | `1` | Antes de publicar en una campaña nueva (o si cambian sus reglas) te pide aprobar el resumen |
| `RAMPA_CUENTAS_NUEVAS` | `0` | `0` = 5 clips por cuenta desde el primer día. `1` = rampa: 2 la 1ª semana, 3 la 2ª, luego `MAX_DIA_CUENTA` |
| `VISTAS_ESPERADAS` | `1500` | Vistas típicas de tus clips; sirve para descartar campañas con un mínimo de vistas inalcanzable |

## Lo que hace solo

**Elegir campañas**
- Cada día a partir de las 9:00 lee la lista pública de Content Rewards, abre las más prometedoras y te
  manda las 5 mejores. Puntúa lo que de verdad pagaría a tus cuentas: tarifa en Instagram/TikTok,
  mínimo de vistas para cobrar, tope por clip, presupuesto que queda y competencia.
- Descarta las que no encajan con el bot (UGC, crear personajes, voz en off...), las agotadas (90% gastado)
  y las que piden un mínimo de vistas muy por encima de `VISTAS_ESPERADAS`.

**Cumplir las reglas**
- Lee cada campaña tuya (con tu sesión ve también los requisitos bloqueados) y Gemini convierte sus
  reglas en ajustes: duración mínima y máxima, idioma, aviso, hashtags y menciones obligatorios, texto
  fijo en pantalla, tarjeta final, contenido prohibido y "solo contenido de...".
- Te manda ese resumen por Telegram y no publica nada de esa campaña hasta que tocas "Aprobar reglas".
  Si la campaña cambia sus reglas, te lo vuelve a pedir.
- Antes de publicar cada clip comprueba: duración, aviso al inicio del vídeo y del texto, hashtags y
  menciones, red permitida y tarjeta final. Si algo falla, no lo publica y te dice por qué.
- Salta las campañas que piden pruebas manuales (capturas de estadísticas) salvo que pongas
  `permitir_pruebas: true`, y las que no aceptan clips ahora.
- Descarta momentos con música de fondo (Content Rewards te hace responsable de los derechos).

**Clips que no parezcan reciclados** (Instagram y TikTok quitan alcance al contenido sin edición propia)
- Aporte propio en cada clip (para que no cuente como repost): la IA escribe un texto de contexto que se ve los primeros 2 segundos (lo que el espectador no sabe) y 1 a 3 comentarios del editor en los momentos clave (dato, ironía o pregunta al público). La descripción del post también da opinión y termina con una pregunta.
- Formato vertical con cámara arriba y juego abajo, gancho, subtítulos palabra a palabra, zoom corto en
  el momento fuerte y barra de progreso.
- Prioriza las grabaciones de los últimos 3 días: los momentos fuertes los cortan muchos en horas.

**Publicar sin riesgos**
- Cada clip va a una sola cuenta y una sola campaña; nunca repite un tramo.
- 5 clips al día por cuenta desde el primer día (rampa opcional con `RAMPA_CUENTAS_NUEVAS=1`).
- TikTok se publica marcado como contenido de marca.
- Botones en Telegram: "Ya lo envié", recordatorio a los 20 min y enlace de TikTok cuando llega tarde.
- Si un token vence, aparta esa cuenta hasta el día siguiente y te avisa una vez.

## Importante de los términos de Content Rewards

- Una sola cuenta de Content Rewards por persona (puedes conectar varias cuentas de redes a ella).
- Cada post entra en una sola campaña, una vez, y hay que enviarlo en los 30 minutos siguientes.
- Comprar o inflar vistas = expulsión permanente.

## Actualizar

Sube el ZIP nuevo a la raíz del repositorio (Add file > Upload files). Se instala solo y nunca
toca `campanas.yml`, `estado.json` ni tus secretos.
