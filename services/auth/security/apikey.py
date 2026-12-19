"""
API key generation and verification module
"""

import secrets

import bcrypt

KEY_PREFIX = "dk_"  # Every API key starts with it
KEY_BYTES = 20  # 40 hex chars
SECRET_BYTES = 32  # 64 hex chars


def generate_api_key() -> str:
    """Generate an API key (prefix + random hex)"""
    return KEY_PREFIX + secrets.token_hex(KEY_BYTES)


def generate_api_secret() -> str:
    """Generate an API secret (random hex)"""
    return secrets.token_hex(SECRET_BYTES)


def hash_secret(secret: str) -> str:
    """Hash an API secret"""
    return bcrypt.hashpw(secret.encode(), bcrypt.gensalt(rounds=12)).decode()


def verify_secret(plain_secret: str, hashed_secret: str) -> bool:
    """Verify an API secret"""
    try:
        return bcrypt.checkpw(plain_secret.encode(), hashed_secret.encode())
    except Exception:
        return False
