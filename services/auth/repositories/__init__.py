"""
Repository package

Contains the data-access-layer repository classes.
"""

from services.auth.repositories.user_repository import UserRepository

__all__ = [
    "UserRepository",
]
