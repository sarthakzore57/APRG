from contextlib import asynccontextmanager
import logging
from pathlib import Path
import re
import threading
import time

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app.api import admin, auth, projects
from app.core.config import get_settings

logger = logging.getLogger(__name__)

_db_init_event = threading.Event()
_db_init_lock = threading.Lock()
_db_init_state: dict[str, str | float | None] = {
    "status": "initializing",
    "error": None,
    "last_attempt": 0.0,
}


def sanitize_db_error(exc: Exception) -> str:
    """Return a concise DB error message with any connection credentials redacted."""
    msg = re.sub(r"[a-zA-Z0-9+._-]+://[^@\s]+@", "<redacted>@", str(exc))
    first_line = msg.strip().splitlines()[0] if msg.strip() else exc.__class__.__name__
    return f"{exc.__class__.__name__}: {first_line}"[:220]


def wait_for_db_init(timeout: float = 6.0) -> bool:
    """Wait briefly for background schema/user initialization, retrying if a previous attempt failed."""
    ready = _db_init_event.wait(timeout=timeout)
    if (
        _db_init_state["status"] == "error"
        and time.monotonic() - float(_db_init_state["last_attempt"] or 0.0) > 5.0
        and not _db_init_lock.locked()
    ):
        startup_sync_users()
    return ready and _db_init_state["status"] == "ok"


def startup_sync_users() -> None:
    """Run pending migrations or create tables, then sync default demo accounts."""
    with _db_init_lock:
        _db_init_state["last_attempt"] = time.monotonic()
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
            _db_init_state["error"] = sanitize_db_error(e)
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
        content={"detail": f"Database unavailable: {sanitize_db_error(exc)}"},
    )


app.include_router(auth.router, prefix="/api")
app.include_router(projects.router, prefix="/api")
app.include_router(admin.router, prefix="/api")


@app.get("/health")
def health() -> dict:
    if (
        _db_init_state["status"] == "error"
        and time.monotonic() - float(_db_init_state["last_attempt"] or 0.0) > 15.0
        and not _db_init_lock.locked()
    ):
        threading.Thread(target=startup_sync_users, name="retry-db-init", daemon=True).start()
    payload: dict[str, str] = {
        "status": "ok",
        "app": settings.app_name,
        "db": str(_db_init_state["status"]),
    }
    if _db_init_state["error"]:
        payload["db_error"] = str(_db_init_state["error"])
    return payload


@app.get("/")
def root() -> dict:
    return {
        "app": settings.app_name,
        "status": "running",
        "api_docs": "/docs",
        "health": "/health",
        "api_prefix": "/api",
    }
