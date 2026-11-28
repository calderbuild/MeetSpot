"""Print the repository's explicit Python dependencies as a Mermaid diagram."""

import ast
from importlib.util import resolve_name
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def module_graph(root: Path = ROOT) -> dict[str, set[str]]:
    sources = {}
    for package in ("app", "api"):
        for path in (root / package).rglob("*.py"):
            module = ".".join(path.relative_to(root).with_suffix("").parts)
            sources[module.removesuffix(".__init__")] = path

    # Namespace packages such as api have no __init__.py, but are importable.
    graph = {module: set() for module in sources}
    for module in sources:
        while "." in module:
            module = module.rpartition(".")[0]
            graph.setdefault(module, set())
    for module, path in sources.items():
        package = module if path.name == "__init__.py" else module.rpartition(".")[0]
        for node in ast.walk(ast.parse(path.read_bytes(), filename=str(path))):
            if isinstance(node, ast.Import):
                imports = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = resolve_name("." * node.level + (node.module or ""), package)
                imports = [
                    f"{base}.{alias.name}" if f"{base}.{alias.name}" in graph else base
                    for alias in node.names
                ]
            else:
                continue
            graph[module].update(name for name in imports if name in graph and name != module)
    return graph


if __name__ == "__main__":
    print("flowchart LR")
    for source, dependencies in sorted(module_graph().items()):
        print(f'    {source.replace(".", "_")}["{source}"]')
        for target in sorted(dependencies):
            print(f'    {source.replace(".", "_")} --> {target.replace(".", "_")}')
