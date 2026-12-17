import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api.routers import ask, audit, auth, chats, datasets, imports, kb, llm, setup, sources, sql, system, users
from app.core.config import get_settings
from app.core.errors import AppError
from app.db.session import SessionLocal

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("privatebi")

app = FastAPI(
    title="PrivateBI Agent",
    version="0.1.0",
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
    redoc_url=None,
)


@app.exception_handler(AppError)
async def app_error_handler(request: Request, exc: AppError):
    error = {"code": exc.code, "message": exc.message}
    if exc.details:
        error["details"] = exc.details
    return JSONResponse(status_code=exc.status, content={"error": error})


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    message = "Некорректные входные данные"
    errors = exc.errors()
    if errors:
        first = errors[0]
        loc = ".".join(str(p) for p in first.get("loc", []) if p != "body")
        message = f"Некорректные входные данные: {loc} — {first.get('msg', '')}"
    return JSONResponse(status_code=422, content={"error": {"code": "VALIDATION_ERROR", "message": message}})


@app.exception_handler(Exception)
async def unhandled_error_handler(request: Request, exc: Exception):
    logger.exception("unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=500,
        content={"error": {"code": "INTERNAL_ERROR", "message": "Внутренняя ошибка сервера"}},
    )


@app.get("/api/health")
def health():
    settings = get_settings()
    db_status = "ok"
    try:
        with SessionLocal() as db:
            db.execute(text("SELECT 1"))
    except Exception:
        db_status = "error"
        logger.exception("health: database check failed")
    return {
        "status": "ok" if db_status == "ok" else "degraded",
        "version": app.version,
        "db": db_status,
        "env": settings.env,
    }


app.include_router(setup.router)
app.include_router(auth.router)
app.include_router(users.router)
app.include_router(sources.router)
app.include_router(imports.router)
app.include_router(datasets.router)
app.include_router(kb.router)
app.include_router(sql.router)
app.include_router(ask.router)
app.include_router(llm.router)
app.include_router(chats.router)
app.include_router(audit.router)
app.include_router(system.router)
