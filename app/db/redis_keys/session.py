"""
Redis keys of the login sessions every service checks tokens against

Key structure:
    dexter:auth:session:{session_id}       # One login session (Hash)

services/auth creates, refreshes and ends sessions; every other service only
reads whether one is still alive (app.http.auth). The index of a user's sessions
is UserKeys.sessions (dexter:user:sessions:{user_id}).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.db.redis_keys.base import Namespace, build_key

if TYPE_CHECKING:
    from uuid import UUID

# The field of the session hash that names the session's user.
SESSION_FIELD_USER_ID = "user_id"


class SessionKeys:
    """
    Login session key generators.

    Example:
        >>> from app.db.redis_keys import SessionKeys
        >>> session_key = SessionKeys.session(session_id)
    """

    _NS = Namespace.AUTH.value

    @classmethod
    def session(cls, session_id: UUID) -> str:
        """One login session (Hash); it expires with the refresh token lifetime."""
        return build_key(cls._NS, "session", str(session_id))

    @classmethod
    def session_prefix(cls) -> str:
        """`session` without its argument, for scripts that build session keys from the user's index."""
        return build_key(cls._NS, "session", "")
