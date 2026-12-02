from contextlib import asynccontextmanager
import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import admin, auth, projects
from app.core.config import get_settings

logger = logging.getLogger(__name__)


def startup_sync_users() -> None:
    """Ensure schema exists on fresh DBs and default demo accounts are synced."""
    try:
        from sqlalchemy import inspect
        from app.core.bootstrap import ensure_default_users
        from app.core.database import Base, SessionLocal, engine
        import app.models.entities  # noqa: F401

        inspector = inspect(engine)
        if not inspector.has_table("users"):
            Base.metadata.create_all(bind=engine)

        with SessionLocal() as db:
            ensure_default_users(db)
    except Exception as e:
        logger.warning("Startup user sync skipped: %s", e)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    startup_sync_users()
    yield


settings = get_settings()
app = FastAPI(title=settings.app_name, lifespan=lifespan)

origins = [origin.strip() for origin in settings.frontend_origin.split(",") if origin.strip()]
for default_origin in [
    "https://draftly-aprg.vercel.app",
    "http://localhost:5173",
    "http://localhost:3000",
    "http://127.0.0.1:5173",
]:
    if default_origin not in origins:
        origins.append(default_origin)

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_origin_regex=r"^https://.*\.vercel\.app$|^https://.*\.onrender\.com$|^http://(localhost|127\.0\.0\.1)(:\d+)?$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router, prefix="/api")
app.include_router(projects.router, prefix="/api")
app.include_router(admin.router, prefix="/api")


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "app": settings.app_name}


@app.get("/")
def root() -> dict:
    return {
        "app": settings.app_name,
        "status": "running",
        "api_docs": "/docs",
        "health": "/health",
        "api_prefix": "/api",
    }
