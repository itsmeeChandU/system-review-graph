"""Static Python package graph and reusable per-file parse cache."""

from __future__ import annotations

import ast
import fnmatch
import os
import re
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

SKIP = {".git", ".venv", "venv", "__pycache__", "node_modules", "dist", "build"}
VERSION = 2


def canonical(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def owner(path, packages):
    matches = [
        p
        for p in packages
        if p["path"] == "." or path == p["path"] or path.startswith(p["path"] + "/")
    ]
    return max(matches, key=lambda p: len(p["path"])) if matches else None


def files(root):
    for directory, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in SKIP and not Path(directory, d).is_symlink())
        for name in sorted(names):
            path = Path(directory, name)
            if not path.is_symlink():
                yield path.relative_to(root).as_posix()


def parse_source(text):
    tree = ast.parse(text)
    imports = []

    def visit(node, lazy=False, guarded=False):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            # Defaults and decorators execute at definition time.
            for child in getattr(node, "decorator_list", []):
                visit(child, lazy, guarded)
            for child in getattr(getattr(node, "args", None), "defaults", []):
                visit(child, lazy, guarded)
            lazy = True
        if isinstance(node, ast.If) and (
            isinstance(node.test, ast.Name)
            and node.test.id == "TYPE_CHECKING"
            or isinstance(node.test, ast.Attribute)
            and node.test.attr == "TYPE_CHECKING"
        ):
            for child in node.body:
                visit(child, lazy, True)
            for child in node.orelse:
                visit(child, lazy, guarded)
            return
        if isinstance(node, ast.Try) and any(
            h.type
            and any(
                isinstance(n, ast.Name) and n.id in {"ImportError", "ModuleNotFoundError"}
                for n in ast.walk(h.type)
            )
            for h in node.handlers
        ):
            for child in node.body:
                visit(child, lazy, True)
            for child in [*node.handlers, *node.orelse, *node.finalbody]:
                visit(child, lazy, guarded)
            return
        if isinstance(node, ast.Import):
            imports.extend(
                {"module": a.name, "line": node.lineno, "module_load": not lazy and not guarded}
                for a in node.names
            )
        elif isinstance(node, ast.ImportFrom):
            for a in node.names:
                imports.append(
                    {
                        "module": ".".join(filter(None, [node.module, a.name])),
                        "line": node.lineno,
                        "level": node.level,
                        "module_load": not lazy and not guarded,
                    }
                )
        for child in ast.iter_child_nodes(node):
            visit(child, lazy, guarded)

    visit(tree)
    return imports


def _cycles(adjacency):
    # Iterative reachability avoids recursion limits in large workspaces.
    remaining = set(adjacency)
    result = []

    def reachable(start):
        seen, todo = set(), [start]
        while todo:
            item = todo.pop()
            if item not in seen:
                seen.add(item)
                todo.extend(adjacency.get(item, ()))
        return seen

    reach = {name: reachable(name) for name in adjacency}
    for name in sorted(adjacency):
        if name not in remaining:
            continue
        group = sorted(n for n in reach[name] if name in reach.get(n, set()))
        remaining.difference_update(group)
        if len(group) > 1:
            result.append(group)
    return result


def build_package_graph(repo, previous=None, changed_paths=None, manifest=None):
    """Scan current working tree. Cache reuse requires matching size and mtime too."""
    root = Path(repo).resolve()
    if not root.is_dir():
        raise ValueError("repository must be a directory")
    inventory = list(files(root))
    packages = []
    diagnostics = []
    for path in inventory:
        if Path(path).name != "pyproject.toml":
            continue
        try:
            data = tomllib.loads((root / path).read_text())
        except (ValueError, OSError) as exc:
            diagnostics.append({"kind": "invalid_pyproject", "path": path, "detail": str(exc)})
            continue
        project = data.get("project", {})
        if not project.get("name"):
            continue
        if "dependencies" in project.get("dynamic", []):
            diagnostics.append(
                {
                    "kind": "dynamic_dependencies",
                    "path": path,
                    "detail": "Build-backend execution is required to resolve dependencies",
                }
            )
        deps = project.get("dependencies", [])
        extras = project.get("optional-dependencies", {})

        def names(values):
            return sorted({canonical(re.match(r"[\w.-]+", v).group()) for v in values})

        packages.append(
            {
                "name": canonical(project["name"]),
                "path": str(Path(path).parent),
                "declared": names(deps),
                "optional": {k: names(v) for k, v in extras.items()},
                "modules": [],
                "source_paths": [],
            }
        )
    packages.sort(key=lambda p: p["name"])
    if len({p["name"] for p in packages}) != len(packages):
        raise ValueError("duplicate distribution names in workspace")
    module_owners = {}
    source_files = {}
    file_modules = {}
    for path in inventory:
        if not path.endswith(".py"):
            continue
        package = owner(path, packages)
        if not package:
            continue
        relative = Path(path).relative_to(package["path"])
        parts = list(relative.with_suffix("").parts)
        if parts[0] in {"tests", "test", "scripts", "docs"}:
            continue
        if parts[0] == "src":
            parts.pop(0)
        if parts[-1] == "__init__":
            parts.pop()
        if not parts:
            continue
        module = ".".join(parts)
        source_files[path] = package
        file_modules[path] = module
        module_owners[module] = package["name"]
        top = parts[0]
        if top not in package["modules"]:
            package["modules"].append(top)
            prefix = Path(package["path"]) / ("src" if relative.parts[0] == "src" else "")
            package["source_paths"].append((prefix / top).as_posix())
    cache = {}
    old = (
        (previous or {}).get("file_cache", {})
        if (previous or {}).get("cache_version") == VERSION
        else {}
    )
    forced = set(changed_paths or [])
    parsed = reused = 0
    for path in sorted(source_files):
        stat = (root / path).stat()
        signature = [stat.st_size, stat.st_mtime_ns]
        prior = old.get(path)
        if prior and prior.get("signature") == signature and path not in forced:
            cache[path] = prior
            reused += 1
            continue
        try:
            imports = parse_source((root / path).read_bytes())
            cache[path] = {"signature": signature, "imports": imports}
        except (SyntaxError, ValueError, UnicodeError) as exc:
            cache[path] = {"signature": signature, "imports": [], "error": str(exc)}
        parsed += 1
    edges = []
    findings = list(diagnostics)
    by_name = {p["name"]: p for p in packages}
    actual = {p["name"]: set() for p in packages}
    for path, entry in cache.items():
        package = source_files[path]
        if entry.get("error"):
            findings.append({"kind": "parse_error", "path": path, "detail": entry["error"]})
        optional = {d for deps in package["optional"].values() for d in deps}
        for imp in entry["imports"]:
            module = imp["module"]
            if imp.get("level"):
                current = file_modules[path].split(".")
                if Path(path).name != "__init__.py":
                    current.pop()
                remove = imp["level"] - 1
                prefix = current[: len(current) - remove] if remove <= len(current) else []
                module = ".".join([*prefix, module])
            while module and module not in module_owners:
                module = module.rpartition(".")[0]
            target = module_owners.get(module)
            if target == package["name"]:
                continue
            evidence = {"source": package["name"], "target": target, "path": path, **imp}
            if target:
                actual[package["name"]].add(target)
                edges.append(evidence)
                if target not in set(package["declared"]) | optional:
                    findings.append({"kind": "undeclared_import", **evidence})
            # External distribution/module spelling can differ: only exact normalized matches.
            optional_target = target or canonical(imp["module"].split(".")[0])
            if (
                optional_target in optional
                and optional_target not in package["declared"]
                and imp["module_load"]
            ):
                findings.append(
                    {"kind": "optional_module_load", **evidence, "target": optional_target}
                )
    adjacency = {}
    for package in packages:
        name = package["name"]
        declared = set(package["declared"]) & by_name.keys()
        optional = {d for deps in package["optional"].values() for d in deps} & by_name.keys()
        adjacency[name] = actual[name] | declared | optional
        for target in sorted(declared - actual[name]):
            findings.append({"kind": "declared_but_unused", "source": name, "target": target})
    for cycle in _cycles(adjacency):
        findings.append({"kind": "dependency_cycle", "packages": cycle})
    result = {
        "title": "Python monorepo review",
        "systems": [
            {
                "system_id": "package:" + p["name"],
                "name": p["name"],
                "purpose": "Python distribution",
                "code_surfaces": [p["path"]],
            }
            for p in packages
        ],
        "edges": [
            {"source": "package:" + source, "target": "package:" + target, "relation": "depends_on"}
            for source, targets in adjacency.items()
            for target in sorted(targets)
        ],
        "artifacts": [],
        "schemas": [],
        "workflows": [],
        "decision_gates": [],
        "cache_version": VERSION,
        "packages": packages,
        "imports": edges,
        "dependencies": {k: sorted(v) for k, v in adjacency.items()},
        "findings": findings,
        "file_cache": cache,
        "stats": {
            "files": len(inventory),
            "python_files": len(cache),
            "parsed": parsed,
            "reused": reused,
        },
    }
    from system_review_graph.package_manifest import ingest_manifest

    return ingest_manifest(result, manifest or {})


def matches(path, patterns):
    return any(
        fnmatch.fnmatchcase(path, p)
        or path == p.rstrip("/")
        or path.startswith(p.rstrip("/") + "/")
        for p in patterns
    )
