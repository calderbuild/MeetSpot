"""Dependency contracts shared by the HTTP and recommendation entry points."""

import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_application_has_no_http_package_dependency():
    sources = list((ROOT / "app").rglob("*.py"))
    assert (ROOT / "app/tool/meetspot_recommender.py") in sources
    violations = []
    for path in sources:
        for node in ast.walk(ast.parse(path.read_bytes())):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            if any(name.split(".")[0] == "api" for name in names):
                violations.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert not violations, violations
