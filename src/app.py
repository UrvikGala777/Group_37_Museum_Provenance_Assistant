from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from src.db.database import init_db
from src.llm.gemini_engine import GeminiProvenanceEngine

engine: Optional[GeminiProvenanceEngine] = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global engine
    init_db()
    engine = GeminiProvenanceEngine()
    yield


app = FastAPI(
    title="Museum Provenance & Conservation-Intake Assistant",
    description="BITS Pilani WILP Conversational AI (AIMLCZG521) — Group 37 Phase I",
    version="1.0.0",
    lifespan=lifespan,
)


class ChatRequest(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=64, examples=["curator-session-1"])
    message: str = Field(..., min_length=1, max_length=2000, examples=["Check provenance conflicts for ART-1042"])


class ChatResponse(BaseModel):
    session_id: str
    reply: str
    active_artifact_id: Optional[str] = None
    action_status: Optional[str] = None
    tool_calls: List[Dict[str, Any]] = []
    model_id: str


@app.get("/health")
def health_check():
    return {"status": "ok", "service": "museum-provenance-assistant", "phase": "Phase I"}


@app.post("/chat", response_model=ChatResponse)
def chat_endpoint(payload: ChatRequest):
    if engine is None:
        raise HTTPException(status_code=503, detail="LLM engine is not initialized.")
    return engine.chat(session_id=payload.session_id, user_message=payload.message)


@app.get("/session/{session_id}")
def get_session_history(session_id: str):
    if engine is None:
        raise HTTPException(status_code=503, detail="LLM engine is not initialized.")
    return {
        "session_id": session_id,
        "active_artifact_id": engine.memory.get_active_artifact_id(session_id),
        "history": engine.memory.get_history(session_id, limit=50),
    }


@app.delete("/session/{session_id}")
def reset_session(session_id: str):
    if engine is None:
        raise HTTPException(status_code=503, detail="LLM engine is not initialized.")
    engine.memory.clear_session(session_id)
    return {"status": "SUCCESS", "message": f"Session '{session_id}' cleared."}
