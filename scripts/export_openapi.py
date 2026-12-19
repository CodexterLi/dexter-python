#!/usr/bin/env python3
"""Export the OpenAPI definition of a web application to a file, without starting it.

    export_openapi.py <module:attribute> <output.json>

Run it from the service's directory, with the service's own interpreter, so
that the import finds the application and what it depends on:

    uv run python scripts/export_openapi.py \
        services.auth.main:app docs/api/客户端/openapi.json

It works for any application object with an `openapi()` method: FastAPI, and
what is built on it. `<attribute>` may also be a factory, a function that
returns the application. Nothing is started: no server, no startup hooks.

The output is stable (sorted keys), so exporting again without a change in the
code changes nothing, and a change in the code shows up as a readable diff.

Copy this file into the project's scripts/ and call it from the Makefile: the
project then regenerates its definition without depending on the skill.
Standard library only, apart from the application it imports.
"""

from __future__ import annotations

import importlib
import inspect
import json
import os
import sys
from pathlib import Path
from typing import Any

OPERATIONS = {"get", "post", "put", "patch", "delete", "head", "options"}


def load(target: str) -> Any:
    """The application `module:attribute` names, imported from the current directory."""
    module_name, separator, attribute = target.partition(":")
    if not separator or not module_name or not attribute:
        sys.exit(f"{target!r}: name the application as <module>:<attribute>, e.g. services.auth.main:app")

    sys.path.insert(0, os.getcwd())
    application = getattr(importlib.import_module(module_name), attribute, None)
    if application is None:
        sys.exit(f"{module_name} has no attribute {attribute!r}")
    if not hasattr(application, "openapi") and inspect.isfunction(application):
        application = application()  # An application factory.
    if not hasattr(application, "openapi"):
        sys.exit(f"{target} has no openapi() method: this script exports FastAPI applications")
    return application


def main() -> int:
    if len(sys.argv) != 3:
        sys.exit("usage: export_openapi.py <module:attribute> <output.json>")

    schema = load(sys.argv[1]).openapi()
    output = Path(sys.argv[2]).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(schema, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    paths = schema.get("paths", {})
    operations = sum(1 for item in paths.values() for method in item if method.lower() in OPERATIONS)
    schemas = len(schema.get("components", {}).get("schemas", {}))
    print(f"exported {output}: {len(paths)} paths, {operations} operations, {schemas} schemas")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
