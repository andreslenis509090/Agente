import os
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from agente import iniciar_historial, ejecutar_agente, obtener_detalle_esquema

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CARPETA_SALIDAS = "/tmp/salidas" if os.environ.get("VERCEL") else os.path.join(BASE_DIR, "salidas")
CARPETA_STATIC = os.path.join(BASE_DIR, "static")

os.makedirs(CARPETA_SALIDAS, exist_ok=True)

app = FastAPI(
    title="Agente Analista SQL API",
    description="API REST para consultar PostgreSQL en lenguaje natural, exportar CSV y generar gráficos.",
    version="1.1.0"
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
    artefactos: list[dict] = []


@app.get("/")
def interfaz_web():
    return FileResponse(os.path.join(CARPETA_STATIC, "index.html"))


@app.get("/esquema")
def esquema_bd():
    return obtener_detalle_esquema()


@app.post("/chat", response_model=ConsultaResponse)
def chatear(req: ConsultaRequest):
    if req.session_id not in sesiones:
        sesiones[req.session_id] = iniciar_historial()

    try:
        resultado = ejecutar_agente(req.pregunta, sesiones[req.session_id])
        artefactos = resultado.get("artefactos", [])
        archivos = [a["url"] for a in artefactos]

        return ConsultaResponse(
            session_id=req.session_id,
            respuesta=resultado["respuesta"],
            pasos=resultado["pasos"],
            tiempo_segundos=resultado["tiempo_segundos"],
            archivos_generados=archivos,
            artefactos=artefactos
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/limpiar/{session_id}")
def limpiar_sesion(session_id: str):
    sesiones[session_id] = iniciar_historial()
    return {"mensaje": f"Memoria de la sesión '{session_id}' reiniciada."}