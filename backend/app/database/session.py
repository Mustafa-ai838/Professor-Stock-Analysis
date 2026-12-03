import importlib.util
import os
import ssl
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from .base import Base

_BACKEND_DIR = Path(__file__).resolve().parents[2]
load_dotenv(_BACKEND_DIR / ".env")


def _resolve_database_url() -> tuple[str, dict]:
    raw_url = (
        os.getenv("DATABASE_URL")
        or os.getenv("POSTGRES_URL")
        or os.getenv("POSTGRES_PRISMA_URL")
        or os.getenv("POSTGRES_URL_NON_POOLING")
        or os.getenv("SUPABASE_DB_URL")
        or os.getenv("NEON_DATABASE_URL")
    )
    if not raw_url:
        if os.getenv("VERCEL"):
            return "sqlite:////tmp/professor_stocks.db", {"check_same_thread": False}
        target_dir = _BACKEND_DIR.parent / "backend" if (_BACKEND_DIR.name == "frontend" and (_BACKEND_DIR.parent / "backend" / "professor_stocks.db").exists()) else _BACKEND_DIR
        local_db = (target_dir / "professor_stocks.db").as_posix()
        return f"sqlite:///{local_db}", {"check_same_thread": False}

    url = raw_url.strip()
    if url == "sqlite:///./professor_stocks.db" and not os.getenv("VERCEL"):
        target_dir = _BACKEND_DIR.parent / "backend" if (_BACKEND_DIR.name == "frontend" and (_BACKEND_DIR.parent / "backend" / "professor_stocks.db").exists()) else _BACKEND_DIR
        local_db = (target_dir / "professor_stocks.db").as_posix()
        return f"sqlite:///{local_db}", {"check_same_thread": False}

    if url.startswith("sqlite"):
        return url, {"check_same_thread": False}

    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql://", 1)

    parsed = urlparse(url)
    scheme = parsed.scheme
    connect_args: dict = {}

    if "+" not in scheme and scheme == "postgresql":
        has_psycopg2 = importlib.util.find_spec("psycopg2") is not None
        scheme = "postgresql+psycopg2" if has_psycopg2 else "postgresql+pg8000"

    if scheme.endswith("+pg8000"):
        query_items = dict(parse_qsl(parsed.query, keep_blank_values=True))
        sslmode = (query_items.pop("sslmode", "") or "").lower()
        for unsupported in ("pgbouncer", "supa", "channel_binding", "connect_timeout", "schema"):
            query_items.pop(unsupported, None)
        host_lower = (parsed.hostname or "").lower()
        needs_ssl = sslmode in {"require", "verify-ca", "verify-full"} or any(
            marker in host_lower for marker in ("supabase", "neon", "pooler", "vercel")
        )
        if needs_ssl:
            ctx = ssl.create_default_context()
            if sslmode == "require" or "pooler.supabase.com" in host_lower:
                ctx.check_hostname = True
            connect_args["ssl_context"] = ctx
        parsed = parsed._replace(scheme=scheme, query=urlencode(query_items))
        return urlunparse(parsed), connect_args

    parsed = parsed._replace(scheme=scheme)
    return urlunparse(parsed), connect_args


DATABASE_URL, connect_args = _resolve_database_url()


def is_ephemeral_storage() -> bool:
    return DATABASE_URL.startswith("sqlite:////tmp/")


def storage_backend_label() -> str:
    if DATABASE_URL.startswith("postgresql"):
        return "postgresql"
    if is_ephemeral_storage():
        return "sqlite_ephemeral_tmp"
    return "sqlite_local"


engine = create_engine(DATABASE_URL, connect_args=connect_args, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
