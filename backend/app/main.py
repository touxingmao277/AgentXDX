from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from backend.app.api.conversation import router as conversation_router
from backend.app.api.documents import router as documents_router
from backend.app.api.reports import router as reports_router
from backend.app.api.sessions import router as sessions_router
from backend.app.api.system import router as system_router
from backend.app.api.tasks import router as tasks_router
from backend.app.config import get_settings

settings = get_settings()
app = FastAPI(title="竞品调研助手 API", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_origin],
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Content-Type"],
)
app.include_router(system_router)
app.include_router(documents_router)
app.include_router(sessions_router)
app.include_router(tasks_router)
app.include_router(reports_router)
app.include_router(conversation_router)


@app.get("/health", tags=["health"])
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "competitor-research-assistant"}
