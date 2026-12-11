import os
import csv
import json
import time
import base64
import logging
import psycopg2
from psycopg2.extras import RealDictCursor
from dotenv import load_dotenv
from openai import OpenAI

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter

load_dotenv()

EN_VERCEL = bool(os.environ.get("VERCEL"))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CARPETA_SALIDAS = "/tmp/salidas" if EN_VERCEL else os.path.join(BASE_DIR, "salidas")
RUTA_LOG = "/tmp/auditoria.log" if EN_VERCEL else os.path.join(BASE_DIR, "auditoria.log")

os.makedirs(CARPETA_SALIDAS, exist_ok=True)

logging.basicConfig(
    filename=RUTA_LOG,
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    encoding="utf-8"
)

client = OpenAI(
    api_key=os.getenv("OPENROUTER_API_KEY"),
    base_url="https://openrouter.ai/api/v1"
)

MODELO_PRINCIPAL = os.getenv("OPENROUTER_MODEL", "openrouter/free")

MODELOS_CANDIDATOS = list(dict.fromkeys([
    MODELO_PRINCIPAL,
    "openrouter/free",
    "qwen/qwen3-next-80b-a3b-instruct:free",
    "nvidia/nemotron-3-nano-30b-a3b:free",
    "openai/gpt-oss-120b:free",
]))

_cache_esquema = {"texto": "", "detalle": [], "expira": 0.0}


def conectar_bd():
    return psycopg2.connect(
        host=os.getenv("DB_HOST"),
        port=int(os.getenv("DB_PORT", 6543)),
        database=os.getenv("DB_NAME"),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD")
    )


def _consultar_bd(consulta: str) -> tuple[bool, list | str]:
    consulta_limpia = consulta.strip().upper()
    palabras_prohibidas = ["DROP", "DELETE", "UPDATE", "INSERT", "ALTER", "TRUNCATE", "GRANT", "REVOKE"]

    if not consulta_limpia.startswith("SELECT"):
        logging.warning(f"Bloqueo de seguridad (no SELECT): {consulta}")
        return False, "Solo se permiten consultas SELECT."

    for palabra in palabras_prohibidas:
        if f" {palabra} " in f" {consulta_limpia} ":
            logging.warning(f"Bloqueo de seguridad (palabra '{palabra}'): {consulta}")
            return False, f"La palabra clave '{palabra}' está prohibida."

    try:
        logging.info(f"Ejecutando SQL: {consulta}")
        conn = conectar_bd()
        cursor = conn.cursor(cursor_factory=RealDictCursor)
        cursor.execute(consulta)
        resultados = cursor.fetchall()
        cursor.close()
        conn.close()

        if not resultados:
            return False, "La consulta no devolvió ningún registro."

        return True, [dict(fila) for fila in resultados]

    except Exception as e:
        logging.error(f"Error SQL: {str(e)} | Consulta: {consulta}")
        return False, f"Error al ejecutar SQL: {str(e)}. Revisa los nombres de tablas/columnas y corrige la consulta."


def obtener_detalle_esquema() -> dict:
    ahora = time.time()
    if _cache_esquema["texto"] and _cache_esquema["detalle"] and ahora < _cache_esquema["expira"]:
        return {"texto": _cache_esquema["texto"], "tablas": _cache_esquema["detalle"]}

    try:
        conn = conectar_bd()
        cursor = conn.cursor()
        cursor.execute("""
            SELECT table_name, column_name, data_type
            FROM information_schema.columns
            WHERE table_schema = 'public'
            ORDER BY table_name, ordinal_position;
        """)
        filas = cursor.fetchall()

        if not filas:
            cursor.close()
            conn.close()
            return {"texto": "No se encontraron tablas en el esquema public.", "tablas": []}

        esquema_texto = {}
        tablas_map = {}

        for tabla, columna, tipo in filas:
            esquema_texto.setdefault(tabla, []).append(f"{columna} ({tipo})")
            if tabla not in tablas_map:
                tablas_map[tabla] = {"nombre": tabla, "filas": 0, "columnas": []}
            tablas_map[tabla]["columnas"].append({"nombre": columna, "tipo": tipo})

        for tabla in tablas_map:
            try:
                cursor.execute(f'SELECT COUNT(*) FROM "{tabla}";')
                tablas_map[tabla]["filas"] = cursor.fetchone()[0]
            except Exception:
                tablas_map[tabla]["filas"] = 0

        cursor.close()
        conn.close()

        texto = "\n".join(f"Tabla '{t}': {', '.join(c)}" for t, c in esquema_texto.items())
        detalle = list(tablas_map.values())

        _cache_esquema["texto"] = texto
        _cache_esquema["detalle"] = detalle
        _cache_esquema["expira"] = ahora + 600
        return {"texto": texto, "tablas": detalle}

    except Exception as e:
        logging.error(f"Error en obtener_detalle_esquema: {str(e)}")
        return {"texto": f"Error al obtener esquema: {str(e)}", "tablas": []}


def obtener_esquema() -> str:
    return obtener_detalle_esquema()["texto"]


def ejecutar_sql(consulta: str) -> str:
    exito, datos = _consultar_bd(consulta)
    if not exito:
        return datos
    return json.dumps(datos, default=str, ensure_ascii=False)


def exportar_csv(consulta: str, nombre_archivo: str, artefactos_turno: list | None = None) -> str:
    exito, datos = _consultar_bd(consulta)
    if not exito:
        return datos

    nombre_limpio = os.path.basename(nombre_archivo).replace(".csv", "")
    nombre_final = f"{nombre_limpio}.csv"
    ruta_salida = os.path.join(CARPETA_SALIDAS, nombre_final)

    try:
        columnas = list(datos[0].keys())
        with open(ruta_salida, mode="w", newline="", encoding="utf-8-sig") as archivo:
            escritor = csv.DictWriter(archivo, fieldnames=columnas)
            escritor.writeheader()
            escritor.writerows(datos)

        with open(ruta_salida, "rb") as f_bin:
            b64_csv = base64.b64encode(f_bin.read()).decode("utf-8")

        if artefactos_turno is not None:
            filas_serializadas = json.loads(json.dumps(datos, default=str, ensure_ascii=False))
            artefactos_turno.append({
                "tipo": "csv",
                "nombre": nombre_final,
                "url": f"data:text/csv;charset=utf-8;base64,{b64_csv}",
                "total_filas": len(datos),
                "columnas": columnas,
                "preview": filas_serializadas[:5],
            })

        resumen_datos = json.dumps(datos[:10], default=str, ensure_ascii=False)
        logging.info(f"CSV exportado correctamente: {ruta_salida} ({len(datos)} filas)")
        return (
            f"Archivo CSV generado exitosamente en '{ruta_salida}' con {len(datos)} registros. "
            f"Primeras filas: {resumen_datos}"
        )

    except Exception as e:
        logging.error(f"Error al escribir CSV: {str(e)}")
        return f"Error al guardar el archivo CSV: {str(e)}"


def generar_grafico(
    consulta: str,
    tipo_grafico: str,
    columna_x: str,
    columna_y: str,
    titulo: str,
    nombre_archivo: str,
    artefactos_turno: list | None = None
) -> str:
    exito, datos = _consultar_bd(consulta)
    if not exito:
        return datos

    if columna_x not in datos[0] or columna_y not in datos[0]:
        return f"Error: Las columnas '{columna_x}' o '{columna_y}' no existen en el resultado. Columnas disponibles: {list(datos[0].keys())}"

    if len(datos) == 1:
        return (
            f"Advertencia: La consulta SQL devolvió solo 1 fila ({datos[0]}). "
            "Si se pidió un ranking, comparación o serie, revisa que hayas incluido GROUP BY y el JOIN correcto."
        )

    nombre_limpio = os.path.basename(nombre_archivo).replace(".png", "")
    nombre_final = f"{nombre_limpio}.png"
    ruta_salida = os.path.join(CARPETA_SALIDAS, nombre_final)

    try:
        valores_x = [str(fila[columna_x]) for fila in datos]
        valores_y = [float(fila[columna_y]) for fila in datos]

        bg_fig = "#171717"
        bg_ax = "#1e1e1e"
        color_principal = "#10a37f"
        texto_primario = "#ececec"
        texto_secundario = "#a3a3a3"
        color_grilla = "#333333"

        fig, ax = plt.subplots(figsize=(10, 5.4), facecolor=bg_fig)
        ax.set_facecolor(bg_ax)

        max_val = max(valores_y) if valores_y else 1
        ax.set_ylim(0, max_val * 1.22)

        def formatear_numero(val, _pos=None):
            if val >= 1_000_000:
                return f"{val / 1_000_000:,.1f}M"
            if val >= 1_000:
                return f"{val / 1_000:,.0f}K"
            return f"{val:,.0f}"

        if tipo_grafico.lower() == "line":
            ax.plot(
                valores_x,
                valores_y,
                marker="o",
                markersize=7,
                linewidth=2.5,
                color=color_principal,
                markerfacecolor="#ffffff",
                markeredgewidth=2
            )
            ax.fill_between(valores_x, valores_y, color=color_principal, alpha=0.14)
            for x, y in zip(valores_x, valores_y):
                ax.annotate(
                    formatear_numero(y),
                    (x, y),
                    textcoords="offset points",
                    xytext=(0, 9),
                    ha="center",
                    fontsize=9,
                    fontweight="bold",
                    color=texto_primario
                )
        else:
            barras = ax.bar(
                valores_x,
                valores_y,
                width=0.52,
                color=color_principal,
                edgecolor="#14b890",
                linewidth=0.8,
                zorder=3
            )
            for barra in barras:
                altura = barra.get_height()
                ax.annotate(
                    formatear_numero(altura),
                    xy=(barra.get_x() + barra.get_width() / 2, altura),
                    xytext=(0, 6),
                    textcoords="offset points",
                    ha="center",
                    va="bottom",
                    fontsize=9,
                    fontweight="bold",
                    color=texto_primario
                )

        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        ax.spines["left"].set_color(color_grilla)
        ax.spines["bottom"].set_color(color_grilla)

        ax.set_title(titulo, fontsize=13.5, fontweight="bold", color=texto_primario, pad=16, loc="left")
        ax.set_xlabel(columna_x.replace("_", " ").capitalize(), fontsize=10, color=texto_secundario, labelpad=10)
        ax.set_ylabel(columna_y.replace("_", " ").capitalize(), fontsize=10, color=texto_secundario, labelpad=10)

        ax.yaxis.set_major_formatter(FuncFormatter(formatear_numero))
        ax.tick_params(axis="x", colors=texto_primario, labelsize=8.5, rotation=28 if len(valores_x) > 4 else 0)
        ax.tick_params(axis="y", colors=texto_secundario, labelsize=9)
        if len(valores_x) > 4:
            plt.setp(ax.get_xticklabels(), ha="right")

        ax.yaxis.grid(True, linestyle="--", linewidth=0.7, color=color_grilla, alpha=0.8, zorder=0)
        ax.set_axisbelow(True)

        plt.tight_layout()
        plt.savefig(ruta_salida, dpi=180, facecolor=fig.get_facecolor())
        plt.close(fig)

        with open(ruta_salida, "rb") as f_img:
            b64_png = base64.b64encode(f_img.read()).decode("utf-8")

        if artefactos_turno is not None:
            artefactos_turno.append({
                "tipo": "grafico",
                "nombre": nombre_final,
                "titulo": titulo,
                "tipo_grafico": tipo_grafico.lower(),
                "columna_x": columna_x,
                "columna_y": columna_y,
                "labels": valores_x,
                "values": valores_y,
                "url": f"data:image/png;base64,{b64_png}",
            })

        resumen_datos = json.dumps(datos[:15], default=str, ensure_ascii=False)
        logging.info(f"Gráfico generado correctamente: {ruta_salida}")
        return (
            f"Gráfico guardado exitosamente en '{ruta_salida}' con {len(datos)} categorías/puntos. "
            f"Datos exactos graficados: {resumen_datos}"
        )

    except Exception as e:
        plt.close("all")
        logging.error(f"Error al generar gráfico: {str(e)}")
        return f"Error al generar el gráfico: {str(e)}"


tools = [
    {
        "type": "function",
        "function": {
            "name": "obtener_esquema",
            "description": "Obtiene la lista de tablas y columnas disponibles en PostgreSQL. Úsala solo si el esquema no está en las instrucciones o hay un error de columna.",
            "parameters": {"type": "object", "properties": {}, "required": []}
        }
    },
    {
        "type": "function",
        "function": {
            "name": "ejecutar_sql",
            "description": "Ejecuta una consulta SQL SELECT y devuelve los resultados en JSON para analizarlos en texto.",
            "parameters": {
                "type": "object",
                "properties": {
                    "consulta": {"type": "string", "description": "Sentencia SQL SELECT válida para PostgreSQL."}
                },
                "required": ["consulta"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "exportar_csv",
            "description": "Ejecuta una consulta SQL SELECT y guarda los resultados en un archivo CSV descargable.",
            "parameters": {
                "type": "object",
                "properties": {
                    "consulta": {"type": "string", "description": "Sentencia SQL SELECT válida para PostgreSQL."},
                    "nombre_archivo": {"type": "string", "description": "Nombre del archivo sin ruta (ej. 'ventas_categoria.csv')."}
                },
                "required": ["consulta", "nombre_archivo"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "generar_grafico",
            "description": "Ejecuta una consulta SQL SELECT y genera una imagen PNG con un gráfico de barras ('bar') o líneas ('line').",
            "parameters": {
                "type": "object",
                "properties": {
                    "consulta": {"type": "string", "description": "Sentencia SQL SELECT válida que devuelva al menos una columna de etiquetas y una numérica."},
                    "tipo_grafico": {"type": "string", "enum": ["bar", "line"], "description": "Tipo de gráfico: 'bar' para barras o 'line' para líneas."},
                    "columna_x": {"type": "string", "description": "Nombre exacto de la columna del SQL para el eje X (etiquetas)."},
                    "columna_y": {"type": "string", "description": "Nombre exacto de la columna numérica del SQL para el eje Y (valores)."},
                    "titulo": {"type": "string", "description": "Título descriptivo para el gráfico."},
                    "nombre_archivo": {"type": "string", "description": "Nombre del archivo PNG sin ruta (ej. 'ingresos_categoria.png')."}
                },
                "required": ["consulta", "tipo_grafico", "columna_x", "columna_y", "titulo", "nombre_archivo"]
            }
        }
    }
]

herramientas_disponibles = {
    "obtener_esquema": obtener_esquema,
    "ejecutar_sql": ejecutar_sql,
    "exportar_csv": exportar_csv,
    "generar_grafico": generar_grafico
}


def iniciar_historial() -> list:
    esquema_actual = obtener_esquema()
    return [
        {
            "role": "system",
            "content": (
                "Eres un analista de datos experto en PostgreSQL. Tienes herramientas para ejecutar SQL SELECT, "
                "exportar CSV y generar gráficos PNG.\n\n"
                f"ESQUEMA ACTUAL DE LA BASE DE DATOS:\n{esquema_actual}\n\n"
                "REGLAS ESTRICTAS:\n"
                "1. Ya conoces el esquema arriba; NO llames a 'obtener_esquema' a menos que ocurra un error de columna.\n"
                "2. Cuando calcules totales por producto o categoría, usa siempre JOIN explícito (ej. ventas v JOIN productos p ON v.producto_id = p.id) y GROUP BY por el id y nombre correspondientes.\n"
                "3. Resuelve la pregunta con la MENOR cantidad de consultas SQL posible.\n"
                "4. EN CUANTO recibas los datos exitosos de 'ejecutar_sql', 'exportar_csv' o 'generar_grafico', "
                "DETENTE y redacta inmediatamente la respuesta final en español incluyendo los datos reales obtenidos."
            )
        }
    ]


def podar_historial(mensajes: list, max_mensajes: int = 12) -> list:
    if len(mensajes) <= max_mensajes + 1:
        return mensajes

    sistema = [mensajes[0]]
    recientes = mensajes[-max_mensajes:]

    while recientes and (
        (isinstance(recientes[0], dict) and recientes[0].get("role") == "tool")
        or (not isinstance(recientes[0], dict) and getattr(recientes[0], "tool_calls", None))
    ):
        recientes.pop(0)

    return sistema + recientes


def llamar_llm_con_respaldo(mensajes: list):
    ultimo_error = None
    errores_reintentables = ("429", "503", "502", "404", "400", "Provider", "unavailable", "rate")

    for intento, modelo_actual in enumerate(MODELOS_CANDIDATOS):
        try:
            kwargs = {
                "model": modelo_actual,
                "messages": mensajes,
                "tools": tools,
                "temperature": 0.1,
            }
            if intento == 0:
                kwargs["extra_body"] = {
                    "models": MODELOS_CANDIDATOS,
                    "provider": {"require_parameters": True},
                }

            return client.chat.completions.create(**kwargs)

        except Exception as e:
            ultimo_error = e
            mensaje_error = str(e)
            logging.warning(f"Fallo con {modelo_actual} (intento {intento + 1}): {mensaje_error}")
            if any(codigo in mensaje_error for codigo in errores_reintentables):
                time.sleep(0.8 * (intento + 1))
                continue
            raise e
    raise ultimo_error


def ejecutar_agente(pregunta_usuario: str, mensajes: list, max_pasos: int = 5) -> dict:
    inicio = time.time()
    logging.info(f"Nueva pregunta recibida: {pregunta_usuario}")

    mensajes.append({"role": "user", "content": pregunta_usuario})
    mensajes[:] = podar_historial(mensajes)

    traza_pasos = []
    artefactos_turno = []
    consultas_vistas = set()
    paso = 1

    while paso <= max_pasos:
        mensaje_ia = llamar_llm_con_respaldo(mensajes).choices[0].message
        mensajes.append(mensaje_ia)

        if not mensaje_ia.tool_calls:
            duracion = round(time.time() - inicio, 2)
            logging.info(f"Respuesta completada en {duracion}s ({paso - 1} herramientas usadas)")
            return {
                "respuesta": mensaje_ia.content,
                "pasos": traza_pasos,
                "artefactos": artefactos_turno,
                "tiempo_segundos": duracion
            }

        for tool_call in mensaje_ia.tool_calls:
            nombre_funcion = tool_call.function.name
            argumentos = json.loads(tool_call.function.arguments)
            firma = f"{nombre_funcion}:{json.dumps(argumentos, sort_keys=True)}"

            if firma in consultas_vistas:
                resultado_funcion = "Ya ejecutaste exactamente esta llamada y tienes los resultados en el historial. No hagas más llamadas y responde al usuario ahora mismo."
            else:
                consultas_vistas.add(firma)
                funcion = herramientas_disponibles[nombre_funcion]
                if nombre_funcion in ("exportar_csv", "generar_grafico"):
                    resultado_funcion = funcion(**argumentos, artefactos_turno=artefactos_turno)
                else:
                    resultado_funcion = funcion(**argumentos)

            traza_pasos.append({
                "paso": paso,
                "herramienta": nombre_funcion,
                "argumentos": argumentos,
                "resumen_resultado": resultado_funcion[:150]
            })
            paso += 1

            mensajes.append({
                "role": "tool",
                "tool_call_id": tool_call.id,
                "name": nombre_funcion,
                "content": resultado_funcion
            })

    duracion = round(time.time() - inicio, 2)
    logging.warning(f"Límite de {max_pasos} pasos alcanzado para: {pregunta_usuario}")
    return {
        "respuesta": f"No pude completar el análisis dentro del límite de {max_pasos} pasos operativos.",
        "pasos": traza_pasos,
        "artefactos": artefactos_turno,
        "tiempo_segundos": duracion
    }