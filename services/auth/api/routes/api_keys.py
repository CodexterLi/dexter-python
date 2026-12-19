"""
API Key management endpoints

Mounted at /api/v1/api-keys, the same paths as the Go backend (docs/api/contract.yaml).
"""

from typing import Annotated
from uuid import UUID

from fastapi import HTTPException, Path, status

from app.http.routing import api_router
from services.auth.api.dependencies import AuthServiceDep, CurrentUser
from services.auth.schemas import (
    ApiKeyResponse,
    CreateApiKeyRequest,
    CreateApiKeyResponse,
)

router = api_router()


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    summary="Create an API key (secret returned only once)",
)
async def create_api_key(
    req: CreateApiKeyRequest,
    current_user: CurrentUser,
    auth_service: AuthServiceDep,
) -> CreateApiKeyResponse:
    ak, secret = await auth_service.create_api_key(
        user_id=current_user.id,
        name=req.name,
        expires_in=req.expires_in,
    )

    return CreateApiKeyResponse(
        id=ak.id,
        name=ak.name,
        key=ak.key,
        secret=secret,
        expires_at=ak.expires_at,
        created_at=ak.created_at,
    )


@router.get("", summary="List the current user's API keys")
async def list_api_keys(
    current_user: CurrentUser,
    auth_service: AuthServiceDep,
) -> list[ApiKeyResponse]:
    keys = await auth_service.list_api_keys(current_user.id)
    return [ApiKeyResponse.model_validate(k) for k in keys]


@router.put("/{api_key_id}/revoke", status_code=status.HTTP_204_NO_CONTENT, summary="Revoke an API key")
async def revoke_api_key(
    api_key_id: Annotated[UUID, Path(description="API Key ID (UUID)")],
    current_user: CurrentUser,
    auth_service: AuthServiceDep,
) -> None:
    revoked = await auth_service.revoke_api_key(api_key_id, current_user.id)
    if not revoked:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API Key not found")


@router.delete("/{api_key_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete an API key")
async def delete_api_key(
    api_key_id: Annotated[UUID, Path(description="API Key ID (UUID)")],
    current_user: CurrentUser,
    auth_service: AuthServiceDep,
) -> None:
    deleted = await auth_service.delete_api_key(api_key_id, current_user.id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API Key not found")
