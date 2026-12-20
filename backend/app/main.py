import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv

# Load environment variables from .env
env_path = Path(__file__).resolve().parent.parent / ".env"
load_dotenv(dotenv_path=env_path)

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import SQLAlchemyError

from . import models
from .models.chart_drawing import ChartDrawingDocument
from .api import initialize_database, router
from .api.chart_drawings import router as chart_drawings_router
from .database import Base, SessionLocal, engine
from .database.session import (
    get_db_init_error,
    is_db_initialized,
    sanitize_db_error,
    seed_kaggle_data_if_needed,
    set_db_init_state,
    should_defer_db_init_retry,
    storage_backend_label,
)
from .services.intraday_collector import run_collector_loop

_init_logger = logging.getLogger(__name__)


def ensure_database_initialized(*, force: bool = False) -> str | None:
    """Create missing tables/columns safely without crashing ASGI startup on transient DB errors."""
    if not force and is_db_initialized():
        return None
    if not force and should_defer_db_init_retry():
        return get_db_init_error()
    try:
        Base.metadata.create_all(bind=engine, checkfirst=True)
        with SessionLocal() as db:
            initialize_database(db)
        set_db_init_state(True, None, engine)
        return None
    except Exception as exc:
        detail = f"{type(exc).__name__}: {sanitize_db_error(str(exc))}"
        set_db_init_state(False, detail)
        _init_logger.exception("Database initialization deferred due to error: %s", detail)
        return detail


@asynccontextmanager
async def lifespan(_: FastAPI):
    ensure_database_initialized(force=True)
    seed_kaggle_data_if_needed()
    collector_task = asyncio.create_task(run_collector_loop())
    try:
        yield
    finally:
        collector_task.cancel()
        try:
            await collector_task
        except asyncio.CancelledError:
            pass


app = FastAPI(title="Professor Stock Analysis API", version="1.0.0", lifespan=lifespan)
allowed_origins = {
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "https://professor-stock-analysis.vercel.app",
    *(origin.strip() for origin in os.getenv("FRONTEND_URL", "").split(",") if origin.strip()),
}
for env_host in (
    os.getenv("RENDER_EXTERNAL_URL"),
    os.getenv("RAILWAY_PUBLIC_DOMAIN"),
    os.getenv("VERCEL_URL"),
    os.getenv("VERCEL_PROJECT_PRODUCTION_URL"),
):
    if env_host and env_host.strip():
        host = env_host.strip().rstrip("/")
        allowed_origins.add(host if host.startswith("http") else f"https://{host}")

app.add_middleware(
    CORSMiddleware,
    allow_origins=sorted(allowed_origins),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(GZipMiddleware, minimum_size=500)


@app.exception_handler(SQLAlchemyError)
async def handle_sqlalchemy_error(_request: Request, exc: SQLAlchemyError):
    """Return structured HTTP 503 rather than raw 500 if PostgreSQL/Neon quota or connectivity fails."""
    detail = f"{type(exc).__name__}: {sanitize_db_error(str(exc))}"
    set_db_init_state(False, detail)
    _init_logger.warning("Database unavailable during request (%s): %s", type(exc).__name__, sanitize_db_error(str(exc)))
    return JSONResponse(
        status_code=503,
        content={
            "detail": (
                "Database is temporarily unavailable due to provider quota or connection limits. "
                "Public market data and charts remain available in read-only mode; user account, "
                "watchlist, and portfolio writes will resume automatically once database connectivity recovers."
            ),
            "database_unavailable": True,
            "error_type": type(exc).__name__,
        },
    )


app.include_router(router)
app.include_router(chart_drawings_router)
logging.getLogger(__name__).info("Market data provider initialized with PSX Lens feed.")

FRONTEND_DIST_DIR = Path(__file__).resolve().parent.parent.parent / "frontend" / "dist"
if (FRONTEND_DIST_DIR / "index.html").is_file():
    assets_dir = FRONTEND_DIST_DIR / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="frontend-assets")

    dist_root = FRONTEND_DIST_DIR.resolve()
    index_file = dist_root / "index.html"

    @app.get("/", include_in_schema=False)
    def serve_spa_root():
        return FileResponse(index_file)

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_spa(full_path: str):
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not found")
        candidate = (dist_root / full_path).resolve()
        if candidate.is_relative_to(dist_root) and candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(index_file)
