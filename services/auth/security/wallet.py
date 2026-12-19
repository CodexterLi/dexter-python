"""
Wallet sign-in module

Supports signing in with EVM-compatible wallets (MetaMask, etc.): the Sign-In
with Ethereum message (EIP-4361) the wallet is asked to sign, and the EIP-191
signature check, done with eth_account.
"""

import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime

from eth_account.messages import encode_defunct
from web3 import Web3

# A 20-byte address in hex, with or without the 0x prefix, in any letter case.
_HEX_ADDRESS = re.compile(r"(?:0[xX])?([0-9a-fA-F]{40})")

# Starts the line of a sign-in message that carries its nonce.
_SIGN_IN_NONCE_PREFIX = "Nonce: "


def generate_nonce() -> str:
    """Generate a 32-byte random nonce"""
    return secrets.token_hex(32)


def checksum_address(address: str) -> str:
    """Return an address in EIP-55 mixed-case checksum form.

    That is the form wallets display and Sign-In with Ethereum messages must carry.

    Raises:
        ValueError: `address` is not a 20-byte hex address.
    """
    match = _HEX_ADDRESS.fullmatch(address)
    if match is None:
        raise ValueError("Not a valid EVM address")
    return Web3.to_checksum_address("0x" + match.group(1).lower())


@dataclass(frozen=True)
class SignInMessage:
    """A Sign-In with Ethereum message (EIP-4361).

    It is the text a wallet shows its user and signs to prove control of an
    address. Unlike an opaque string, the wallet can parse it, show the site and
    the purpose, and warn when the site asking for the signature is not the one
    named in it.
    """

    domain: str  # host[:port] of the site asking for the signature
    address: str  # the signing address in EIP-55 checksum form
    statement: str  # one line telling the user what they agree to; may be empty
    uri: str  # the origin the signature is for
    chain_id: int  # EIP-155 chain ID shown to the user
    nonce: str  # single-use value binding the signature to one login attempt
    issued_at: datetime  # when the message was issued (timezone-aware)
    expires_at: datetime  # when it stops being accepted (timezone-aware)

    def render(self) -> str:
        """Render the message exactly as EIP-4361 lays it out.

        The layout is what gets signed, so a single different byte is a different message.
        """
        statement = f"{self.statement}\n" if self.statement else ""
        return (
            f"{self.domain} wants you to sign in with your Ethereum account:\n"
            f"{self.address}\n"
            "\n"
            f"{statement}"
            "\n"
            f"URI: {self.uri}\n"
            "Version: 1\n"
            f"Chain ID: {self.chain_id}\n"
            f"{_SIGN_IN_NONCE_PREFIX}{self.nonce}\n"
            f"Issued At: {_rfc3339(self.issued_at)}\n"
            f"Expiration Time: {_rfc3339(self.expires_at)}"
        )


def _rfc3339(moment: datetime) -> str:
    """Format an instant as RFC 3339 in UTC with second precision, e.g. 2026-01-02T03:04:05Z."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def sign_in_nonce(message: str) -> str | None:
    """Return the nonce of a sign-in message as rendered by SignInMessage, or None when it carries none."""
    for line in message.split("\n"):
        if line.startswith(_SIGN_IN_NONCE_PREFIX) and len(line) > len(_SIGN_IN_NONCE_PREFIX):
            return line.removeprefix(_SIGN_IN_NONCE_PREFIX)
    return None


def verify_wallet_signature(wallet_address: str, message: str, signature: str) -> bool:
    """
    Verify a wallet signature.

    Recovers the signer address from the EIP-191 signed message and compares it
    case-insensitively with the expected wallet address. Returns False on any error.
    """
    try:
        w3 = Web3()
        msg = encode_defunct(text=message)
        recovered: str = w3.eth.account.recover_message(msg, signature=signature)
        return recovered.lower() == wallet_address.lower()
    except Exception:
        return False
