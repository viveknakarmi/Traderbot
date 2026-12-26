#!/usr/bin/env python3
"""
Deterministic OpenAPI -> TypeScript contract generator.

Inspects FastAPI's in-process OpenAPI schema (no server required) and generates
`frontend/src/lib/api-types.generated.ts`.

Usage:
  backend/.venv/bin/python scripts/sync-api-types.py         # write/update generated types
  backend/.venv/bin/python scripts/sync-api-types.py --check # fail if generated file is out of sync
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
BACKEND_DIR = ROOT_DIR / "backend"
OUTPUT_PATH = ROOT_DIR / "frontend" / "src" / "lib" / "api-types.generated.ts"

sys.path.insert(0, str(BACKEND_DIR))


def _ts_type(schema: dict[str, Any]) -> str:
    if "$ref" in schema:
        return schema["$ref"].rsplit("/", 1)[-1]
    if "const" in schema:
        return _ts_literal(schema["const"])
    if "enum" in schema:
        return " | ".join(_ts_literal(v) for v in schema["enum"])
    if "anyOf" in schema:
        parts = [_ts_type(sub) for sub in schema["anyOf"]]
        deduped = list(dict.fromkeys(parts))
        return " | ".join(deduped)
    if "oneOf" in schema:
        parts = [_ts_type(sub) for sub in schema["oneOf"]]
        deduped = list(dict.fromkeys(parts))
        return " | ".join(deduped)

    t = schema.get("type")
    if t == "string":
        return "string"
    if t in ("integer", "number"):
        return "number"
    if t == "boolean":
        return "boolean"
    if t == "null":
        return "null"
    if t == "array":
        items = schema.get("items", {})
        inner = _ts_type(items)
        if " | " in inner:
            return f"({inner})[]"
        return f"{inner}[]"
    if t == "object":
        addl = schema.get("additionalProperties")
        if isinstance(addl, dict):
            return f"Record<string, {_ts_type(addl)}>"
        if "properties" in schema:
            return _ts_object(schema)
        return "Record<string, unknown>"
    return "unknown"


def _ts_literal(val: Any) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (int, float)):
        return str(val)
    if val is None:
        return "null"
    escaped = str(val).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _ts_object(schema: dict[str, Any]) -> str:
    props: dict[str, Any] = schema.get("properties", {})
    required = set(schema.get("required", []))
    lines = ["{"]
    for prop_name in sorted(props.keys()):
        opt = "" if prop_name in required else "?"
        lines.append(f"  {prop_name}{opt}: {_ts_type(props[prop_name])};")
    lines.append("}")
    return "\n".join(lines)


def render_typescript(openapi: dict[str, Any]) -> str:
    lines: list[str] = [
        "// AUTO-GENERATED from FastAPI OpenAPI schema by scripts/sync-api-types.py",
        "// Do NOT edit manually. Re-run: backend/.venv/bin/python scripts/sync-api-types.py",
        "",
    ]

    schemas: dict[str, Any] = openapi.get("components", {}).get("schemas", {})
    for name in sorted(schemas.keys()):
        schema = schemas[name]
        if schema.get("type") == "object" and "properties" in schema:
            props: dict[str, Any] = schema.get("properties", {})
            required = set(schema.get("required", []))
            lines.append(f"export interface {name} {{")
            for prop_name in sorted(props.keys()):
                opt = "" if prop_name in required else "?"
                lines.append(f"  {prop_name}{opt}: {_ts_type(props[prop_name])};")
            lines.append("}")
            lines.append("")
        else:
            lines.append(f"export type {name} = {_ts_type(schema)};")
            lines.append("")

    paths: dict[str, Any] = openapi.get("paths", {})
    api_paths = sorted(p for p in paths if p.startswith("/api"))
    lines.append("export type ApiPath =")
    for p in api_paths:
        lines.append(f'  | "{p}"')
    lines.append(";")
    lines.append("")

    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync FastAPI OpenAPI schemas to TypeScript.")
    parser.add_argument("--check", action="store_true", help="Fail if generated file is out of sync.")
    args = parser.parse_args()

    from app.main import app

    openapi = app.openapi()
    rendered = render_typescript(openapi)

    if args.check:
        if not OUTPUT_PATH.exists():
            print(f"FAIL: {OUTPUT_PATH} does not exist. Run: backend/.venv/bin/python scripts/sync-api-types.py")
            return 1
        current = OUTPUT_PATH.read_text(encoding="utf-8")
        if current != rendered:
            print(
                f"FAIL: {OUTPUT_PATH.relative_to(ROOT_DIR)} is out of sync with backend OpenAPI schema!\n"
                "Run: backend/.venv/bin/python scripts/sync-api-types.py"
            )
            return 1
        print(f"OK: {OUTPUT_PATH.relative_to(ROOT_DIR)} matches backend OpenAPI schema.")
        return 0

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(rendered, encoding="utf-8")
    print(f"Wrote {OUTPUT_PATH.relative_to(ROOT_DIR)} ({len(rendered.splitlines())} lines).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
