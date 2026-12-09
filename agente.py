import os
import json
import time
import logging
import psycopg2
from psycopg2.extras import RealDictCursor
from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()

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

        resultado = []
        for tabla, columnas in esquema.items():
            resultado.append(f"Tabla '{tabla}': {', '.join(columnas)}")
        return "\n".join(resultado)

    except Exception as e:
        logging.error(f"Error en obtener_esquema: {str(e)}")
        return f"Error al obtener esquema: {str(e)}"


def ejecutar_sql(consulta: str) -> str:
    consulta_limpia = consulta.strip().upper()
    palabras_prohibidas = ["DROP", "DELETE", "UPDATE", "INSERT", "ALTER", "TRUNCATE", "GRANT", "REVOKE"]

    if not consulta_limpia.startswith("SELECT"):
        logging.warning(f"Bloqueo de seguridad (no SELECT): {consulta}")
        return "Error de seguridad: Solo se permiten consultas SELECT."

    for palabra in palabras_prohibidas:
        if f" {palabra} " in f" {consulta_limpia} ":
            logging.warning(f"Bloqueo de seguridad (palabra '{palabra}'): {consulta}")
            return f"Error de seguridad: La palabra clave '{palabra}' está prohibida."

    try:
        logging.info(f"Ejecutando SQL: {consulta}")
        conn = conectar_bd()
        cursor = conn.cursor(cursor_factory=RealDictCursor)
        cursor.execute(consulta)
        resultados = cursor.fetchall()
        cursor.close()
        conn.close()

        if not resultados:
            return "La consulta no devolvió ningún registro."

        return json.dumps(resultados, default=str, ensure_ascii=False)

    except Exception as e:
        logging.error(f"Error SQL: {str(e)} | Consulta: {consulta}")
        return f"Error al ejecutar SQL: {str(e)}. Revisa los nombres de tablas/columnas y corrige la consulta."


tools = [
    {
        "type": "function",
        "function": {
            "name": "obtener_esquema",
            "description": "Obtiene la lista de tablas y columnas disponibles en la base de datos PostgreSQL. Úsala siempre primero antes de escribir una consulta SQL.",
            "parameters": {
                "type": "object",
                "properties": {},
                "required": []
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "ejecutar_sql",
            "description": "Ejecuta una consulta SQL de solo lectura (SELECT) en PostgreSQL y devuelve los resultados en JSON.",
            "parameters": {
                "type": "object",
                "properties": {
                    "consulta": {
                        "type": "string",
                        "description": "La sentencia SQL SELECT válida para PostgreSQL."
                    }
                },
                "required": ["consulta"]
            }
        }
    }
]

herramientas_disponibles = {
    "obtener_esquema": obtener_esquema,
    "ejecutar_sql": ejecutar_sql
}


def iniciar_historial() -> list:
    return [
        {
            "role": "system",
            "content": (
                "Eres un analista de datos experto en PostgreSQL. "
                "Tu objetivo es responder preguntas sobre la base de datos usando tus herramientas. "
                "Regla estricta: Nunca asumas los nombres de las tablas o columnas; "
                "si aún no conoces el esquema en esta conversación, llama primero a 'obtener_esquema', "
                "luego construye y ejecuta la consulta con 'ejecutar_sql', "
                "y finalmente responde al usuario de forma clara y directa."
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
        "respuesta": f"No pude completar el análisis dentro del límite de {max_pasos} pasos operativos. Intenta reformular la consulta.",
        "pasos": traza_pasos,
        "tiempo_segundos": duracion
    }


if __name__ == "__main__":
    historial = iniciar_historial()
    print("Agente SQL Blindado listo. Comandos: 'limpiar' | 'salir'\n")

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