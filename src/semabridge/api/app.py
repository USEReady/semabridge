"""FastAPI Application Factory & Bundled SPA Static Server."""

from __future__ import annotations

import os
from pathlib import Path
from typing import List, Optional

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from semabridge import __version__
from semabridge.api.background import background_lifespan
from semabridge.api.deps import build_container, dev_auth_enabled
from semabridge.api.errors import install_exception_handlers
from semabridge.api.routers.advisor_router import router as advisor_router
from semabridge.api.routers.ai_router import router as ai_router
from semabridge.api.routers.bi_truth_router import router as bi_truth_router
from semabridge.api.routers.core_router import router as core_router
from semabridge.api.routers.drift_findings_router import router as drift_findings_router
from semabridge.api.routers.drift_history_router import router as drift_history_router
from semabridge.api.routers.health_router import router as health_router
from semabridge.api.routers.ontology_router import router as ontology_router
from semabridge.api.routers.ops_router import router as ops_router
from semabridge.api.routers.power_query_router import router as power_query_router
from semabridge.api.routers.schedule_router import router as schedule_router
from semabridge.api.routers.settings_router import router as settings_router


def _locate_ui_dist() -> Optional[Path]:
    bundled = Path(__file__).resolve().parent.parent / "_ui"
    if (bundled / "index.html").exists():
        return bundled
    repo_dist = Path("frontend/dist").resolve()
    if (repo_dist / "index.html").exists():
        return repo_dist
    return None


_BASE_CORS_HEADERS = ("Content-Type", "Authorization", "X-Request-ID")
_DEV_AUTH_HEADERS = ("x-semabridge-user", "x-semabridge-tenant")


def _cors_allowed_headers() -> List[str]:
    """Explicit allow-list; impersonation headers are only accepted cross-origin when dev auth is on."""
    return [*_BASE_CORS_HEADERS, *(_DEV_AUTH_HEADERS if dev_auth_enabled() else ())]


def create_app(database_url: Optional[str] = None) -> FastAPI:
    app = FastAPI(
        title="SemaBridge Semantic Compiler & Governance API",
        version=__version__,
        lifespan=background_lifespan,
    )
    install_exception_handlers(app)
    raw_origins = os.environ.get(
        "SEMABRIDGE_CORS_ORIGINS",
        "http://localhost:5180,http://127.0.0.1:5180,http://localhost:8002,http://127.0.0.1:8002",
    )
    allowed_origins = [o.strip() for o in raw_origins.split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=_cors_allowed_headers(),
    )
    app.state.container = build_container(database_url=database_url)
    app.include_router(health_router)
    app.include_router(core_router)
    app.include_router(ops_router)
    app.include_router(bi_truth_router)
    app.include_router(ai_router)
    app.include_router(settings_router)
    app.include_router(drift_history_router)
    app.include_router(drift_findings_router)
    app.include_router(ontology_router)
    from semabridge.api.routers.governance_ext_router import router as governance_ext_router
    app.include_router(bi_truth_router)
    app.include_router(power_query_router)
    app.include_router(schedule_router)
    app.include_router(advisor_router)
    app.include_router(governance_ext_router)

    ui_dir = _locate_ui_dist()
    if ui_dir is not None:
        assets_dir = ui_dir / "assets"
        if assets_dir.exists():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="ui_assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        def serve_spa(full_path: str) -> FileResponse:
            candidate = (ui_dir / full_path).resolve()
            if full_path and candidate.is_file() and ui_dir in candidate.parents:
                return FileResponse(str(candidate))
            return FileResponse(str(ui_dir / "index.html"))

    return app

