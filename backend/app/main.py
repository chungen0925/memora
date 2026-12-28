"""FastAPI app. Run: uv run uvicorn app.main:app --host 127.0.0.1 --port 8010"""

from fastapi import FastAPI

from app.routes import router

app = FastAPI(title="Memora")
app.include_router(router, prefix="/api")
