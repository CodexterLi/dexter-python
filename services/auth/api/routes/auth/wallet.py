"""
Wallet login endpoints
"""

from fastapi import Depends, HTTPException, Response, status

from app.http.routing import api_router
from services.auth.api.dependencies import AuthServiceDep, limit_auth_requests
from services.auth.schemas import (
    WalletLoginRequest,
    WalletLoginResponse,
    WalletNonceRequest,
    WalletNonceResponse,
)
from services.auth.security import set_access_token_cookie, set_refresh_token_cookie

router = api_router()


@router.post(
    "/wallet/nonce",
    summary="Get wallet sign-in message",
    description=(
        "Returns a Sign-In with Ethereum (EIP-4361) message and the nonce inside it. Have the wallet sign the "
        "message exactly as returned and submit both to the wallet login endpoint. A message works once and "
        "expires after a few minutes."
    ),
    dependencies=[Depends(limit_auth_requests)],
)
async def get_wallet_nonce(
    req: WalletNonceRequest,
    auth_service: AuthServiceDep,
) -> WalletNonceResponse:
    nonce, message = await auth_service.get_wallet_nonce(req.wallet_address)
    return WalletNonceResponse(nonce=nonce, message=message)


@router.post(
    "/wallet/login",
    summary="Wallet login (signature verification + auto-registration)",
    description=(
        "Logs in with the sign-in message issued for this wallet and the wallet's signature of it. "
        "A message is good for one attempt, successful or not; request a new one to try again."
    ),
    dependencies=[Depends(limit_auth_requests)],
)
async def wallet_login(
    response: Response,
    req: WalletLoginRequest,
    auth_service: AuthServiceDep,
) -> WalletLoginResponse:
    try:
        user, tokens = await auth_service.wallet_login(
            wallet_address=req.wallet_address,
            signature=req.signature,
            message=req.message,
        )

        set_access_token_cookie(response, tokens["access_token"])
        set_refresh_token_cookie(response, tokens["refresh_token"])

        return WalletLoginResponse(
            user_id=user.id,
            wallet_address=user.wallet_address,
        )

    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(e),
        ) from None
