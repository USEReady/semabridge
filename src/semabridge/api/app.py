"""FastAPI Application Factory & Bundled SPA Static Server."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from semabridge import __version__
from semabridge.api.deps import build_container
from semabridge.api.routers.core_router import router as core_router
from semabridge.api.routers.drift_history_router import router as drift_history_router
from semabridge.api.routers.ops_router import router as ops_router
from semabridge.api.routers.settings_router import router as settings_router


def _locate_ui_dist() -> Optional[Path]:
    bundled = Path(__file__).resolve().parent.parent / "_ui"
    if (bundled / "index.html").exists():
        return bundled
    repo_dist = Path("frontend/dist").resolve()
    if (repo_dist / "index.html").exists():
        return repo_dist
    return None


def create_app(database_url: Optional[str] = None) -> FastAPI:
    app = FastAPI(
        title="SemaBridge Semantic Compiler & Governance API",
        version=__version__,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.state.container = build_container(database_url=database_url)
    app.include_router(core_router)
    app.include_router(ops_router)
    app.include_router(settings_router)
    app.include_router(drift_history_router)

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

