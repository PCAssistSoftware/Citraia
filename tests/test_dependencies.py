"""Every third-party package the code imports is declared in pyproject.toml (so a fresh install works)."""

from __future__ import annotations

import ast
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# The name you import is not always the name you install.
INSTALL_NAME = {"PIL": "pillow", "docx": "python-docx", "httpx2": "httpx2"}


def declared() -> set[str]:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    names = set()
    for requirement in data["project"]["dependencies"]:
        name = requirement.split(";")[0]
        for separator in "<>=!~[ ":
            name = name.split(separator)[0]
        names.add(name.strip().lower().replace("_", "-"))
    return names


def imported_third_party() -> dict[str, str]:
    """top-level module name -> a file that imports it, for everything that is neither the standard library nor ours."""
    found: dict[str, str] = {}
    for path in (ROOT / "src" / "citraia").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                modules = [node.module]
            else:
                continue
            for module in modules:
                top = module.split(".")[0]
                if top not in sys.stdlib_module_names and top != "citraia":
                    found.setdefault(top, path.name)
    return found


def test_every_package_the_code_imports_is_declared():
    names = declared()
    missing = {
        top: file
        for top, file in imported_third_party().items()
        if INSTALL_NAME.get(top, top).lower().replace("_", "-") not in names
    }

    assert missing == {}, f"imported but not declared in pyproject.toml: {missing}"


def test_the_declared_list_has_no_leftovers_from_removed_features():
    imported = {
        INSTALL_NAME.get(top, top).lower().replace("_", "-") for top in imported_third_party()
    }
    # tzdata is used by zoneinfo, and opentelemetry-api by FastAPI: neither is imported by name here
    leftovers = declared() - imported - {"tzdata", "opentelemetry-api"}

    assert leftovers == set(), f"declared but never imported: {leftovers}"


def test_the_web_framework_answers_a_request_with_the_libraries_a_fresh_install_picks():
    """A plain `uv tool install` ignores uv.lock and takes the newest libraries, so a release of one of FastAPI's own
    dependencies can break every page (OpenTelemetry 1.46 did: a 500 on each request). Making one real request catches
    that in the test run, as long as the tests run against freshly resolved libraries (see the dependency pins)."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()

    @app.get("/")
    def home() -> dict[str, str]:
        return {"ok": "yes"}

    response = TestClient(app).get("/")

    assert response.status_code == 200 and response.json() == {"ok": "yes"}


def test_the_opentelemetry_cap_matches_what_is_installed():
    """The cap in pyproject.toml is what keeps a fresh install working; this fails if the two drift apart."""
    from importlib.metadata import version

    major_minor = tuple(int(part) for part in version("opentelemetry-api").split(".")[:2])

    assert major_minor < (1, 46)
