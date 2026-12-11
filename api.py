import os
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from agente import iniciar_historial, ejecutar_agente

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CARPETA_SALIDAS = "/tmp/salidas" if os.environ.get("VERCEL") else os.path.join(BASE_DIR, "salidas")
CARPETA_STATIC = os.path.join(BASE_DIR, "static")

os.makedirs(CARPETA_SALIDAS, exist_ok=True)

app = FastAPI(
    title="Agente Analista SQL API",
    description="API REST para consultar PostgreSQL en lenguaje natural, exportar CSV y generar gráficos.",
    version="1.0.0"
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/salidas", StaticFiles(directory=CARPETA_SALIDAS), name="salidas")

sesiones: dict[str, list] = {}


class ConsultaRequest(BaseModel):
    session_id: str = Field(default="default", description="Identificador único de la conversación")
    pregunta: str = Field(..., min_length=1, description="Pregunta o instrucción en lenguaje natural")


class ConsultaResponse(BaseModel):
    session_id: str
    respuesta: str
    pasos: list
    tiempo_segundos: float
    archivos_generados: list[str]


def extraer_archivos(pasos: list) -> list[str]:
    archivos = []
    for p in pasos:
        if p["herramienta"] in ("exportar_csv", "generar_grafico"):
            nombre = p["argumentos"].get("nombre_archivo", "")
            if nombre:
                extension = ".csv" if p["herramienta"] == "exportar_csv" else ".png"
                nombre_limpio = os.path.basename(nombre).replace(extension, "") + extension
                archivos.append(f"/salidas/{nombre_limpio}")
    return archivos


@app.get("/")
def interfaz_web():
    return FileResponse(os.path.join(CARPETA_STATIC, "index.html"))


@app.post("/chat", response_model=ConsultaResponse)
def chatear(req: ConsultaRequest):
    if req.session_id not in sesiones:
        sesiones[req.session_id] = iniciar_historial()

    try:
        resultado = ejecutar_agente(req.pregunta, sesiones[req.session_id])
        archivos = extraer_archivos(resultado["pasos"])

        return ConsultaResponse(
            session_id=req.session_id,
            respuesta=resultado["respuesta"],
            pasos=resultado["pasos"],
            tiempo_segundos=resultado["tiempo_segundos"],
            archivos_generados=archivos
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/limpiar/{session_id}")
def limpiar_sesion(session_id: str):
    sesiones[session_id] = iniciar_historial()
    return {"mensaje": f"Memoria de la sesión '{session_id}' reiniciada."}