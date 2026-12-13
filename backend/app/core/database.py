from collections.abc import Generator
from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from app.core.config import get_settings


class Base(DeclarativeBase):
    pass


def database_connect_args(database_url: str) -> dict:
    if database_url.startswith("sqlite"):
        return {"check_same_thread": False}
    if database_url.startswith("postgresql"):
        args: dict = {"connect_timeout": 10}
        if ":6543/" in database_url or "pooler.supabase.com" in database_url:
            args["prepare_threshold"] = None
        return args
    return {}


settings = get_settings()
engine_options = {"pool_pre_ping": True, "pool_timeout": 10}
connect_args = database_connect_args(settings.database_url)
if connect_args:
    engine_options["connect_args"] = connect_args

engine = create_engine(settings.database_url, **engine_options)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
