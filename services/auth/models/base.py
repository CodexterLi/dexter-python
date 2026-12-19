"""Base of the authentication service's models.

Its metadata holds the service's tables and nothing else: it is what
`make migration SERVICE=auth` compares with the database.
"""

from sqlalchemy.orm import DeclarativeBase

from app.core.time import utc_now


class Base(DeclarativeBase):
    """Declarative base of the auth service's models."""


__all__ = ["Base", "utc_now"]
