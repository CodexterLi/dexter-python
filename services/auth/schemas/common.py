"""
Response schemas of the key set and the API info
"""

from typing import Literal

from pydantic import BaseModel, Field


class JWK(BaseModel):
    """One Ed25519 public key (RFC 8037)."""

    kty: Literal["OKP"] = Field(description="Key type")
    crv: Literal["Ed25519"] = Field(description="Curve")
    x: str = Field(description="The public key, base64url without padding")
    kid: str = Field(description="Key ID: the RFC 7638 thumbprint of the key, matching the token header")
    use: Literal["sig"] = Field(description="Key use")
    alg: Literal["EdDSA"] = Field(description="Signature algorithm")


class JWKSResponse(BaseModel):
    """JWK Set (RFC 7517) of the keys tokens are verified with."""

    keys: list[JWK] = Field(description="Public keys; during a key rotation both the new and the old one")


class ApiInfoResponse(BaseModel):
    """Service info response."""

    name: str = Field(description="Service name")
    version: str = Field(description="Service version")
    description: str = Field(description="Service description")
