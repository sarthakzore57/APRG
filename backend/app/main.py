from contextlib import asynccontextmanager
import logging
from pathlib import Path
import threading

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app.api import admin, auth, projects
from app.core.config import get_settings

logger = logging.getLogger(__name__)

_db_init_event = threading.Event()
_db_init_state: dict[str, str | None] = {"status": "initializing", "error": None}


def wait_for_db_init(timeout: float = 6.0) -> bool:
    """Wait briefly for background schema/user initialization on cold start."""
    return _db_init_event.wait(timeout=timeout)


def startup_sync_users() -> None:
    """Run pending migrations or create tables, then sync default demo accounts."""
    try:
        from sqlalchemy import inspect
        from app.core.bootstrap import ensure_default_users
        from app.core.database import Base, SessionLocal, engine
        import app.models.entities  # noqa: F401

        backend_dir = Path(__file__).resolve().parents[2]
        alembic_ini = backend_dir / "alembic.ini"
        alembic_dir = backend_dir / "alembic"
        if alembic_ini.exists() and alembic_dir.exists():
            try:
                from alembic import command
                from alembic.config import Config

                cfg = Config(str(alembic_ini))
                cfg.config_file_name = None
                cfg.set_main_option("script_location", str(alembic_dir))
                command.upgrade(cfg, "head")
            except Exception as mig_err:
                logger.warning("Startup alembic upgrade skipped (%s); checking schema directly.", mig_err)

        inspector = inspect(engine)
        if not inspector.has_table("users"):
            Base.metadata.create_all(bind=engine)

        with SessionLocal() as db:
            ensure_default_users(db)

        _db_init_state["status"] = "ok"
        _db_init_state["error"] = None
    except Exception as e:
        logger.warning("Startup user sync skipped: %s", e)
        _db_init_state["status"] = "error"
        _db_init_state["error"] = str(e)
    finally:
        _db_init_event.set()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    threading.Thread(target=startup_sync_users, name="startup-db-init", daemon=True).start()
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


@app.exception_handler(SQLAlchemyError)
def sqlalchemy_exception_handler(_request: Request, exc: SQLAlchemyError) -> JSONResponse:
    logger.warning("Database error during request: %s", exc)
    return JSONResponse(
        status_code=503,
        content={"detail": "Database is temporarily unavailable or waking up. Please retry in a few seconds."},
    )


app.include_router(auth.router, prefix="/api")
app.include_router(projects.router, prefix="/api")
app.include_router(admin.router, prefix="/api")


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "app": settings.app_name, "db": _db_init_state["status"]}


@app.get("/")
def root() -> dict:
    return {
        "app": settings.app_name,
        "status": "running",
        "api_docs": "/docs",
        "health": "/health",
        "api_prefix": "/api",
    }
