import importlib.util
import os
import re
import ssl
import threading
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from .base import Base

_BACKEND_DIR = Path(__file__).resolve().parents[2]
load_dotenv(_BACKEND_DIR / ".env")


def sanitize_db_error(message: str) -> str:
    """Strip any embedded credentials or full connection strings from error messages."""
    cleaned = re.sub(r"[a-zA-Z0-9_+.-]+://[^@\s]+@[^\s'\"]+", "[REDACTED_DB_URL]", str(message))
    return cleaned[:240]


_ENV_DB_KEYS = (
    "DATABASE_URL",
    "POSTGRES_URL",
    "POSTGRES_PRISMA_URL",
    "POSTGRES_URL_NON_POOLING",
    "DATABASE_URL_UNPOOLED",
    "NEON_DATABASE_URL",
    "SUPABASE_DB_URL",
)


def _extract_candidate_url(raw_url: str) -> str:
    url = raw_url.strip()
    pg_match = re.search(r"(?:postgresql|postgres)(?:\+[a-zA-Z0-9_]+)?://[^\s'\"`<>\\]+", url, flags=re.IGNORECASE)
    if pg_match:
        return pg_match.group(0)
    for prefix in _ENV_DB_KEYS:
        if re.match(rf"^{prefix}\s*=", url, flags=re.IGNORECASE):
            url = url.split("=", 1)[1].strip()
    if url.lower().startswith("psql "):
        url = url[5:].strip()
    return url.strip().strip("'\"`")


def _resolve_database_url() -> tuple[str, dict]:
    candidates = [(name, os.getenv(name, "").strip()) for name in _ENV_DB_KEYS if os.getenv(name, "").strip()]
    if not candidates:
        hosted_environment = bool(
            os.getenv("VERCEL")
            or os.getenv("RENDER")
            or os.getenv("RAILWAY_ENVIRONMENT")
            or os.getenv("RAILWAY_PROJECT_ID")
        )
        if hosted_environment:
            raise ValueError(
                "DATABASE_URL is not configured on this hosted environment. "
                "Set the DATABASE_URL environment variable to a Neon/Supabase PostgreSQL connection string. "
                "Refusing to fall back to ephemeral SQLite in production."
            )
        target_dir = _BACKEND_DIR.parent / "backend" if (_BACKEND_DIR.name == "frontend" and (_BACKEND_DIR.parent / "backend" / "professor_stocks.db").exists()) else _BACKEND_DIR
        local_db = (target_dir / "professor_stocks.db").as_posix()
        return f"sqlite:///{local_db}", {"check_same_thread": False}

    url = ""
    invalid_notes: list[str] = []
    for name, raw_val in candidates:
        extracted = _extract_candidate_url(raw_val)
        lower_ext = extracted.lower()
        if lower_ext.startswith(("postgresql://", "postgresql+", "postgres://", "sqlite")):
            url = extracted
            break
        scheme = urlparse(extracted).scheme.lower()
        invalid_notes.append(f"{name}(scheme={scheme or 'none'},len={len(extracted)},has_at={'@' in extracted})")

    if not url:
        raise ValueError(
            "Unsupported DATABASE_URL format ["
            + "; ".join(invalid_notes)
            + "]. Expected postgresql://... connection string from Neon/Supabase."
        )

    if url == "sqlite:///./professor_stocks.db" and not os.getenv("VERCEL"):
        target_dir = _BACKEND_DIR.parent / "backend" if (_BACKEND_DIR.name == "frontend" and (_BACKEND_DIR.parent / "backend" / "professor_stocks.db").exists()) else _BACKEND_DIR
        local_db = (target_dir / "professor_stocks.db").as_posix()
        return f"sqlite:///{local_db}", {"check_same_thread": False}

    if url.startswith("sqlite"):
        return url, {"check_same_thread": False}

    if url.startswith("postgres://") or url.lower().startswith("postgres://"):
        url = "postgresql://" + url.split("://", 1)[1]

    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    connect_args: dict = {}

    if not scheme or (not scheme.startswith("postgresql") and not scheme.startswith("sqlite")):
        has_at = "@" in url
        raise ValueError(
            f"Unsupported DATABASE_URL format (scheme={scheme or 'none'}, len={len(url)}, has_at={has_at}). "
            "Expected postgresql://... connection string from Neon/Supabase."
        )

    if scheme == "postgresql":
        has_psycopg2 = importlib.util.find_spec("psycopg2") is not None
        scheme = "postgresql+psycopg2" if has_psycopg2 else "postgresql+pg8000"
    elif scheme.startswith("postgresql+"):
        requested_driver = scheme.split("+", 1)[1]
        if importlib.util.find_spec(requested_driver) is None and importlib.util.find_spec("pg8000") is not None:
            scheme = "postgresql+pg8000"

    if scheme.endswith("+pg8000"):
        query_items = dict(parse_qsl(parsed.query, keep_blank_values=True))
        sslmode = (query_items.pop("sslmode", "") or "").lower()
        for unsupported in (
            "pgbouncer",
            "supa",
            "channel_binding",
            "connect_timeout",
            "schema",
            "application_name",
            "target_session_attrs",
            "gssencmode",
            "requiressl",
            "options",
        ):
            query_items.pop(unsupported, None)
        host_lower = (parsed.hostname or "").lower()
        needs_ssl = sslmode in {"require", "verify-ca", "verify-full"} or any(
            marker in host_lower for marker in ("supabase", "neon", "pooler", "vercel", "aws.")
        )
        if needs_ssl:
            ctx = ssl.create_default_context()
            if sslmode == "require" or "pooler.supabase.com" in host_lower:
                ctx.check_hostname = True
            connect_args["ssl_context"] = ctx
        connect_args["timeout"] = 10
        parsed = parsed._replace(scheme=scheme, query=urlencode(query_items))
        return urlunparse(parsed), connect_args

    parsed = parsed._replace(scheme=scheme)
    return urlunparse(parsed), connect_args


_DB_INIT_LOCK = threading.Lock()
_DB_INITIALIZED_ENGINE_ID: int | None = None
_DB_INIT_ERROR: str | None = None
_ENGINE_INIT_ERROR: str | None = None

try:
    DATABASE_URL, connect_args = _resolve_database_url()
except Exception as exc:  # pragma: no cover - defensive import guard
    _ENGINE_INIT_ERROR = f"{type(exc).__name__}: {sanitize_db_error(str(exc))}"
    hosted_environment = bool(
        os.getenv("VERCEL")
        or os.getenv("RENDER")
        or os.getenv("RAILWAY_ENVIRONMENT")
        or os.getenv("RAILWAY_PROJECT_ID")
    )
    if hosted_environment:
        # On hosted environments, never fall back to ephemeral SQLite.
        # Let the error surface so /api/health reports the config problem clearly.
        DATABASE_URL = "sqlite:////tmp/professor_stocks_fallback.db"
        connect_args = {"check_same_thread": False}
    else:
        DATABASE_URL = "sqlite:///./professor_stocks.db"
        connect_args = {"check_same_thread": False}


def set_db_init_state(initialized: bool, error: str | None = None, target_engine=None) -> None:
    global _DB_INITIALIZED_ENGINE_ID, _DB_INIT_ERROR
    with _DB_INIT_LOCK:
        _DB_INITIALIZED_ENGINE_ID = id(target_engine or engine) if initialized else None
        _DB_INIT_ERROR = sanitize_db_error(error) if error else None


def get_db_init_error() -> str | None:
    return _ENGINE_INIT_ERROR or _DB_INIT_ERROR


def is_db_initialized() -> bool:
    return _DB_INITIALIZED_ENGINE_ID == id(engine) and _ENGINE_INIT_ERROR is None


def is_ephemeral_storage() -> bool:
    if _ENGINE_INIT_ERROR is not None:
        return True
    hosted_environment = any(
        os.getenv(name)
        for name in ("VERCEL", "RENDER", "RAILWAY_ENVIRONMENT", "RAILWAY_PROJECT_ID")
    )
    if hosted_environment and not DATABASE_URL.startswith("postgresql"):
        return True
    return DATABASE_URL.startswith("sqlite:////tmp/") or (
        DATABASE_URL.startswith("sqlite") and hosted_environment
    )


def storage_backend_label() -> str:
    if _ENGINE_INIT_ERROR is not None:
        return "database_config_error"
    if DATABASE_URL.startswith("postgresql"):
        return "postgresql"
    if is_ephemeral_storage():
        return "sqlite_ephemeral_tmp" if DATABASE_URL.startswith("sqlite:////tmp/") else "sqlite_ephemeral_host"
    return "sqlite_local"


_engine_kwargs: dict = {"connect_args": connect_args, "pool_pre_ping": True}
if DATABASE_URL.startswith("postgresql") and os.getenv("VERCEL"):
    _engine_kwargs["poolclass"] = NullPool

try:
    engine = create_engine(DATABASE_URL, **_engine_kwargs)
except Exception as exc:  # pragma: no cover - defensive import guard
    _ENGINE_INIT_ERROR = f"{type(exc).__name__}: {sanitize_db_error(str(exc))}"
    hosted_environment = bool(
        os.getenv("VERCEL")
        or os.getenv("RENDER")
        or os.getenv("RAILWAY_ENVIRONMENT")
        or os.getenv("RAILWAY_PROJECT_ID")
    )
    if hosted_environment:
        # On hosted environments, never fall back to ephemeral SQLite.
        # Create a stub engine so the module imports, but the error is recorded
        # and /api/health will report the config problem clearly.
        engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, pool_pre_ping=True)
    else:
        fallback_url = "sqlite:///./professor_stocks.db"
        engine = create_engine(fallback_url, connect_args={"check_same_thread": False}, pool_pre_ping=True)

SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


def get_db():
    if not is_db_initialized() and _ENGINE_INIT_ERROR is None:
        from ..main import ensure_database_initialized

        ensure_database_initialized()
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
