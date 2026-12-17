"""Shared JSON command boundary for CLI and MCP monorepo operations."""

from __future__ import annotations

import subprocess
from pathlib import Path

from system_review_graph.environment import inspect_environment
from system_review_graph.impact import change_impact, changed_files, fix_placement
from system_review_graph.io import read_json
from system_review_graph.packages import build_package_graph


def run(
    operation,
    repo=".",
    graph_path="",
    previous="",
    diff="",
    manifest="",
    interpreter="",
    failing_paths=(),
    launchers=(),
):
    root = Path(repo)
    old = read_json(Path(previous)) if previous else None
    user = read_json(Path(manifest)) if manifest else None
    if operation == "package-graph":
        changed = changed_files(root, diff) if diff else None
        return build_package_graph(root, old, changed, user)
    graph = read_json(Path(graph_path)) if graph_path else build_package_graph(root, manifest=user)
    if operation == "environment":
        if not interpreter:
            raise ValueError("interpreter is required")
        return inspect_environment(root, graph, interpreter)
    if operation == "impact":
        return change_impact(root, graph, diff, old)
    if operation == "fix-placement":
        return fix_placement(root, graph, diff, failing_paths, launchers)
    raise ValueError(f"unknown operation {operation}")


def add_commands(sub):
    import json

    from system_review_graph.io import write_json

    def execute(args):
        values = vars(args).copy()
        values.pop("func")
        operation = values.pop("command")
        output = values.pop("out")
        try:
            result = run(operation, **values)
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            print(json.dumps({"error": str(exc)}))
            return 2
        if output:
            write_json(Path(output), result)
        else:
            print(json.dumps(result, indent=2, sort_keys=True))
        return 0

    for name, description in [
        ("package-graph", "Discover Python packages, imports, dependencies and findings"),
        ("environment", "Inspect package resolution in a trusted Python interpreter"),
        ("impact", "Select tests and affected workflows from base..head"),
        ("fix-placement", "Review import-path mutations and failure ownership"),
    ]:
        parser = sub.add_parser(name, help=description)
        parser.add_argument("--repo", default=".")
        parser.add_argument("--out", default="", help="JSON output file; default stdout")
        parser.add_argument("--manifest", default="", help="User routes/gates/contracts JSON")
        if name != "package-graph":
            parser.add_argument("--graph-path", default="", help="Previously built package graph")
        if name in {"package-graph", "impact"}:
            parser.add_argument("--previous", default="", help="Previous package graph JSON")
        if name in {"package-graph", "impact", "fix-placement"}:
            parser.add_argument("--diff", default="", required=name != "package-graph")
        if name == "environment":
            parser.add_argument("--interpreter", required=True)
        if name == "fix-placement":
            parser.add_argument("--failing-path", dest="failing_paths", action="append", default=[])
            parser.add_argument("--launcher", dest="launchers", action="append", default=[])
        parser.set_defaults(func=execute)
