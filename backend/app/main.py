"""FastAPI app. Run: uv run uvicorn app.main:app --host 127.0.0.1 --port 8010"""

from fastapi import FastAPI

from app import a2a_agent
from app.config import settings
from app.routes import router

app = FastAPI(title="Memora")
app.include_router(router, prefix="/api")
# A2A: agent card at /.well-known/agent-card.json, JSON-RPC at /a2a
a2a_agent.mount(app, settings.public_url)
