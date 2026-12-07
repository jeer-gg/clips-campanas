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
| `publicar.py` | Instagram (tu app de Meta), TikTok (Zernio) y Telegram |
| `campanas.py` | Busca campañas buenas y lee las reglas de las tuyas (Apify) |
| `campanas.yml` | **Tus campañas.** Lo único que editas a mano |
| `estado.json` | Memoria del bot (la crea y guarda él solo) |

## Puesta en marcha (en este orden)

1. **Telegram:** crea un bot NUEVO solo para este proyecto con @BotFather. No reutilices el de
   explicativos-bot: los dos leerían los mismos botones y se los robarían.
2. **Secretos** (Settings > Secrets and variables > Actions > Secrets): ver tabla.
3. **Actions > Bot de clips > Run workflow > `diagnostico`:** te llega a Telegram qué conexión
   funciona y cuál no.
4. **Une el bot a una campaña:** pega su enlace en `campanas.yml`.
5. **Run workflow > `prueba`:** te manda 1 o 2 clips a Telegram sin publicar nada.
6. Cuando te gusten: variable `ACTIVAR_PUBLICACION` = `1`. Desde ahí trabaja solo.

## Secretos

| Secreto | De dónde sale |
|---|---|
| `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID` | El bot nuevo de Telegram y tu chat |
| `GEMINI_API_KEY` | La misma de tus otros bots (admite varias separadas por coma) |
| `ZERNIO_API_KEY` | zernio.com > Dashboard > API keys (con tus 2 TikTok conectados) |
| `IG_CUENTAS` | Lista JSON de tus cuentas de Instagram (ver abajo) |
| `APIFY_TOKEN` | apify.com > Settings > API & Integrations (cuenta gratis) |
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
| `ACTIVAR_PUBLICACION` | `0` | `0` = no publica nada (solo busca campañas). `1` = trabaja |
| `MODO_PUBLICACION` | `auto` | `auto` publica solo. `boton` te manda el clip y se publica cuando tocas "Publicar ahora" |
| `HORA_INICIO`, `HORA_FIN` | `10`, `22` | Horario de publicación (hora de RD) |
| `INTERVALO_HORAS` | `3` | Horas entre turnos (más 0-40 min al azar) |
| `MAX_DIA_CUENTA` | `3` | Clips al día por cuenta |
| `CLIPS_POR_TURNO` | `6` | Tope de clips por turno |
| `WHISPER_MODELO` | `small` | `base` es más rápido, `medium` más preciso |
| `TIKTOK_CONTENIDO_COMERCIAL` | `none` | Etiqueta de contenido de marca en TikTok, con el valor que use Zernio |

## Lo que hace solo

- Cada día a partir de las 9:00: te manda las 5 mejores campañas nuevas para clips de streams.
- Lee las reglas y el material de cada campaña tuya, y se las pasa a la IA.
- Cada clip va a una sola cuenta; nunca repite un tramo ni publica en una red que la campaña no acepte.
- Pone el aviso (`#ad` por defecto) al inicio del clip y del texto.
- Descarta tramos a oscuras o quietos (menús, pausas) y momentos que la IA ya rechazó.
- Si una grabación falla (de suscriptores, borrada), prueba la siguiente.
- Botones en Telegram: "Ya lo envié", recordatorio a los 20 min y enlace de TikTok cuando llega tarde.
- Si un token vence, aparta esa cuenta hasta el día siguiente y te avisa una vez.
- Resumen al final del día.
- Si falla un turno, te avisa por Telegram con el enlace al error.

## Actualizar

Sube el ZIP nuevo a la raíz del repositorio (Add file > Upload files). Se instala solo y nunca
toca `campanas.yml`, `estado.json` ni tus secretos.
