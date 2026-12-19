"""
Wallet login schemas
"""

from uuid import UUID

from pydantic import BaseModel, Field


class WalletNonceRequest(BaseModel):
    """Wallet nonce request."""

    wallet_address: str = Field(min_length=42, max_length=42, description="EVM wallet address")


class WalletLoginRequest(BaseModel):
    """Wallet login request."""

    wallet_address: str = Field(min_length=42, max_length=42, description="EVM wallet address")
    signature: str = Field(description="Wallet signature (EIP-191 personal_sign) of the sign-in message")
    message: str = Field(description="Sign-in message exactly as issued for this wallet")


class WalletNonceResponse(BaseModel):
    """Wallet nonce response."""

    nonce: str = Field(description="Single-use nonce carried by the message")
    message: str = Field(description="Sign-In with Ethereum (EIP-4361) message to be signed by the wallet")


class WalletLoginResponse(BaseModel):
    """Wallet login response."""

    user_id: UUID = Field(description="Logged-in user ID (UUID)")
    wallet_address: str = Field(description="Authenticated wallet address")
