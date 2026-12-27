"""
Deterministic architectural & security invariant tests.

Instead of relying on prose documentation to remind developers/agents of system
boundaries, these tests enforce them statically (via AST) and dynamically
(via FastAPI route inspection and Pydantic contract checks).
"""

from __future__ import annotations

import ast
from pathlib import Path

from fastapi.routing import APIRoute
from pydantic import ValidationError
import pytest

from app.core.security import get_current_owner, require_owner_role
from app.main import app
from app.schemas.trading import BankerTradeTicket

APP_DIR = Path(__file__).resolve().parent.parent / "app"

PUBLIC_API_ROUTES: set[tuple[str, str]] = {
    ("GET", "/api/health"),
    ("POST", "/api/auth/login"),
    ("POST", "/api/auth/mfa/verify"),
    ("POST", "/api/auth/setup-passkey"),
}


def _iter_python_files(directory: Path) -> list[Path]:
    return sorted(p for p in directory.rglob("*.py") if "__pycache__" not in p.parts)


def _extract_imports(file_path: Path) -> set[str]:
    tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.add(node.module)
    return imports


def _collect_dependency_callables(dependant: object) -> set[object]:
    callables: set[object] = set()
    call = getattr(dependant, "call", None)
    if call is not None:
        callables.add(call)
    for sub in getattr(dependant, "dependencies", []) or []:
        callables.update(_collect_dependency_callables(sub))
    return callables


def test_execution_private_key_isolated_to_sniper_and_config():
    """Only IsolatedExecutionService (SNIPER) and Settings may reference the Hyperliquid private key."""
    allowed = {
        APP_DIR / "execution" / "service.py",
        APP_DIR / "core" / "config.py",
    }
    violators: list[str] = []
    for py_file in _iter_python_files(APP_DIR):
        if py_file in allowed:
            continue
        text = py_file.read_text(encoding="utf-8")
        if "hyperliquid_api_wallet_private_key" in text:
            violators.append(str(py_file.relative_to(APP_DIR)))
    assert not violators, f"Private key referenced outside SNIPER/config: {violators}"


def test_layer_import_boundaries():
    """Enforce strict unidirectional architecture between trading layers."""
    rules: list[tuple[str, tuple[str, ...]]] = [
        ("strategies", ("app.execution", "app.api")),
        ("backtest", ("app.execution", "app.api")),
        ("risk", ("app.execution", "app.api", "app.agents")),
        ("models", ("app.execution", "app.api", "app.services", "app.agents")),
        ("schemas", ("app.execution", "app.api", "app.services", "app.agents")),
    ]
    violations: list[str] = []
    for subdir, forbidden_prefixes in rules:
        target_dir = APP_DIR / subdir
        if not target_dir.exists():
            continue
        for py_file in _iter_python_files(target_dir):
            for mod in _extract_imports(py_file):
                if any(mod == prefix or mod.startswith(f"{prefix}.") for prefix in forbidden_prefixes):
                    violations.append(f"{py_file.relative_to(APP_DIR)} imports forbidden module '{mod}'")
    assert not violations, "Layer boundary violations:\n" + "\n".join(violations)


def test_all_api_routes_require_auth_unless_explicitly_public():
    """Every /api route must depend on get_current_owner or require_owner_role unless explicitly allowlisted."""
    auth_guards = {get_current_owner, require_owner_role}
    unprotected: list[str] = []

    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        if not route.path.startswith("/api"):
            continue
        deps = _collect_dependency_callables(route.dependant)
        has_auth = bool(deps & auth_guards)
        for method in sorted(route.methods or ()):
            if method in ("HEAD", "OPTIONS"):
                continue
            if (method, route.path) in PUBLIC_API_ROUTES:
                continue
            if not has_auth:
                unprotected.append(f"{method} {route.path}")

    assert not unprotected, f"Unprotected /api routes detected (add auth dependency or allowlist): {unprotected}"


def test_banker_trade_ticket_contract_enforces_safety_invariants():
    """BankerTradeTicket must reject unapproved, malformed, or inverted SL/TP tickets."""
    valid_long = {
        "proposal_uid": "prop-123",
        "symbol": "BTC",
        "side": "long",
        "order_type": "LIMIT",
        "entry_price": 100.0,
        "stop_loss": 95.0,
        "take_profit": 110.0,
        "quantity": 0.5,
        "effective_leverage": 1.5,
        "risk_amount_usd": 25.0,
        "banker_approved": True,
    }
    ticket = BankerTradeTicket.model_validate(valid_long)
    assert ticket.side == "LONG"
    assert ticket.banker_approved is True

    # Must reject unapproved ticket
    with pytest.raises(ValidationError):
        BankerTradeTicket.model_validate({**valid_long, "banker_approved": False})

    # Must reject inverted LONG stop-loss
    with pytest.raises(ValidationError):
        BankerTradeTicket.model_validate({**valid_long, "stop_loss": 105.0})

    # Must reject inverted SHORT take-profit
    with pytest.raises(ValidationError):
        BankerTradeTicket.model_validate(
            {**valid_long, "side": "SHORT", "stop_loss": 105.0, "take_profit": 102.0}
        )

    # Must reject non-positive quantity
    with pytest.raises(ValidationError):
        BankerTradeTicket.model_validate({**valid_long, "quantity": 0.0})


def test_shadow_modules_isolated_from_execution():
    """Shadow Mode modules must never import app.execution or call order execution helpers."""
    shadow_files = [
        APP_DIR / "agents" / "shadow.py",
        APP_DIR / "agents" / "boss_v2.py",
        APP_DIR / "agents" / "judge_v2.py",
    ]
    violations: list[str] = []
    for path in shadow_files:
        assert path.exists(), f"Missing expected shadow module: {path}"
        for mod in _extract_imports(path):
            if mod == "app.execution" or mod.startswith("app.execution."):
                violations.append(f"{path.name} imports forbidden execution module '{mod}'")
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                name = (
                    node.func.id
                    if isinstance(node.func, ast.Name)
                    else (node.func.attr if isinstance(node.func, ast.Attribute) else "")
                )
                if name in ("execute_paper_ticket", "execute_ticket", "close_position"):
                    violations.append(f"{path.name} calls forbidden execution method '{name}'")
    assert not violations, "Shadow isolation violations:\n" + "\n".join(violations)
