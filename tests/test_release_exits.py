"""Each HTTP route, MCP resource, prompt and extension method stands in the release gate's list of exits.

The dispatcher judges a command's answer. A route or a resource gives its text by another way, so a new one must first say
in `specs/release-gate/spec.md` where a restricted caller's text is decided.
"""

from __future__ import annotations

import ast
import asyncio
import importlib
import re
from pathlib import Path

import pytest

from evermatter import server

pytestmark = pytest.mark.reads_repository_docs
ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "src" / "evermatter"
#: The calls that register an exit, and the keyword that tells a web route from the tool tables' own `Route`.
_REGISTRARS = {"custom_route": None, "resource": None, "Route": "methods", "add_route": None, "WebSocketRoute": None, "Mount": None,
               "MethodBinding": None}


def _listed() -> set[str]:
    """The exits that the first column of the list names, in the spec or in a change that still amends it."""
    specs = [ROOT / "openspec/specs/release-gate/spec.md", *(ROOT / "openspec/changes").glob("*/specs/release-gate/spec.md")]
    rows = [line for spec in specs for line in spec.read_text(encoding="utf-8").splitlines() if line.startswith("| ")]
    return {name for row in rows for name in re.findall(r"`([^`]+)`", row.split(" | ")[0])}


def _spelling(path: str) -> str:
    return path.replace("exomem://", "evermatter://")


def _imported(tree: ast.Module, wanted: str, names: dict[str, object]) -> bool:
    """Import into `names` what a function of the module imports as `wanted`."""
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and wanted in {alias.asname or alias.name for alias in node.names}:
            exec(compile(ast.Module([node], []), "<import>", "exec"), names)  # noqa: S102 - this repository's code
            return True
    return False


def _written(node: ast.expr, names: dict[str, object], tree: ast.Module) -> str:
    """A registration's path as the list spells it: a constant by its value, a local variable by its name."""
    if isinstance(node, ast.JoinedStr):
        return "".join(
            str(part.value) if isinstance(part, ast.Constant) else _written(part.value, names, tree) for part in node.values
        )
    try:
        return str(eval(compile(ast.Expression(node), "<path>", "eval"), names))  # noqa: S307 - this repository's code
    except NameError as missing:
        if missing.name is not None and _imported(tree, missing.name, names):
            return _written(node, names, tree)
        return "{" + ast.unparse(node) + "}"


def _module_names(file: Path, tree: ast.Module) -> dict[str, object]:
    """The names of a module, or, when an optional dependency of it is not installed, its constants and what it imports."""
    package = ".".join(file.relative_to(SOURCE.parent).parent.parts)
    try:
        return dict(vars(importlib.import_module(f"{package}.{file.stem}")))
    except ModuleNotFoundError:
        names: dict[str, object] = {"__package__": package}
    for node in tree.body:
        try:
            if isinstance(node, (ast.ImportFrom, ast.Assign)):
                exec(compile(ast.Module([node], []), str(file), "exec"), names)  # noqa: S102 - this repository's code
        except Exception:  # noqa: BLE001, S112 - a name that is missing shows as an unlisted path
            continue
    return names


def _registered_in_source() -> dict[str, str]:
    found = {}
    for file in sorted(SOURCE.rglob("*.py")):
        text = file.read_text(encoding="utf-8")
        if not any(f"{name}(" in text for name in _REGISTRARS):
            continue
        tree = ast.parse(text)
        names = _module_names(file, tree)
        for call in ast.walk(tree):
            if not isinstance(call, ast.Call) or not call.args:
                continue
            name = getattr(call.func, "attr", getattr(call.func, "id", None))
            needs = _REGISTRARS.get(name, "")
            if needs == "" or (needs is not None and needs not in {keyword.arg for keyword in call.keywords}):
                continue
            found[_spelling(_written(call.args[0], names, tree))] = f"{file.relative_to(ROOT)}:{call.lineno}"
    return found


def test_each_route_and_resource_that_the_source_registers_is_in_the_list() -> None:
    registered = _registered_in_source()
    # `_resource_in_each_scheme` registers the paths that the built server below names.
    registered.pop("{scheme}://{path}")

    assert {"/download", "/api/{exposed_name}", "skill://{name}/{path*}"} <= set(registered)
    assert {path: place for path, place in registered.items() if path not in _listed()} == {}


def test_each_exit_of_the_built_server_is_in_the_list(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("EVERMATTER_UPLOAD_TOKEN", "synthetic-upload-secret-0123456789abcdef")
    mcp = server.build_server(require_auth=False)

    async def named() -> set[str]:
        exits = {_spelling(str(resource.uri)) for resource in await mcp.list_resources()}
        exits |= {_spelling(template.uri_template) for template in await mcp.list_resource_templates()}
        return exits | {prompt.name for prompt in await mcp.list_prompts()}

    exits = asyncio.run(named()) | {route.path for route in mcp.http_app().routes}
    exits |= {method.method for extension in mcp._extensions.values() for method in extension.methods()}
    # One route for each command: each leaves through the dispatcher.
    exits = {path for path in exits if not re.fullmatch(r"/api/[a-z_]+", path)}

    assert {"/download", "/mcp", "continue_adoption", "skills/get", "evermatter://original/{grant}"} <= exits
    assert exits - _listed() == set()
