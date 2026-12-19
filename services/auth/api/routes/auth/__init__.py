"""
Auth module

Split by feature:
- login.py: login, logout, token refresh
- register.py: user registration
- totp.py: TOTP two-factor authentication
- profile.py: user profile
- wallet.py: wallet login
- passkey.py: passkey sign-in
"""

from app.http.routing import api_router
from services.auth.api.routes.auth import login, passkey, profile, register, totp, wallet

# Create the auth router
router = api_router()

# Include all sub-routers
router.include_router(login.router)
router.include_router(register.router)
router.include_router(totp.router)
router.include_router(profile.router)
router.include_router(wallet.router)
router.include_router(passkey.router)
