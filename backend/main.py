"""FastAPI application: Urban Flood Intelligence research prototype API."""
from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from backend.api import routes_analysis, routes_data, routes_system
from backend.core.errors import UFIError
from backend.core.logging_setup import configure_logging, get_logger

configure_logging()
log = get_logger("api")

app = FastAPI(
    title="Urban Flood Intelligence API",
    version="0.1.0",
    description="Requirement-driven polyglot data architecture (PostgreSQL/PostGIS, MongoDB, InfluxDB, Neo4j) for "
                "urban flood intelligence and critical-infrastructure impact prioritization. RESEARCH PROTOTYPE: "
                "outputs are decision-support indicators, not emergency instructions.",
)


@app.exception_handler(UFIError)
async def ufi_error(_: Request, exc: UFIError):
    return JSONResponse(status_code=exc.status_code, content=exc.to_dict())


@app.exception_handler(Exception)
async def unhandled(_: Request, exc: Exception):
    log.exception("unhandled API error")
    return JSONResponse(status_code=500, content={"error": type(exc).__name__, "message": str(exc)[:500],
                                                  "remediation": "see logs/ufi.log"})


for r in (routes_system.router, routes_data.router, routes_analysis.router):
    app.include_router(r)


@app.get("/", tags=["health"])
def root():
    return {"service": "urban-flood-intelligence", "docs": "/docs", "health": "/health"}
