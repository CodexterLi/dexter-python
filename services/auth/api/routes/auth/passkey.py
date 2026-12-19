"""
Passkey sign-in endpoints
"""

from fastapi import Depends, Response

from app.http.routing import api_router
from services.auth.api.dependencies import PasskeyServiceDep, limit_auth_requests
from services.auth.schemas import PasskeyLoginResponse, PasskeyOptionsResponse, PasskeySignInRequest
from services.auth.security import set_access_token_cookie, set_refresh_token_cookie

router = api_router()


@router.post(
    "/passkey/options",
    summary="Get options for signing in with a passkey",
    description=(
        "Returns the WebAuthn options to pass to navigator.credentials.get() "
        "(PublicKeyCredential.parseRequestOptionsFromJSON). No user is named: the passkey identifies its owner."
    ),
    dependencies=[Depends(limit_auth_requests)],
)
async def begin_passkey_sign_in(passkey_service: PasskeyServiceDep) -> PasskeyOptionsResponse:
    return PasskeyOptionsResponse(publicKey=await passkey_service.begin_sign_in())


@router.post(
    "/passkey/login",
    summary="Sign in with a passkey",
    description="Verifies the assertion the browser produced and starts a session for the passkey's user.",
    dependencies=[Depends(limit_auth_requests)],
)
async def passkey_login(
    response: Response,
    req: PasskeySignInRequest,
    passkey_service: PasskeyServiceDep,
) -> PasskeyLoginResponse:
    user, tokens = await passkey_service.finish_sign_in(req.credential)

    set_access_token_cookie(response, tokens["access_token"])
    set_refresh_token_cookie(response, tokens["refresh_token"])

    return PasskeyLoginResponse(user_id=user.id, wallet_address=user.wallet_address)
