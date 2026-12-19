"""
TOTP two-factor authentication module
"""

import base64

import pyotp
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from app.config.settings import settings as kernel_settings
from app.core.logging import logger
from services.auth.config import settings


def _get_encryption_key() -> bytes:
    """Derive a Fernet encryption key from SECRET_KEY"""
    salt = settings.TOTP_ENCRYPTION_SALT.encode()
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=100000,
    )
    return base64.urlsafe_b64encode(kdf.derive(kernel_settings.SECRET_KEY.encode()))


def encrypt_totp_secret(secret: str) -> str:
    """Encrypt a TOTP secret"""
    try:
        f = Fernet(_get_encryption_key())
        encrypted = f.encrypt(secret.encode())
        return base64.urlsafe_b64encode(encrypted).decode()
    except Exception as e:
        logger.error(f"Failed to encrypt TOTP secret: {e}")
        raise


def decrypt_totp_secret(encrypted_secret: str) -> str:
    """Decrypt a TOTP secret"""
    try:
        f = Fernet(_get_encryption_key())
        encrypted_bytes = base64.urlsafe_b64decode(encrypted_secret.encode())
        return f.decrypt(encrypted_bytes).decode()
    except Exception as e:
        logger.error(f"Failed to decrypt TOTP secret: {e}")
        raise


def generate_totp_secret() -> str:
    """Generate a TOTP secret"""
    return pyotp.random_base32()


def verify_totp(secret: str, token: str) -> bool:
    """Verify a TOTP token"""
    try:
        # Try to decrypt; on failure treat the secret as plaintext (backward compatibility)
        try:
            decrypted = decrypt_totp_secret(secret)
        except Exception:
            decrypted = secret

        return pyotp.TOTP(decrypted).verify(token)
    except Exception as e:
        logger.error(f"Failed to verify TOTP: {e}")
        return False


def get_totp_uri(secret: str, username: str) -> str:
    """Get the TOTP provisioning URI (for QR code generation)"""
    return pyotp.TOTP(secret).provisioning_uri(name=username, issuer_name=settings.TOTP_ISSUER)
