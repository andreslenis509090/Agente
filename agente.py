import os
import csv
import json
import time
import logging
import psycopg2
from psycopg2.extras import RealDictCursor
from dotenv import load_dotenv
from openai import OpenAI

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

load_dotenv()

os.makedirs("salidas", exist_ok=True)

logging.basicConfig(
    filename="auditoria.log",
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    encoding="utf-8"
)

client = OpenAI(
    api_key=os.getenv("OPENROUTER_API_KEY"),
    base_url="https://openrouter.ai/api/v1"
)

MODELO = "openrouter/free"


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
        return False, "Error de seguridad: Solo se permiten consultas SELECT."

    for palabra in palabras_prohibidas:
        if f" {palabra} " in f" {consulta_limpia} ":
            logging.warning(f"Bloqueo de seguridad (palabra '{palabra}'): {consulta}")
            return False, f"Error de seguridad: La palabra clave '{palabra}' está prohibida."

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


def obtener_esquema() -> str:
    try:
        conn = conectar_bd()
        cursor = conn.cursor()
        query = """
        SELECT table_name, column_name, data_type
        FROM information_schema.columns
        WHERE table_schema = 'public'
        ORDER BY table_name, ordinal_position;
        """
        cursor.execute(query)
        filas = cursor.fetchall()
        cursor.close()
        conn.close()

        if not filas:
            return "No se encontraron tablas en el esquema public."

        esquema = {}
        for tabla, columna, tipo in filas:
            esquema.setdefault(tabla, []).append(f"{columna} ({tipo})")

        return "\n".join(f"Tabla '{t}': {', '.join(c)}" for t, c in esquema.items())

    except Exception as e:
        logging.error(f"Error en obtener_esquema: {str(e)}")
        return f"Error al obtener esquema: {str(e)}"


def ejecutar_sql(consulta: str) -> str:
    exito, datos = _consultar_bd(consulta)
    if not exito:
        return datos
    return json.dumps(datos, default=str, ensure_ascii=False)


def exportar_csv(consulta: str, nombre_archivo: str) -> str:
    exito, datos = _consultar_bd(consulta)
    if not exito:
        return datos

    nombre_limpio = os.path.basename(nombre_archivo).replace(".csv", "")
    ruta_salida = os.path.join("salidas", f"{nombre_limpio}.csv")

    try:
        columnas = list(datos[0].keys())
        with open(ruta_salida, mode="w", newline="", encoding="utf-8-sig") as archivo:
            escritor = csv.DictWriter(archivo, fieldnames=columnas)
            escritor.writeheader()
            escritor.writerows(datos)

        logging.info(f"CSV exportado correctamente: {ruta_salida} ({len(datos)} filas)")
        return f"Archivo CSV generado exitosamente en '{ruta_salida}' con {len(datos)} registros."

    except Exception as e:
        logging.error(f"Error al escribir CSV: {str(e)}")
        return f"Error al guardar el archivo CSV: {str(e)}"


def generar_grafico(
    consulta: str,
    tipo_grafico: str,
    columna_x: str,
    columna_y: str,
    titulo: str,
    nombre_archivo: str
) -> str:
    exito, datos = _consultar_bd(consulta)
    if not exito:
        return datos

    if columna_x not in datos[0] or columna_y not in datos[0]:
        return f"Error: Las columnas '{columna_x}' o '{columna_y}' no existen en el resultado. Columnas disponibles: {list(datos[0].keys())}"

    nombre_limpio = os.path.basename(nombre_archivo).replace(".png", "")
    ruta_salida = os.path.join("salidas", f"{nombre_limpio}.png")

    try:
        valores_x = [str(fila[columna_x]) for fila in datos]
        valores_y = [float(fila[columna_y]) for fila in datos]

        plt.figure(figsize=(10, 5))
        if tipo_grafico.lower() == "line":
            plt.plot(valores_x, valores_y, marker="o", linewidth=2, color="#2563eb")
        else:
            plt.bar(valores_x, valores_y, color="#2563eb")

        plt.title(titulo, fontsize=13, fontweight="bold")
        plt.xlabel(columna_x)
        plt.ylabel(columna_y)
        plt.xticks(rotation=25, ha="right")
        plt.grid(axis="y", linestyle="--", alpha=0.5)
        plt.tight_layout()
        plt.savefig(ruta_salida, dpi=150)
        plt.close()

        logging.info(f"Gráfico generado correctamente: {ruta_salida}")
        return f"Gráfico guardado exitosamente en '{ruta_salida}'."

    except Exception as e:
        plt.close()
        logging.error(f"Error al generar gráfico: {str(e)}")
        return f"Error al generar el gráfico: {str(e)}"


tools = [
    {
        "type": "function",
        "function": {
            "name": "obtener_esquema",
            "description": "Obtiene la lista de tablas y columnas disponibles en PostgreSQL. Úsala siempre primero si aún no conoces el esquema.",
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
    return [
        {
            "role": "system",
            "content": (
                "Eres un analista de datos experto en PostgreSQL con capacidad para consultar datos, "
                "exportar reportes CSV y generar gráficos PNG. "
                "Regla estricta: Nunca asumas nombres de tablas o columnas; "
                "si aún no conoces el esquema en esta conversación, llama primero a 'obtener_esquema'. "
                "Usa las herramientas adecuadas según lo que pida el usuario y responde de forma clara y directa."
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


def ejecutar_agente(pregunta_usuario: str, mensajes: list, max_pasos: int = 6) -> dict:
    inicio = time.time()
    logging.info(f"Nueva pregunta recibida: {pregunta_usuario}")

    mensajes.append({"role": "user", "content": pregunta_usuario})
    mensajes[:] = podar_historial(mensajes)

    traza_pasos = []
    paso = 1

    while paso <= max_pasos:
        respuesta = client.chat.completions.create(
            model=MODELO,
            messages=mensajes,
            tools=tools
        )

        mensaje_ia = respuesta.choices[0].message
        mensajes.append(mensaje_ia)

        if not mensaje_ia.tool_calls:
            duracion = round(time.time() - inicio, 2)
            logging.info(f"Respuesta completada en {duracion}s ({paso - 1} herramientas usadas)")
            return {
                "respuesta": mensaje_ia.content,
                "pasos": traza_pasos,
                "tiempo_segundos": duracion
            }

        for tool_call in mensaje_ia.tool_calls:
            nombre_funcion = tool_call.function.name
            argumentos = json.loads(tool_call.function.arguments)

            funcion = herramientas_disponibles[nombre_funcion]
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
        "tiempo_segundos": duracion
    }


if __name__ == "__main__":
    historial = iniciar_historial()
    print("Agente Multi-Herramienta listo. Comandos: 'limpiar' | 'salir'\n")

    while True:
        pregunta = input("Tú: ")
        if pregunta.lower() in ["salir", "exit", "quit"]:
            break
        if pregunta.lower() == "limpiar":
            historial = iniciar_historial()
            print("Memoria reiniciada.\n")
            continue

        resultado = ejecutar_agente(pregunta, historial)

        print("-" * 50)
        for p in resultado["pasos"]:
            print(f"[Paso {p['paso']}] {p['herramienta']}({p['argumentos']})")
        print(f"\nRespuesta ({resultado['tiempo_segundos']}s):\n{resultado['respuesta']}\n")
        print("-" * 50)