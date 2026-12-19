"""
Symmetric encryption utilities

Encrypts secrets the service has to read back later (credentials of third-party
services and the like) before they are stored.
Based on Fernet (AES-128-CBC + HMAC, authenticated encryption); the key is derived
from configured key material via SHA-256.

Key points:
- Key material comes from config (SECRET_KEY); never hardcoded.
- KEY_VERSION names the key in use; store it next to each ciphertext to support future key rotation.
- Decryption failures map to a stable exception without leaking underlying InvalidToken details.
"""

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from app.config.settings import settings

# Version of the key material ciphertexts are written with. Bump it when SECRET_KEY is
# rotated, so a stored version tells which key decrypts a value.
KEY_VERSION = "v1"


class DecryptionError(Exception):
    """Ciphertext cannot be decrypted (key mismatch or corrupted data)"""


def _derive_fernet_key(material: str) -> bytes:
    """Derive a valid Fernet key (32-byte urlsafe base64) from arbitrary string key material"""
    digest = hashlib.sha256(material.encode()).digest()
    return base64.urlsafe_b64encode(digest)


class CredentialCipher:
    """Cipher for encrypting and decrypting credentials"""

    def __init__(self, key_material: str | None = None, version: str | None = None):
        material = key_material or settings.SECRET_KEY
        self._fernet = Fernet(_derive_fernet_key(material))
        self.version = version or KEY_VERSION

    def encrypt(self, plaintext: str) -> str:
        """Encrypt plaintext and return the ciphertext string"""
        return self._fernet.encrypt(plaintext.encode()).decode()

    def decrypt(self, ciphertext: str) -> str:
        """Decrypt ciphertext; raise DecryptionError on failure"""
        try:
            return self._fernet.decrypt(ciphertext.encode()).decode()
        except InvalidToken as exc:
            raise DecryptionError("Credential decryption failed") from exc
