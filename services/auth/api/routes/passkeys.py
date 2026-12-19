"""
Passkey management endpoints

Mounted at /api/v1/passkeys, the same paths as the Go backend (docs/api/contract.yaml).
Signing in with a passkey lives with the other logins, under /api/v1/auth/passkey.
"""

from typing import Annotated
from uuid import UUID

from fastapi import Path, status

from app.http.routing import api_router
from services.auth.api.dependencies import CurrentUser, PasskeyServiceDep
from services.auth.schemas import PasskeyOptionsResponse, PasskeyResponse, RegisterPasskeyRequest

router = api_router()


@router.post(
    "/registration/options",
    summary="Get options for creating a passkey",
    description=(
        "Returns the WebAuthn options to pass to navigator.credentials.create() "
        "(PublicKeyCredential.parseCreationOptionsFromJSON). Submit the created credential within a few minutes."
    ),
)
async def begin_passkey_registration(
    current_user: CurrentUser, passkey_service: PasskeyServiceDep
) -> PasskeyOptionsResponse:
    return PasskeyOptionsResponse(publicKey=await passkey_service.begin_registration(current_user))


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    summary="Register a passkey",
    description="Verifies the credential the browser created and adds it to the current user's passkeys.",
)
async def register_passkey(
    req: RegisterPasskeyRequest,
    current_user: CurrentUser,
    passkey_service: PasskeyServiceDep,
) -> PasskeyResponse:
    passkey = await passkey_service.finish_registration(current_user, req.name, req.credential)
    return PasskeyResponse.model_validate(passkey)


@router.get("", summary="List passkeys")
async def list_passkeys(current_user: CurrentUser, passkey_service: PasskeyServiceDep) -> list[PasskeyResponse]:
    passkeys = await passkey_service.list_passkeys(current_user.id)
    return [PasskeyResponse.model_validate(passkey) for passkey in passkeys]


@router.delete("/{passkey_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete a passkey")
async def delete_passkey(
    passkey_id: Annotated[UUID, Path(description="Passkey ID (UUID)")],
    current_user: CurrentUser,
    passkey_service: PasskeyServiceDep,
) -> None:
    await passkey_service.delete_passkey(current_user.id, passkey_id)
