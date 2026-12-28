import ast
import importlib
import re
import tomllib
from collections.abc import Iterator
from importlib.util import resolve_name
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from fastapi import FastAPI, status
from fastapi.routing import APIRoute, iter_route_contexts
from fastapi.testclient import TestClient
from starlette.routing import WebSocketRoute

from app.api.dependencies import API_PREFIX, limit_api_requests
from app.api.docs import SCALAR_DOCS_PATH, register_api_docs
from app.api.routing import ContractRoute
from app.config.settings import Settings as KernelSettings
from app.core.request_id import RequestIDMiddleware
from app.core.time import utc_now

if TYPE_CHECKING:
    from sqlalchemy.orm import DeclarativeBase

SERVICES = sorted(path.parent.name for path in Path("services").glob("*/main.py"))
SERVICES_WITH_MODELS = sorted(path.parent.parent.name for path in Path("services").glob("*/models/__init__.py"))

_CJK = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf\u3000-\u303f\uff00-\uffef]")
_DOCS_PATH = re.compile(r"docs/[^\s\"'`)>]+")
_LOG_METHODS = frozenset({"trace", "debug", "info", "success", "warning", "error", "critical", "exception", "log"})
_PYJWT_OPERATIONS = frozenset({"encode", "decode", "get_unverified_header"})
_PYJWT_ALLOWED_FILES = frozenset(
    {
        Path("app/core/security/jwt.py"),
        Path("services/auth/security/tokens.py"),
    }
)


def _is_type_checking_guard(node: ast.expr) -> bool:
    return (isinstance(node, ast.Name) and node.id == "TYPE_CHECKING") or (
        isinstance(node, ast.Attribute) and node.attr == "TYPE_CHECKING"
    )


def _imports(path: Path, *, include_type_checking: bool = True) -> Iterator[tuple[int, str]]:
    """(line, module) of every import in a file, relative ones resolved."""
    package = ".".join(path.parent.parts)
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))

    def visit(node: ast.AST) -> Iterator[tuple[int, str]]:
        if not include_type_checking and isinstance(node, ast.If) and _is_type_checking_guard(node.test):
            for stmt in node.orelse:
                yield from visit(stmt)
            return
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            module = resolve_name("." * node.level + (node.module or ""), package)
            yield node.lineno, module
            for alias in node.names:
                yield node.lineno, f"{module}.{alias.name}"
        for child in ast.iter_child_nodes(node):
            yield from visit(child)

    yield from visit(tree)


def _has_dependency(dependant: Any, target: Any) -> bool:
    if dependant.call is target:
        return True
    return any(_has_dependency(child, target) for child in dependant.dependencies)


def test_scalar_docs_route_is_registered_outside_openapi_schema() -> None:
    app = FastAPI(title="Test API")
    register_api_docs(app)

    response = TestClient(app).get(SCALAR_DOCS_PATH)

    assert response.status_code == 200
    assert "Scalar" in response.text
    assert SCALAR_DOCS_PATH not in app.openapi()["paths"]


def test_openapi_schema_includes_request_and_response_descriptions() -> None:
    from services.auth.main import app

    openapi = app.openapi()
    schemas = openapi["components"]["schemas"]

    assert schemas["LoginRequest"]["properties"]["username"]["description"] == "Username"
    assert schemas["TokenResponse"]["properties"]["expires_in"]["description"] == "Access token lifetime in seconds"
    assert openapi["paths"]["/api/v1/auth/login"]["post"]["responses"]["200"]["content"]["application/json"]["schema"][
        "$ref"
    ].endswith("/TokenResponse")


def test_core_mechanism_helpers() -> None:
    assert utc_now().tzinfo is not None


def test_core_mechanism_modules_are_stdlib_only() -> None:
    # Mechanism helpers must stay stdlib-only so a future service can copy them
    # in (or lift them to packages/common) without pulling extra dependencies.
    import sys

    allowed = set(sys.stdlib_module_names)
    for path in (Path("app/core/time.py"),):
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped.startswith("import "):
                module = stripped.removeprefix("import ").split()[0]
            elif stripped.startswith("from "):
                module = stripped.removeprefix("from ").split()[0]
            else:
                continue
            top_level = module.split(".")[0]
            assert top_level in allowed, f"{path} imports {module}; mechanism modules must stay stdlib-only"


@pytest.mark.parametrize("service", SERVICES_WITH_MODELS)
def test_primary_keys_use_uuid7_application_defaults(service: str) -> None:
    import uuid

    from sqlalchemy import Uuid

    base: type[DeclarativeBase] = importlib.import_module(f"services.{service}.models").Base
    for model in (mapper.class_ for mapper in base.registry.mappers):
        column = model.__table__.c.id
        assert isinstance(column.type, Uuid), f"{model.__name__}.id must be a UUID column"
        default = column.default
        assert default is not None, f"{model.__name__}.id must have an application-side default"
        assert default.is_callable
        generated = default.arg(None)
        assert isinstance(generated, uuid.UUID)
        assert generated.version == 7, f"{model.__name__}.id must default to a time-ordered UUIDv7"


def test_api_and_worker_are_independent_entrypoints() -> None:
    # Each factory is private to its own package. The rest of the kernel cannot import either.
    for path in Path("app").rglob("*.py"):
        for line, name in _imports(path):
            target = tuple(name.split(".", 2)[:2])
            if target in (("app", "api"), ("app", "worker")):
                assert path.parts[:2] == target, f"{path}:{line} must not import {name}"


def test_kernel_never_imports_a_service() -> None:
    # app/ is the shared kernel: every service builds on it, so it knows none of them.
    for path in Path("app").rglob("*.py"):
        for line, name in _imports(path):
            assert name.split(".")[0] != "services", f"{path}:{line} imports {name}; the kernel knows no service"


def test_services_never_import_each_other() -> None:
    # A service reaches another over HTTP or Redis Streams, never through its code.
    for path in Path("services").rglob("*.py"):
        service = path.relative_to("services").parts[0]
        for line, name in _imports(path):
            parts = name.split(".")
            assert parts[0] != "services" or len(parts) < 2 or parts[1] == service, (
                f"{path}:{line} imports {name}; services do not import each other"
            )


def test_a_service_shared_layers_never_import_its_entrypoints() -> None:
    # A service's API (main.py, api/) and its worker (worker.py) both call into the layers
    # below them; those layers import neither, nor does the API import the worker.
    for service in SERVICES:
        root = Path("services", service)
        for path in root.rglob("*.py"):
            relative = path.relative_to(root).parts
            in_api = relative[0] in ("api", "main.py")
            for line, name in _imports(path):
                parts = name.split(".")
                if parts[:2] != ["services", service] or len(parts) < 3:
                    continue
                assert parts[2] not in ("main", "worker"), (
                    f"{path}:{line} imports {name}; nothing imports a service's entrypoints"
                )
                if parts[2] == "api":
                    assert in_api, f"{path}:{line} imports {name}; only the service's API uses its api package"


@pytest.mark.parametrize("service", SERVICES)
def test_every_route_of_every_service_follows_the_shared_response_contract(service: str) -> None:
    app = importlib.import_module(f"services.{service}.main").app
    for context in iter_route_contexts(app.routes):
        if isinstance(context.route, APIRoute) and context.include_in_schema:
            assert isinstance(context.route, ContractRoute), f"{service}: {context.path}"


def test_each_business_service_has_a_path_prefix_of_its_own() -> None:
    # The reverse proxy sends a request to a service by its path: /api/v1/<service>/...
    # The auth service keeps the paths it has always had and gets everything else.
    for service in SERVICES:
        if service == "auth":
            continue
        app = importlib.import_module(f"services.{service}.main").app
        paths = [path for path in app.openapi()["paths"] if path != "/health"]
        outside = [path for path in paths if not path.startswith(f"/api/v1/{service}/")]
        assert outside == [], f"{service} serves paths outside /api/v1/{service}/: {outside}"


@pytest.mark.parametrize("service", SERVICES_WITH_MODELS)
def test_each_service_has_models_of_its_own(service: str) -> None:
    # Its Base's metadata is what `make migration SERVICE=<name>` compares with the database:
    # shared with another service, autogenerate would offer to drop that service's tables.
    base = importlib.import_module(f"services.{service}.models").Base
    others = [importlib.import_module(f"services.{other}.models").Base for other in SERVICES_WITH_MODELS]
    assert [other.metadata is base.metadata for other in others].count(True) == 1


def test_each_service_migrations_are_one_branch_with_one_head() -> None:
    # Each service's revisions are a branch labelled with its name, in its own directory,
    # listed in version_locations. Two revisions on the same parent (two branches merged
    # without `alembic merge`) leave a service with two heads, and `make migration` no
    # longer knows where to add the next one. Procrastinate's revisions are a branch of their own.
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    locations = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))["tool"]["alembic"][
        "version_locations"
    ]
    with_revisions = sorted(path.parent.parent.name for path in Path("services").glob("*/migrations/versions"))
    for service in with_revisions:
        assert f"%(here)s/services/{service}/migrations/versions" in locations, f"{service} is not in version_locations"

    scripts = ScriptDirectory.from_config(Config(toml_file="pyproject.toml"))
    heads: dict[str, str] = {}
    for head in scripts.get_heads():
        if head.startswith("procrastinate_"):
            continue
        revision = scripts.get_revision(head)
        assert revision is not None
        service = Path(revision.path).parts[-4]
        assert service not in heads, f"the migrations of {service} have two heads: {heads[service]}, {head}"
        heads[service] = head
        labels = {label for rev in scripts.iterate_revisions(head, "base") for label in rev.branch_labels}
        assert service in labels, f"the branch of {service} is not labelled {service!r}"
    assert sorted(heads) == with_revisions


def test_migrations_never_create_tables_from_the_models_at_runtime() -> None:
    # The schema is Alembic's: create_all would build a table no revision has, and
    # the next autogenerate would not see it as new.
    for package in ("app", "services", "scripts"):
        for path in Path(package).rglob("*.py"):
            assert "create_all" not in path.read_text(encoding="utf-8"), f"{path} creates tables outside Alembic"


def test_migrations_use_app_generated_uuid_primary_keys() -> None:
    for path in Path("services").glob("*/migrations/versions/*.py"):
        content = path.read_text(encoding="utf-8")
        for marker in ("SERIAL", "sa.Identity", "autoincrement=True", "sa.BigInteger(), nullable=False, primary_key"):
            assert marker not in content, f"{path} has {marker}; primary keys are app-generated UUIDv7"


def test_code_does_not_strip_timezones_from_datetimes() -> None:
    # Every DateTime column is TIMESTAMPTZ. A naive datetime sent to one is read by the
    # driver as host-local time, so stripping tzinfo silently shifts the stored instant
    # by the host's UTC offset. Use app.core.time.utc_now() instead.
    for package in ("app", "services", "scripts"):
        for path in Path(package).rglob("*.py"):
            content = path.read_text(encoding="utf-8")
            assert "replace(tzinfo=None)" not in content, f"{path} strips tzinfo; keep datetimes timezone-aware"


@pytest.mark.parametrize("service", SERVICES)
def test_route_functions_have_no_docstrings(service: str) -> None:
    # OpenAPI copy belongs in decorator arguments (summary=/description=) so there is a
    # single source of truth; route docstrings duplicate or leak implementation details.
    app = importlib.import_module(f"services.{service}.main").app
    for context in iter_route_contexts(app.routes):
        if not isinstance(context.route, (APIRoute, WebSocketRoute)):
            continue
        endpoint = context.endpoint
        if endpoint is None or not getattr(endpoint, "__module__", "").startswith(("app.", "services.")):
            continue
        assert endpoint.__doc__ is None, (
            f"{service}: {context.path} ({endpoint.__module__}.{endpoint.__qualname__}) must not have a docstring"
        )


def test_intra_service_layering() -> None:
    # Dependencies inside a service flow downward only:
    #   api / worker / consumers -> services -> repositories -> models
    for service in SERVICES:
        root = Path("services", service)
        repo_prefix = f"services.{service}.repositories"
        for path in root.rglob("*.py"):
            top = path.relative_to(root).parts[0]
            for line, name in _imports(path, include_type_checking=False):
                top_pkg = name.split(".", 1)[0]
                if top in ("api", "main.py", "worker.py", "consumers.py", "jobs"):
                    assert top_pkg != "sqlalchemy", f"{path}:{line} imports {name}; keep SQLAlchemy in repositories"
                    assert name != repo_prefix and not name.startswith(f"{repo_prefix}."), (
                        f"{path}:{line} imports {name}; entrypoints must call services, not repositories"
                    )
                elif top == "services":
                    assert top_pkg not in ("fastapi", "starlette"), (
                        f"{path}:{line} imports {name}; services must not depend on FastAPI/Starlette"
                    )
                elif top == "repositories":
                    assert top_pkg not in ("fastapi", "starlette", "httpx", "httpx2", "requests", "redis"), (
                        f"{path}:{line} imports {name}; repositories must stay focused on database access"
                    )
                    assert name != "app.db.redis" and not name.startswith("app.db.redis."), (
                        f"{path}:{line} imports {name}; repositories must not talk to Redis"
                    )


def test_pyjwt_operations_are_confined_to_jwt_modules() -> None:
    # Signing belongs in services/auth/security/tokens.py and verification in app/core/security/jwt.py.
    for package in ("app", "services", "scripts"):
        for path in Path(package).rglob("*.py"):
            if path in _PYJWT_ALLOWED_FILES:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module == "jwt":
                    for alias in node.names:
                        assert alias.name not in _PYJWT_OPERATIONS, (
                            f"{path}:{node.lineno} imports jwt.{alias.name}; use app.core.security.jwt or tokens.py"
                        )
                elif (
                    isinstance(node, ast.Attribute)
                    and isinstance(node.value, ast.Name)
                    and node.value.id == "jwt"
                    and node.attr in _PYJWT_OPERATIONS
                ):
                    raise AssertionError(
                        f"{path}:{node.lineno} accesses jwt.{node.attr}; use app.core.security.jwt or tokens.py"
                    )


def test_kernel_and_service_settings_do_not_overlap_and_non_auth_uses_prefix() -> None:
    kernel_fields = set(KernelSettings.model_fields)
    for service in SERVICES:
        if not Path("services", service, "config.py").exists():
            continue
        service_settings = importlib.import_module(f"services.{service}.config").Settings
        service_fields = set(service_settings.model_fields)
        overlap = kernel_fields & service_fields
        assert not overlap, f"{service} Settings duplicates kernel Settings fields: {sorted(overlap)}"
        if service != "auth":
            expected_prefix = f"{service.upper()}_"
            env_prefix = str(service_settings.model_config.get("env_prefix", ""))
            if env_prefix != expected_prefix:
                unprefixed = sorted(name for name in service_fields if not name.startswith(expected_prefix))
                assert not unprefixed, (
                    f"{service} Settings must use env_prefix={expected_prefix!r} or prefix fields: {unprefixed}"
                )


@pytest.mark.parametrize("service", SERVICES)
def test_every_v1_route_of_every_service_is_rate_limited(service: str) -> None:
    app = importlib.import_module(f"services.{service}.main").app
    openapi_paths = app.openapi()["paths"]
    for context in iter_route_contexts(app.routes):
        if not isinstance(context.route, APIRoute) or not context.path or not context.path.startswith(f"{API_PREFIX}/"):
            continue
        assert _has_dependency(context.dependant, limit_api_requests), (
            f"{service}: {context.path} is missing limit_api_requests (mount with API_ROUTER_OPTIONS)"
        )
        assert status.HTTP_429_TOO_MANY_REQUESTS in context.responses or "429" in context.responses, (
            f"{service}: {context.path} is missing 429 response metadata (mount with API_ROUTER_OPTIONS)"
        )
        if context.include_in_schema:
            for method in context.methods or ():
                operation = openapi_paths[context.path][method.lower()]
                assert "429" in operation["responses"], f"{service}: {method} {context.path} missing 429 in OpenAPI"


@pytest.mark.parametrize("service", SERVICES)
def test_request_id_middleware_is_outermost_on_every_service(service: str) -> None:
    app = importlib.import_module(f"services.{service}.main").app
    assert app.user_middleware, f"{service}: no middleware registered"
    assert app.user_middleware[0].cls is RequestIDMiddleware, (
        f"{service}: RequestIDMiddleware must be registered last (outermost), got {app.user_middleware[0].cls}"
    )


def _is_loguru_call(node: ast.Call) -> bool:
    """Whether this is `logger.error(...)`, or the same behind `logger.opt(...)` or `logger.bind(...)`."""
    if not isinstance(node.func, ast.Attribute) or node.func.attr not in _LOG_METHODS:
        return False
    target: ast.expr = node.func.value
    while isinstance(target, (ast.Call, ast.Attribute)):
        target = target.func if isinstance(target, ast.Call) else target.value
    return isinstance(target, ast.Name) and target.id == "logger"


def test_log_calls_never_format_a_finished_message() -> None:
    # loguru runs str.format on the message as soon as the call carries any other argument, so braces
    # in an f-string's values (an exception text, a dict) make the log call itself raise. exc_info is
    # such an argument too: it belongs to the standard library, and loguru writes no traceback for it.
    for package in ("app", "services", "scripts"):
        for path in Path(package).rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
                if not isinstance(node, ast.Call) or not _is_loguru_call(node):
                    continue
                position = 1 if getattr(node.func, "attr", None) == "log" else 0  # log(level, message)
                message, values = node.args[position : position + 1], node.args[position + 1 :]
                assert all(keyword.arg != "exc_info" for keyword in node.keywords), (
                    f"{path}:{node.lineno} passes exc_info to loguru; use logger.opt(exception=e)"
                )
                if values or node.keywords:
                    assert not any(isinstance(part, ast.JoinedStr) for arg in message for part in ast.walk(arg)), (
                        f"{path}:{node.lineno} passes arguments with an f-string; use one or the other"
                    )


def test_code_outside_docs_is_english_only() -> None:
    # Everything outside docs/ is in English; paths pointing into docs/ are allowed because docs/ filenames are Chinese.
    ignored: tuple[Path, ...] = (
        Path("scripts/new_project.py"),  # scaffold-only
    )
    for package in ("app", "services", "scripts", "migrations"):
        for suffix in ("*.py", "*.md"):
            for path in sorted(Path(package).rglob(suffix)):
                if path in ignored:
                    continue
                for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                    cleaned = _DOCS_PATH.sub("", line)
                    assert not _CJK.search(cleaned), f"{path}:{line_no} contains non-English CJK text: {line.strip()}"
