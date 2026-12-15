"""
Bot de Discord que muestra el clima (texto y voz) usando la API de wttr.in

Requisitos:
    pip install discord.py requests ffmpeg-python PyNaCl pydub gTTS edge-tts python-dotenv

    Además necesitás el PROGRAMA ffmpeg instalado en tu PC y agregado al PATH
    (los paquetes de pip no lo incluyen). Verificalo con:  ffmpeg -version

Comandos en Discord:
    !ciudad [ciudad]  -> guarda tu ciudad (sin argumento muestra la guardada, "borrar" la elimina)
    !clima [ciudad]   -> muestra el clima en un mensaje de texto (usa tu ciudad guardada si no indicás una)
    !voz [ciudad]     -> entra a tu canal de voz y te dice el clima hablando (igual que !clima)
    !salir            -> el bot se desconecta del canal de voz
    !start            -> mensaje de bienvenida
    !facto es|en      -> te dice un dato curioso en español (es) o inglés (en)
    !espacio [es|en]  -> la foto astronómica del día de la NASA
    !vozgenero [femenina|masculina] -> elegís la voz con la que habla el bot
    !alerta [HH:MM|off] -> alerta diaria: te manda el clima por mensaje privado a esa hora
                           (sin argumento muestra tu alerta; usa tu ciudad guardada)
"""

import asyncio
import json
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone

import discord
import requests
from discord.ext import commands, tasks
from gtts import gTTS

# edge-tts da voces masculinas y femeninas; si no está instalado se usa gTTS
try:
    import edge_tts
except ImportError:
    edge_tts = None


RUTA_ENV = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
try:
    from dotenv import load_dotenv

    load_dotenv(RUTA_ENV, encoding="utf-8-sig")
except ImportError:
    print("⚠️ Falta instalar python-dotenv: pip install python-dotenv")

# ---------------------------------------------------------------------------
# Configuración
# ---------------------------------------------------------------------------
TOKEN = os.getenv("DISCORD_TOKEN")
# Archivo donde se guarda la ciudad de cada usuario (junto a este script)
ARCHIVO_CIUDADES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ciudades.json")
ARCHIVO_VOCES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "voces.json")
# Archivo con la hora de la alerta diaria de cada usuario ({id_usuario: "HH:MM"})
ARCHIVO_ALERTAS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "alertas.json")
# Argentina no usa horario de verano, así que alcanza con UTC-3 fijo
ZONA_ARGENTINA = timezone(timedelta(hours=-3))
URL_NASA = "https://api.nasa.gov/planetary/apod"
NASA_API_KEY = os.getenv("NASA_API_KEY", "DEMO_KEY")
VOCES = {"femenina": "es-AR-ElenaNeural", "masculina": "es-AR-TomasNeural"}
VOZ_POR_DEFECTO = "femenina"
LIMITE_TRADUCTOR = 450  # MyMemory acepta ~500 caracteres por consulta
URL_API = "https://wttr.in/{ciudad}?format=j1&lang=es"
URL_DATO_CURIOSO = "https://uselessfacts.jsph.pl/random.json?language=en"
URL_TRADUCTOR = "https://api.mymemory.translated.net/get"  # gratis, sin registro

intents = discord.Intents.default()
intents.message_content = True  # necesario para leer comandos con prefijo
bot = commands.Bot(command_prefix="!", intents=intents)


# ---------------------------------------------------------------------------
# Ciudades guardadas por usuario
# ---------------------------------------------------------------------------
MENSAJE_SIN_CIUDAD = (
    "📍 Todavía no sé en qué ciudad estás. Guardala con `!ciudad Rosario` "
    "o consultá una puntual con `!clima Rosario`."
)


def leer_json(ruta: str) -> dict:
    """Lee un archivo JSON; si no existe o está dañado devuelve un dict vacío."""
    try:
        with open(ruta, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def escribir_json(ruta: str, datos: dict) -> None:
    """Escribe un dict en un archivo JSON."""
    with open(ruta, "w", encoding="utf-8") as f:
        json.dump(datos, f, ensure_ascii=False, indent=2)


def cargar_ciudades() -> dict:
    """Ciudades guardadas ({id_usuario: ciudad})."""
    return leer_json(ARCHIVO_CIUDADES)


def guardar_ciudades(ciudades: dict) -> None:
    escribir_json(ARCHIVO_CIUDADES, ciudades)


def obtener_genero_voz(ctx: commands.Context) -> str:
    """Voz elegida por el usuario ("femenina" o "masculina")."""
    return leer_json(ARCHIVO_VOCES).get(str(ctx.author.id), VOZ_POR_DEFECTO)


def resolver_ciudad(ctx: commands.Context, ciudad: str | None) -> str | None:
    """Devuelve la ciudad pedida; si no se indicó ninguna, la guardada del usuario."""
    if ciudad:
        return ciudad
    return cargar_ciudades().get(str(ctx.author.id))


# ---------------------------------------------------------------------------
# Clima: consulta y extracción de datos
# ---------------------------------------------------------------------------
def consultar_api(ciudad: str) -> dict | None:
    """Consulta wttr.in (función bloqueante, se ejecuta en un hilo aparte)."""
    respuesta = requests.get(URL_API.format(ciudad=ciudad), timeout=10)
    if respuesta.status_code != 200:
        return None
    return respuesta.json()


async def obtener_clima(ciudad: str) -> dict | None:
    """Versión asíncrona: evita que el bot se congele mientras espera la API."""
    return await asyncio.to_thread(consultar_api, ciudad)


def consultar_dato_curioso() -> str | None:
    """Pide un dato curioso a la API y devuelve su texto (función bloqueante)."""
    respuesta = requests.get(URL_DATO_CURIOSO, timeout=10)
    if respuesta.status_code != 200:
        return None
    return respuesta.json()["text"]  # la API responde con un JSON que incluye "text"


async def obtener_dato_curioso() -> str | None:
    """Versión asíncrona: evita que el bot se congele mientras espera la API."""
    return await asyncio.to_thread(consultar_dato_curioso)


def dividir_texto(texto: str, limite: int = LIMITE_TRADUCTOR) -> list[str]:
    """Parte un texto en trozos de hasta `limite` caracteres, cortando por oraciones."""
    trozos, actual = [], ""
    for oracion in re.split(r"(?<=[.!?])\s+", texto.strip()):
        while len(oracion) > limite:  # oración gigante: corte duro
            if actual:
                trozos.append(actual)
                actual = ""
            trozos.append(oracion[:limite])
            oracion = oracion[limite:]
        if actual and len(actual) + 1 + len(oracion) > limite:
            trozos.append(actual)
            actual = oracion
        else:
            actual = f"{actual} {oracion}".strip()
    if actual:
        trozos.append(actual)
    return trozos


def acortar_texto(texto: str, limite: int = 800) -> str:
    """Recorta un texto largo en el final de una oración."""
    if len(texto) <= limite:
        return texto
    corte = texto[:limite]
    ultimo = max(corte.rfind(". "), corte.rfind("! "), corte.rfind("? "))
    return corte[: ultimo + 1] if ultimo > 0 else corte


def traducir_al_espanol(texto: str) -> str | None:
    """Traduce de inglés a español con MyMemory, en trozos (función bloqueante)."""
    traducidos = []
    for trozo in dividir_texto(texto):
        parametros = {"q": trozo, "langpair": "en|es"}
        respuesta = requests.get(URL_TRADUCTOR, params=parametros, timeout=10)
        if respuesta.status_code != 200:
            return None
        traducidos.append(respuesta.json()["responseData"]["translatedText"])
    return " ".join(traducidos)


def consultar_apod() -> dict | None:
    """Foto astronómica del día de la NASA (función bloqueante)."""
    respuesta = requests.get(URL_NASA, params={"api_key": NASA_API_KEY}, timeout=15)
    if respuesta.status_code != 200:
        return None
    return respuesta.json()


async def obtener_apod() -> dict | None:
    return await asyncio.to_thread(consultar_apod)


async def traducir_texto(texto: str) -> str | None:
    """Versión asíncrona de la traducción."""
    return await asyncio.to_thread(traducir_al_espanol, texto)


def extraer_datos(datos: dict) -> dict:
    """Se queda solo con la información más importante del JSON."""
    actual = datos["current_condition"][0]
    hoy = datos["weather"][0]
    astro = hoy["astronomy"][0]

    # Probabilidad máxima de lluvia entre todos los tramos horarios del día
    prob_lluvia = max(int(h["chanceofrain"]) for h in hoy["hourly"])

    return {
        "ciudad": datos["nearest_area"][0]["areaName"][0]["value"],
        "descripcion": actual["lang_es"][0]["value"],
        "temperatura": actual["temp_C"],
        "sensacion": actual["FeelsLikeC"],
        "humedad": actual["humidity"],
        "viento_kmh": actual["windspeedKmph"],
        "viento_dir": actual["winddir16Point"],
        "uv": actual["uvIndex"],
        "minima": hoy["mintempC"],
        "maxima": hoy["maxtempC"],
        "prob_lluvia": prob_lluvia,
        "amanecer": astro["sunrise"],
        "atardecer": astro["sunset"],
    }


# ---------------------------------------------------------------------------
# Presentación: mensaje de texto y texto para la voz
# ---------------------------------------------------------------------------
def crear_embed(d: dict) -> discord.Embed:
    """Arma un mensaje bonito (embed) con los datos del clima."""
    embed = discord.Embed(
        title=f"🌤️ Clima en {d['ciudad']}",
        description=f"**{d['descripcion']}**",
        color=discord.Color.blue(),
    )
    embed.add_field(
        name="🌡️ Temperatura",
        value=f"{d['temperatura']}°C (sensación {d['sensacion']}°C)",
        inline=False,
    )
    embed.add_field(name="⬇️ Mínima", value=f"{d['minima']}°C", inline=True)
    embed.add_field(name="⬆️ Máxima", value=f"{d['maxima']}°C", inline=True)
    embed.add_field(name="💧 Humedad", value=f"{d['humedad']}%", inline=True)
    embed.add_field(
        name="💨 Viento", value=f"{d['viento_kmh']} km/h ({d['viento_dir']})", inline=True
    )
    embed.add_field(name="☔ Prob. de lluvia", value=f"{d['prob_lluvia']}%", inline=True)
    embed.add_field(name="☀️ Índice UV", value=d["uv"], inline=True)
    embed.add_field(
        name="🌅 Sol", value=f"Amanece {d['amanecer']} · Atardece {d['atardecer']}", inline=False
    )
    embed.set_footer(text="Datos: wttr.in")
    return embed


def crear_texto_para_voz(d: dict) -> str:
    """Frase en español natural para que el bot la diga en voz alta."""
    return (
        f"Clima en {d['ciudad']}. "
        f"Está {d['descripcion'].lower()}, con {d['temperatura']} grados "
        f"y una sensación térmica de {d['sensacion']}. "
        f"La mínima de hoy es de {d['minima']} grados y la máxima de {d['maxima']}. "
        f"La humedad es del {d['humedad']} por ciento. "
        f"El viento sopla a {d['viento_kmh']} kilómetros por hora. "
        f"La probabilidad de lluvia es del {d['prob_lluvia']} por ciento."
    )


# ---------------------------------------------------------------------------
# Voz: generar audio y reproducirlo en el canal
# ---------------------------------------------------------------------------
async def generar_audio(texto: str, ruta: str, genero: str) -> None:
    """Genera el mp3 con la voz elegida (edge-tts); si falla, usa Google TTS."""
    if edge_tts is not None:
        try:
            await edge_tts.Communicate(texto, VOCES[genero]).save(ruta)
            return
        except Exception as error:
            print(f"edge-tts falló, uso gTTS: {error}")
    await asyncio.to_thread(lambda: gTTS(text=texto, lang="es", tld="com.ar").save(ruta))


async def hablar_en_canal(ctx: commands.Context, texto: str) -> None:
    """Entra al canal de voz del usuario, reproduce el texto y se desconecta."""
    if ctx.author.voice is None:
        await ctx.send("🔇 Primero tenés que entrar a un canal de voz.")
        return

    canal = ctx.author.voice.channel

    # Conectarse al canal (o moverse si ya está en otro)
    voz = ctx.voice_client
    if voz is None:
        voz = await canal.connect()
    elif voz.channel != canal:
        await voz.move_to(canal)

    # Generar el audio en un archivo temporal
    archivo = tempfile.NamedTemporaryFile(suffix=".mp3", delete=False)
    archivo.close()

    try:
        await generar_audio(texto, archivo.name, obtener_genero_voz(ctx))

        if voz.is_playing():
            voz.stop()
        voz.play(discord.FFmpegPCMAudio(archivo.name))

        # Esperar a que termine de hablar
        while voz.is_playing():
            await asyncio.sleep(0.5)
    finally:
        os.remove(archivo.name)  # borrar el audio temporal
        if voz.is_connected():
            await voz.disconnect()


# ---------------------------------------------------------------------------
# Alerta diaria de clima
# ---------------------------------------------------------------------------
PATRON_HORA = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def crear_consejo(d: dict) -> str:
    """Elige un consejo corto según el clima del día."""
    consejos = []
    if d["prob_lluvia"] >= 50:
        consejos.append("☔ Llevá paraguas, hay buenas chances de lluvia.")
    if int(d["maxima"]) >= 30:
        consejos.append("🥵 Va a hacer calor: tomá agua y evitá el sol del mediodía.")
    if int(d["minima"]) <= 8:
        consejos.append("🧥 Hace frío: abrigate bien.")
    if int(d["uv"]) >= 6:
        consejos.append("🧴 Índice UV alto: usá protector solar.")
    return "\n".join(consejos) or "😄 Se viene un día tranquilo, ¡aprovechalo!"


def crear_embed_alerta(d: dict) -> discord.Embed:
    """Embed del clima con título de saludo y un consejo del día."""
    embed = crear_embed(d)
    embed.title = f"☀️ ¡Buen día! Así viene el clima en {d['ciudad']}"
    embed.add_field(name="💡 Consejo del día", value=crear_consejo(d), inline=False)
    return embed


@tasks.loop(minutes=1)
async def alerta_diaria():
    """Cada minuto revisa si a alguien le toca su alerta y se la manda por privado."""
    ahora = datetime.now(ZONA_ARGENTINA)
    hora_actual = ahora.strftime("%H:%M")
    alertas = leer_json(ARCHIVO_ALERTAS)
    ciudades = cargar_ciudades()
    cache_clima: dict[str, dict | None] = {}  # evita consultar dos veces la misma ciudad

    for id_usuario, hora in alertas.items():
        if hora != hora_actual:
            continue
        ciudad_usuario = ciudades.get(id_usuario)
        if ciudad_usuario is None:
            continue
        try:
            if ciudad_usuario not in cache_clima:
                cache_clima[ciudad_usuario] = await obtener_clima(ciudad_usuario)
            datos = cache_clima[ciudad_usuario]
            if datos is None:
                continue
            usuario = await bot.fetch_user(int(id_usuario))
            await usuario.send(embed=crear_embed_alerta(extraer_datos(datos)))
        except discord.Forbidden:
            print(f"No pude mandarle un mensaje privado a {id_usuario} (los tiene cerrados).")
        except Exception as error:
            print(f"Error en la alerta diaria de {id_usuario}: {error}")


@alerta_diaria.before_loop
async def esperar_bot_listo():
    await bot.wait_until_ready()


# ---------------------------------------------------------------------------
# Eventos y comandos del bot
# ---------------------------------------------------------------------------
@bot.event
async def on_ready():
    print(f"Bot conectado como {bot.user}")
    if not alerta_diaria.is_running():  # on_ready puede ejecutarse más de una vez
        alerta_diaria.start()


@bot.command(name="clima")
async def clima(ctx: commands.Context, *, ciudad: str | None = None):
    """Muestra el clima en texto. Ejemplos: !clima  |  !clima Rosario"""
    ciudad = resolver_ciudad(ctx, ciudad)
    if ciudad is None:
        await ctx.send(MENSAJE_SIN_CIUDAD)
        return

    async with ctx.typing():
        try:
            datos = await obtener_clima(ciudad)
            if datos is None:
                await ctx.send("❌ No pude obtener el clima. Probá de nuevo más tarde.")
                return
            await ctx.send(embed=crear_embed(extraer_datos(datos)))
        except Exception as error:
            print(f"Error al consultar el clima: {error}")
            await ctx.send("❌ Ocurrió un error al consultar el clima.")


@bot.command(name="voz")
async def voz(ctx: commands.Context, *, ciudad: str | None = None):
    """Dice el clima en voz alta en tu canal de voz. Ejemplos: !voz  |  !voz Rosario"""
    if ctx.author.voice is None:
        await ctx.send("🔇 Primero tenés que entrar a un canal de voz.")
        return

    ciudad = resolver_ciudad(ctx, ciudad)
    if ciudad is None:
        await ctx.send(MENSAJE_SIN_CIUDAD)
        return

    try:
        datos = await obtener_clima(ciudad)
        if datos is None:
            await ctx.send("❌ No pude obtener el clima. Probá de nuevo más tarde.")
            return

        info = extraer_datos(datos)
        await ctx.send(embed=crear_embed(info))  # también lo muestra en texto
        await hablar_en_canal(ctx, crear_texto_para_voz(info))

    except Exception as error:
        print(f"Error en el comando de voz: {error}")
        await ctx.send("❌ Ocurrió un error al reproducir el clima en voz.")


@bot.command(name="ciudad")
async def ciudad(ctx: commands.Context, *, nombre: str | None = None):
    """Guarda tu ciudad. Ejemplos: !ciudad Rosario  |  !ciudad  |  !ciudad borrar"""
    ciudades = cargar_ciudades()
    id_usuario = str(ctx.author.id)

    # Sin argumento: mostrar la ciudad guardada
    if nombre is None:
        guardada = ciudades.get(id_usuario)
        if guardada:
            await ctx.send(f"📍 Tu ciudad guardada es **{guardada}**. Cambiala con `!ciudad <ciudad>`.")
        else:
            await ctx.send(MENSAJE_SIN_CIUDAD)
        return

    # Borrar la ciudad guardada
    if nombre.lower() == "borrar":
        if ciudades.pop(id_usuario, None) is not None:
            guardar_ciudades(ciudades)
            await ctx.send("🗑️ Borré tu ciudad guardada.")
        else:
            await ctx.send("No tenías ninguna ciudad guardada.")
        return

    # Guardar una ciudad nueva (se comprueba antes que exista en la API)
    async with ctx.typing():
        try:
            datos = await obtener_clima(nombre)
            if datos is None:
                await ctx.send("❌ No encontré esa ciudad. Revisá cómo está escrita.")
                return
            nombre_oficial = datos["nearest_area"][0]["areaName"][0]["value"]
        except Exception as error:
            print(f"Error al validar la ciudad: {error}")
            await ctx.send("❌ Ocurrió un error al validar la ciudad.")
            return

    ciudades[id_usuario] = nombre
    guardar_ciudades(ciudades)
    await ctx.send(f"✅ Listo, guardé tu ciudad: **{nombre_oficial}**. Ahora `!clima` y `!voz` la usan solos.")


@bot.command(name="vozgenero")
async def vozgenero(ctx: commands.Context, tipo: str | None = None):
    """Elegí la voz del bot. Ejemplos: !vozgenero masculina  |  !vozgenero femenina"""
    equivalencias = {
        "femenina": "femenina", "mujer": "femenina", "f": "femenina",
        "masculina": "masculina", "hombre": "masculina", "m": "masculina",
    }
    actual = obtener_genero_voz(ctx)

    if tipo is None:
        await ctx.send(f"🎙️ Tu voz actual es **{actual}**. Cambiala con `!vozgenero masculina` o `!vozgenero femenina`.")
        return

    genero = equivalencias.get(tipo.lower())
    if genero is None:
        await ctx.send("Usá `!vozgenero femenina` o `!vozgenero masculina`.")
        return

    voces = leer_json(ARCHIVO_VOCES)
    voces[str(ctx.author.id)] = genero
    escribir_json(ARCHIVO_VOCES, voces)

    aviso = "" if edge_tts else "\n⚠️ Falta instalar `edge-tts` (`pip install edge-tts`); mientras tanto uso la voz estándar."
    await ctx.send(f"✅ Listo, ahora `!voz` te habla con voz **{genero}**.{aviso}")


@bot.command(name="alerta")
async def alerta(ctx: commands.Context, hora: str | None = None):
    """Alerta diaria del clima por privado. Ejemplos: !alerta 08:00  |  !alerta  |  !alerta off"""
    alertas = leer_json(ARCHIVO_ALERTAS)
    id_usuario = str(ctx.author.id)

    # Sin argumento: mostrar la alerta actual
    if hora is None:
        actual = alertas.get(id_usuario)
        if actual:
            await ctx.send(f"⏰ Tu alerta diaria es a las **{actual}**. Cambiala con `!alerta HH:MM` o apagala con `!alerta off`.")
        else:
            await ctx.send("No tenés ninguna alerta. Activala con `!alerta 08:00` (hora de Argentina).")
        return

    # Apagar la alerta
    if hora.lower() in ("off", "borrar"):
        if alertas.pop(id_usuario, None) is not None:
            escribir_json(ARCHIVO_ALERTAS, alertas)
            await ctx.send("🔕 Listo, apagué tu alerta diaria.")
        else:
            await ctx.send("No tenías ninguna alerta activada.")
        return

    # Activar o cambiar la alerta
    if cargar_ciudades().get(id_usuario) is None:
        await ctx.send(MENSAJE_SIN_CIUDAD)
        return

    coincidencia = PATRON_HORA.match(hora)
    if coincidencia is None:
        await ctx.send("Escribí la hora así: `!alerta 08:00` (formato 24 horas).")
        return

    hora_normalizada = f"{int(coincidencia.group(1)):02d}:{coincidencia.group(2)}"
    alertas[id_usuario] = hora_normalizada
    escribir_json(ARCHIVO_ALERTAS, alertas)
    await ctx.send(
        f"✅ Listo, todos los días a las **{hora_normalizada}** te mando el clima por mensaje privado. "
        "Asegurate de tener los mensajes privados abiertos para este servidor."
    )


@bot.command(name="espacio")
async def espacio(ctx: commands.Context, idioma: str = "es"):
    """Foto astronómica del día (NASA). Ejemplos: !espacio  |  !espacio en"""
    idioma = idioma.lower()
    if idioma not in ("es", "en"):
        await ctx.send("Usá `!espacio es` (español) o `!espacio en` (inglés).")
        return

    async with ctx.typing():
        try:
            apod = await obtener_apod()  # la NASA responde en inglés
            if apod is None:
                await ctx.send("❌ No pude consultar a la NASA ahora. Probá de nuevo más tarde.")
                return

            titulo = apod.get("title", "Foto astronómica del día")
            explicacion = acortar_texto(apod.get("explanation", ""))

            if idioma == "es":
                titulo = await traducir_texto(titulo) or titulo
                explicacion = await traducir_texto(explicacion) or explicacion

            embed = discord.Embed(
                title=f"🚀 {titulo}",
                description=explicacion,
                color=discord.Color.dark_purple(),
            )
            if apod.get("media_type") == "image":
                embed.set_image(url=apod.get("url"))
            else:  # a veces el contenido del día es un video
                embed.add_field(name="🎬 Video", value=apod.get("url", "—"), inline=False)
            embed.set_footer(text=f"NASA APOD · {apod.get('date', '')}")
            await ctx.send(embed=embed)

        except Exception as error:
            print(f"Error al consultar la NASA: {error}")
            await ctx.send("❌ Ocurrió un error al consultar la foto del espacio.")


@bot.command(name="start")
async def start(ctx: commands.Context):
    """Mensaje de bienvenida. Ejemplo: !start"""
    await ctx.send(
        f"👋 ¡Bienvenido/a, {ctx.author.display_name}!\n"
        "Soy un bot del clima. Guardá tu ciudad con `!ciudad Rosario` y después probá "
        "`!clima` para ver el tiempo en texto, "
        "`!voz` para que te lo diga en un canal de voz, "
        "`!facto es` / `!facto en` para un dato curioso, `!espacio` para la foto astronómica del día "
        "`!vozgenero` para elegir una voz masculina o femenina "
        "o `!alerta 08:00` para recibir el clima todas las mañanas."
    )


@bot.command(name="facto")
async def facto(ctx: commands.Context, idioma: str = "es"):
    """Dato curioso en español o inglés. Ejemplos: !facto es  |  !facto en"""
    idioma = idioma.lower()
    if idioma not in ("es", "en"):
        await ctx.send("Usá `!facto es` (español) o `!facto en` (inglés).")
        return

    async with ctx.typing():
        try:
            dato = await obtener_dato_curioso()
            if not dato:
                await ctx.send("❌ No pude obtener un dato curioso ahora. Probá de nuevo.")
                return

            if idioma == "es":
                traduccion = await traducir_texto(dato)
                if traduccion:
                    dato = traduccion
                else:  # si falla el traductor, se envía el original en inglés
                    dato += "\n*(No pude traducirlo, te lo dejo en inglés.)*"

            await ctx.send(f"💡 **Dato curioso:** {dato}")

        except Exception as error:
            print(f"Error al obtener el dato curioso: {error}")
            await ctx.send("❌ Ocurrió un error al obtener el dato curioso.")


@bot.command(name="salir")
async def salir(ctx: commands.Context):
    """Desconecta al bot del canal de voz."""
    if ctx.voice_client:
        await ctx.voice_client.disconnect()
        await ctx.send("👋 Me desconecté del canal de voz.")
    else:
        await ctx.send("No estoy en ningún canal de voz.")


# ---------------------------------------------------------------------------
# Inicio
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit(
            "Falta DISCORD_TOKEN.\n"
            f"Busqué el archivo en: {RUTA_ENV}\n"
            f"¿Existe? {os.path.exists(RUTA_ENV)}"
        )
    bot.run("MTU0MDc0NDQ5OTc0NjA0NjEwNA.GQ3CFt.4nk8e6CudqUbZW94OkmwcfbE4uqvY-SHnvudEk")
