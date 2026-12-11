from fastapi import APIRouter, File, HTTPException, Request, UploadFile

from semabridge.api.services.pbix_service import (
    browse_pbix_files,
    import_pbix,
    upload_pbix_temp,
    upload_project_pbix,
)
from semabridge.api.services.project_ownership_service import (
    auth_is_enabled,
    is_project_owned_by_user,
    require_request_user_id,
)

router = APIRouter()
router.post("/api/upload")(upload_pbix_temp)
router.post("/api/pbix/import")(import_pbix)
router.get("/api/pbix/browse")(browse_pbix_files)


@router.post("/api/projects/{project_id}/upload")
async def upload_project_pbix_with_auth(project_id: str, request: Request, file: UploadFile = File(...)):
    user_id = require_request_user_id(request)
    if auth_is_enabled() and not is_project_owned_by_user(project_id, user_id, log_prefix="ProjectUploadAuth"):
        raise HTTPException(status_code=403, detail="Forbidden: project access denied")
    return await upload_project_pbix(project_id, file)


def _assert_owner(project_id: str, request: Request, prefix: str) -> str:
    user_id = require_request_user_id(request)
    if auth_is_enabled() and not is_project_owned_by_user(project_id, user_id, log_prefix=prefix):
        raise HTTPException(status_code=403, detail="Forbidden: project access denied")
    return user_id


@router.get("/api/projects/{project_id}/pbix-files")
async def list_project_pbix_files(project_id: str, request: Request):
    """The pbix files of a project with several pbix models: one row per model."""
    from semabridge.api.services.pbix_sources import list_pbix_sources

    _assert_owner(project_id, request, "ProjectPbixFilesAuth")
    return list_pbix_sources(project_id)


@router.post("/api/projects/{project_id}/pbix-files/{model_key}/replace")
async def replace_project_pbix_file(project_id: str, model_key: str, request: Request,
                                    file: UploadFile = File(...)):
    """Replace ONE model's pbix file with an edited copy of the same name; the model's
    views, Genie space and settings stay. Databricks projects only."""
    from semabridge.api.services.pbix_sources import replace_pbix_source

    user_id = _assert_owner(project_id, request, "ProjectPbixReplaceAuth")
    return replace_pbix_source(project_id, model_key, file, user_id=user_id)
