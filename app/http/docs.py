"""
API documentation entry points

Keeps the default FastAPI Swagger UI (`/docs`) and additionally serves Scalar API Reference (`/scalar`).
Also corrects the generated OpenAPI schema where FastAPI's defaults differ from what this API answers:
validation failures (400 with the shared error body) and fields that have no value (omitted, never null).
"""

from typing import Any

from fastapi import FastAPI
from scalar_fastapi import get_scalar_api_reference
from starlette.responses import HTMLResponse

from app.core.errors import ERROR_INFO_TYPE

SCALAR_DOCS_PATH = "/scalar"

# The error body every failure returns (app.core.responses.error): Google's API error
# model (AIP-193). Its shape is part of the contract shared with the Go backends
# (docs/api/contract.yaml).
ERROR_SCHEMAS: dict[str, dict[str, Any]] = {
    "ErrorInfo": {
        "type": "object",
        "title": "ErrorInfo",
        "description": "google.rpc.ErrorInfo: the stable identity of an error",
        "required": ["@type", "reason", "domain"],
        "properties": {
            "@type": {"type": "string", "enum": [ERROR_INFO_TYPE]},
            "reason": {
                "type": "string",
                "description": "Specific cause in UPPER_SNAKE_CASE; clients branch and key translations on it",
            },
            "domain": {"type": "string", "description": "The system the reason belongs to"},
        },
    },
    "ErrorDetail": {
        "type": "object",
        "title": "ErrorDetail",
        "required": ["code", "message", "status", "details"],
        "properties": {
            "code": {"type": "integer", "description": "HTTP status code, the same as the response status line"},
            "message": {"type": "string", "description": "Developer-facing explanation, in English"},
            "status": {"type": "string", "description": "Canonical status (google.rpc.Code name), e.g. NOT_FOUND"},
            "details": {
                "type": "array",
                "description": "Machine-readable details; always carries one ErrorInfo",
                "items": {"$ref": "#/components/schemas/ErrorInfo"},
            },
        },
    },
    "ErrorResponse": {
        "type": "object",
        "title": "ErrorResponse",
        "required": ["error"],
        "properties": {"error": {"$ref": "#/components/schemas/ErrorDetail"}},
    },
}

_BAD_REQUEST_RESPONSE: dict[str, Any] = {
    "description": "Bad request: the path, query or body failed validation",
    "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorResponse"}}},
}


def document_validation_errors(schema: dict[str, Any]) -> None:
    """Make the generated schema describe how request validation failures are answered.

    FastAPI documents them as 422 with its own HTTPValidationError body, but this API
    answers 400 with the shared error body (see app.core.exceptions).
    """
    for path_item in schema.get("paths", {}).values():
        for operation in path_item.values():
            responses = operation.get("responses") if isinstance(operation, dict) else None
            if responses and responses.pop("422", None) is not None:
                responses.setdefault("400", _BAD_REQUEST_RESPONSE)

    schemas = schema.setdefault("components", {}).setdefault("schemas", {})
    schemas.pop("HTTPValidationError", None)
    schemas.pop("ValidationError", None)
    schemas.update(ERROR_SCHEMAS)


def _collect_refs(node: Any, found: set[str]) -> None:
    """Collect the component schema names referenced anywhere under `node`."""
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
            found.add(ref.rsplit("/", 1)[-1])
        for value in node.values():
            _collect_refs(value, found)
    elif isinstance(node, list):
        for item in node:
            _collect_refs(item, found)


def _with_nested(names: set[str], schemas: dict[str, Any]) -> set[str]:
    """Add the schemas the given ones reference, transitively."""
    seen: set[str] = set()
    pending = list(names)
    while pending:
        name = pending.pop()
        if name in seen or name not in schemas:
            continue
        seen.add(name)
        nested: set[str] = set()
        _collect_refs(schemas[name], nested)
        pending.extend(nested)
    return seen


def document_omitted_fields(schema: dict[str, Any]) -> None:
    """Make response schemas say what responses do with a field that has no value.

    Responses leave such a field out (app.http.routing.ContractRoute), but Pydantic
    documents `X | None` as "X or null". For schemas used only in responses, drop the
    null alternative so the field reads as optional and never null. Schemas that
    are also accepted in requests keep it: a client may still send null there.
    """
    schemas = schema.get("components", {}).get("schemas", {})
    in_requests: set[str] = set()
    in_responses: set[str] = set()
    for path_item in schema.get("paths", {}).values():
        for operation in path_item.values():
            if not isinstance(operation, dict):
                continue
            _collect_refs(operation.get("requestBody"), in_requests)
            _collect_refs(operation.get("parameters"), in_requests)
            _collect_refs(operation.get("responses"), in_responses)

    response_only = _with_nested(in_responses, schemas) - _with_nested(in_requests, schemas)
    for name in response_only:
        for prop in schemas[name].get("properties", {}).values():
            variants = prop.get("anyOf")
            if not isinstance(variants, list) or {"type": "null"} not in variants:
                continue
            rest = [variant for variant in variants if variant != {"type": "null"}]
            del prop["anyOf"]
            if prop.get("default", ...) is None:
                del prop["default"]
            if len(rest) == 1:
                for key, value in rest[0].items():
                    prop.setdefault(key, value)
            else:
                prop["anyOf"] = rest


def register_api_docs(app: FastAPI) -> None:
    """Register additional API documentation entry points."""

    @app.get(SCALAR_DOCS_PATH, include_in_schema=False)
    async def scalar_html() -> HTMLResponse:
        return get_scalar_api_reference(
            openapi_url=app.openapi_url,
            title=f"{app.title} API Docs",
            telemetry=False,
        )

    generate_openapi = app.openapi

    def openapi_with_error_responses() -> dict[str, Any]:
        # FastAPI caches the schema on the app; rewrite it once, when it is first built.
        first_build = app.openapi_schema is None
        schema = generate_openapi()
        if first_build:
            document_validation_errors(schema)
            document_omitted_fields(schema)
        return schema

    # Replacing app.openapi is how FastAPI customises the schema; mypy refuses an assignment
    # to a method, so the instance attribute that shadows it is set directly.
    vars(app)["openapi"] = openapi_with_error_responses
