"""Symmetric encryption of stored credentials (app.core.security.encryption)."""

import pytest

from app.config.settings import settings
from app.core.security.encryption import KEY_VERSION, CredentialCipher, DecryptionError

SECRET = "sk-live-0123456789"


def test_round_trip_with_the_configured_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "SECRET_KEY", "k" * 32)
    cipher = CredentialCipher()

    ciphertext = cipher.encrypt(SECRET)

    assert SECRET not in ciphertext
    assert cipher.decrypt(ciphertext) == SECRET
    # A second cipher built from the same settings reads it: the key depends on SECRET_KEY alone.
    assert CredentialCipher().decrypt(ciphertext) == SECRET
    assert cipher.version == KEY_VERSION == "v1"


def test_explicit_key_material_and_version_win_over_the_settings() -> None:
    cipher = CredentialCipher(key_material="another key", version="v2")

    assert cipher.version == "v2"
    assert cipher.decrypt(cipher.encrypt(SECRET)) == SECRET


@pytest.mark.parametrize("ciphertext", ["", "not-a-fernet-token", None], ids=["empty", "garbage", "other-key"])
def test_what_cannot_be_decrypted_raises_a_stable_error(ciphertext: str | None) -> None:
    cipher = CredentialCipher(key_material="the right key")
    if ciphertext is None:
        ciphertext = CredentialCipher(key_material="a different key").encrypt(SECRET)

    with pytest.raises(DecryptionError, match="Credential decryption failed"):
        cipher.decrypt(ciphertext)
