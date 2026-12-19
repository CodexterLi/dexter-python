"""
Log event formatting utilities

Provides a unified log box format for event logs (gRPC, Stream, API, etc.).

Usage example:
    from app.core.log_events import build_log_box

    logger.info(
        build_log_box(
            "gRPC request: StoreEncryptedKey",
            {"user_id": 123, "wallet_address": "0x..."},
        )
    )

Spec: .claude/rules/log-events.md
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

# Sensitive fields - values for these keys are automatically masked
SENSITIVE_FIELDS: set[str] = {
    "encrypted_key",
    "private_key",
    "secret",
    "password",
    "token",
    "api_key",
    "api_secret",
}


def build_log_box(
    title: str,
    fields: dict[str, Any],
    *,
    success: bool | None = None,
    mask_fields: set[str] | None = None,
    field_width: int = 18,
) -> str:
    """
    Build a formatted log box.

    ASCII-bordered log format modeled on the Go codebase style. Fields whose names
    appear in mask_fields (defaults to SENSITIVE_FIELDS) are automatically masked.

    Example:
        >>> build_log_box("gRPC request: Test", {"user_id": 123}, success=True)
        ╔════...════╗
        ║ [2026-01-28 10:30:00] gRPC request: Test (success)
        ╠════...════╣
        ║ user_id:           123
        ╚════...════╝
    """
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    status = ""
    if success is not None:
        status = " (success)" if success else " (failure)"

    mask_set = mask_fields if mask_fields is not None else SENSITIVE_FIELDS

    lines = [
        "",
        "╔══════════════════════════════════════════════════════════════════════════════╗",
        f"║ [{timestamp}] {title}{status}",
        "╠══════════════════════════════════════════════════════════════════════════════╣",
    ]

    for key, value in fields.items():
        # Mask sensitive fields - show only a few leading/trailing characters
        if key in mask_set and value:
            value = mask_sensitive(str(value))
        lines.append(f"║ {key + ':':<{field_width}} {value}")

    lines.append("╚══════════════════════════════════════════════════════════════════════════════╝")

    return "\n".join(lines)


def mask_sensitive(value: str, visible_chars: int = 8) -> str:
    """
    Mask sensitive data, keeping only the first and last visible_chars characters.

    Example:
        >>> mask_sensitive("abcdefghijklmnopqrstuvwxyz")
        'abcdefgh...stuvwxyz (len=26)'
    """
    if len(value) <= visible_chars * 2:
        return "*" * len(value)
    return f"{value[:visible_chars]}...{value[-visible_chars:]} (len={len(value)})"
