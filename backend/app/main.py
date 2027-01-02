import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from .api import (admin, assistant, audit_logs, auth, connectors, dashboard, incidents, ingest, insights, mapping_reports, mappings,
                  password_reset,
                  registrations, repairs, remediation, reports, sla, sso, deployments, validation)
from .config import get_settings
from .db import init_db
from .security import throttle

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    password_reset.warn_if_unconfigured()
    from .services import ingestion

    if get_settings().ingest_worker_enabled:
        ingestion.start_worker()
    yield
    ingestion.stop_worker()


app = FastAPI(title="Deemona CrossSight", version="0.1.0", lifespan=lifespan, dependencies=[Depends(throttle.limit)])
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in get_settings().cors_origins.split(",") if o.strip()],
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition"],
)
app.include_router(auth.router)
app.include_router(registrations.router)
app.include_router(password_reset.router)
app.include_router(admin.router)
app.include_router(sso.router)
app.include_router(audit_logs.router)
app.include_router(dashboard.router)
app.include_router(reports.router)
app.include_router(insights.router)
app.include_router(sla.router)
app.include_router(remediation.router)
app.include_router(assistant.router)
app.include_router(incidents.router)
app.include_router(mappings.router)
app.include_router(mapping_reports.router)
app.include_router(repairs.router)
app.include_router(validation.router)
app.include_router(deployments.router)
app.include_router(connectors.router)
app.include_router(ingest.router)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    """Encryption in transit: Render terminates TLS in front of the API; HSTS tells browsers to
    use HTTPS only. The other headers harden the JSON API against framing and sniffing."""
    response = await call_next(request)
    if request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Cache-Control", "no-store")
    return response


@app.get("/api/health")
def health():
    s = get_settings()
    return {"ok": True, "analysis_enabled": s.analysis_enabled, "model": s.claude_model}
