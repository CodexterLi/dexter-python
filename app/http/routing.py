"""
Router building blocks shared by every route module
"""

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter
from fastapi.routing import APIRoute


class ContractRoute(APIRoute):
    """Route whose JSON response leaves out fields that have no value.

    The contract shared with the Go backends (docs/api/contract.yaml) says an
    optional field without a value is omitted from the response, never sent as
    null, which is what Go's `omitempty` produces. FastAPI would serialize None
    as null, so every route is created with response_model_exclude_none on.
    """

    def __init__(self, path: str, endpoint: Callable[..., Any], **kwargs: Any) -> None:
        kwargs["response_model_exclude_none"] = True
        super().__init__(path, endpoint, **kwargs)


def api_router(**kwargs: Any) -> APIRouter:
    """Create a router whose routes follow the shared response contract.

    Use it instead of APIRouter() in every route module of every service
    (tests/test_architecture.py checks that no route is created any other way).
    """
    return APIRouter(route_class=ContractRoute, **kwargs)
