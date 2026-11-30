from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import agent, dashboard, discrepancies, health, imports, runs, settlements
from app.core.config import get_settings


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        description="Ingests payment, merchant, settlement and bank records and reconciles them.",
        version="0.1.0",
    )
    # The React app is served from a different origin (Vite dev server or a static host),
    # so the browser needs explicit permission to call this API.
    origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_methods=["GET", "POST", "PATCH"],
        allow_headers=["*"],
    )
    for router in (
        health.router,
        imports.router,
        runs.router,
        discrepancies.router,
        settlements.router,
        dashboard.router,
        agent.router,
    ):
        app.include_router(router)
    return app


app = create_app()
