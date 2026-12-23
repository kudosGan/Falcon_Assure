"""Falcon Assure API."""
import logging

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from .config import settings
from .db import engine
from .routers import accounts, ai, billing, frameworks, readiness, reports, systems, work

app = FastAPI(title=f"{settings.product_name} API", version="0.1.0", docs_url="/api/docs",
              openapi_url="/api/openapi.json", redoc_url=None)

# Only needed when the web app is configured with VITE_API_URL instead of the /api proxy.
app.add_middleware(CORSMiddleware, allow_origins=[settings.app_origin], allow_credentials=True,
                   allow_methods=["*"], allow_headers=["content-type", "x-csrf-token"])

for module in (accounts, frameworks, systems, work, reports, ai, billing, readiness):
    app.include_router(module.router)


@app.exception_handler(IntegrityError)
def integrity_error(request: Request, error: IntegrityError):
    logging.getLogger("falcon.api").warning("integrity error on %s %s: %s", request.method, request.url.path, error.orig)
    return JSONResponse({"detail": "The change conflicts with existing data"}, status_code=409)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("Cache-Control", "no-store")
    return response


@app.get("/api/health", tags=["public"])
def health():
    """Liveness plus a real database round trip."""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception:
        return JSONResponse({"status": "degraded", "database": "unreachable"}, status_code=503)
    return {"status": "ok", "database": "ok"}
