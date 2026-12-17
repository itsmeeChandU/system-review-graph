"""Git change impact and evidence-based fix placement findings."""

from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path

from system_review_graph.packages import canonical, matches, owner, tomllib


def git(repo, *args):
    result = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=True)
    return result.stdout


def revisions(repo, diff):
    if diff.count("..") != 1 or "..." in diff:
        raise ValueError("diff must be base..head (two endpoints)")
    base, head = diff.split("..")
    if not base or not head:
        raise ValueError("both base and head are required")
    return tuple(
        git(repo, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()
        for ref in (base, head)
    )


def changed_files(repo, diff):
    base, head = revisions(repo, diff)
    # Disabling rename detection includes both old and new names, including deletions.
    return sorted(
        set(
            git(repo, "diff", "--name-only", "-z", "--no-renames", base, head, "--")
            .decode("utf-8", "surrogateescape")
            .strip("\0")
            .split("\0")
        )
        - {""}
    )


def _previous_packages(repo, diff, changed):
    """Recover removed/renamed distribution ownership even without a cached base graph."""
    base, _ = revisions(repo, diff)
    packages, dependencies = [], {}
    for path in changed:
        if Path(path).name != "pyproject.toml":
            continue
        try:
            project = tomllib.loads(git(repo, "show", base + ":" + path).decode()).get(
                "project", {}
            )
        except (subprocess.CalledProcessError, ValueError):
            continue  # Newly added file, or invalid metadata already reported by the scanner.
        if project.get("name"):
            name = canonical(project["name"])
            packages.append({"name": name, "path": str(Path(path).parent)})
            dependencies[name] = [
                canonical(re.match(r"[\w.-]+", dep).group())
                for dep in project.get("dependencies", [])
            ]
    return {"packages": packages, "dependencies": dependencies}


def change_impact(repo, graph, diff, previous=None):
    changed = changed_files(repo, diff)
    packages = {p["name"]: p for p in graph["packages"]}
    old = previous or _previous_packages(repo, diff, changed)
    ownership = list(packages.values()) + old.get("packages", [])
    touched = sorted(
        {
            p["name"]
            for path in changed
            for candidates in (list(packages.values()), old.get("packages", []))
            if (p := owner(path, candidates))
        }
    )
    deps = {k: set(v) for k, v in graph["dependencies"].items()}
    for key, value in old.get("dependencies", {}).items():
        deps.setdefault(key, set()).update(value)
    known = {p["name"] for p in ownership}
    for package in packages.values():
        declared = set(package.get("declared", []))
        declared.update(d for values in package.get("optional", {}).values() for d in values)
        deps.setdefault(package["name"], set()).update(declared & known)
    required = set(touched)
    while True:
        expanded = required | {name for name, targets in deps.items() if targets & required}
        if expanded == required:
            break
        required = expanded
    unowned = [path for path in changed if owner(path, ownership) is None]
    incomplete = any(
        f["kind"] in {"parse_error", "invalid_pyproject", "dynamic_dependencies"}
        for f in graph.get("findings", [])
    )
    if unowned or incomplete:
        required.update(packages)
    workflows, gates = [], []
    for key, destination, id_key in [
        ("workflows", workflows, "step_id"),
        ("decision_gates", gates, "gate_id"),
    ]:
        for row in graph.get(key, []):
            if set(row.get("packages", [])) & required or any(
                matches(path, row.get("paths", [])) for path in changed
            ):
                destination.append(row[id_key])
    for row in graph.get("workflows", []):
        if row["step_id"] in workflows:
            gates.extend(row.get("gates", []))
    return {
        "diff": diff,
        "changed_files": changed,
        "packages": touched,
        "workflows": sorted(set(workflows)),
        "decision_gates": sorted(set(gates)),
        "test_packages": sorted(required & packages.keys()),
        "deleted_packages": sorted(required - packages.keys()),
        "unowned_files": unowned,
        "conservative_all_tests": bool(unowned) or incomplete,
        "incomplete_graph": incomplete,
    }


def fix_placement(repo, graph, diff, failing_paths=(), launchers=()):
    """Ownership needs explicit failure evidence; a diff alone cannot infer a root cause."""
    base, head = revisions(repo, diff)
    findings = []
    changed = changed_files(repo, diff)
    for path in changed:
        allowed = (
            "tests" in Path(path).parts
            or "test" in Path(path).parts
            or Path(path).name == "conftest.py"
            or matches(path, launchers)
        )
        if allowed:
            continue
        patch = git(repo, "diff", "--unified=0", "--no-ext-diff", base, head, "--", path)
        line, added, added_text = 0, set(), []
        for text in patch.decode("utf-8", "replace").splitlines():
            if text.startswith("@@"):
                line = int(re.search(r"\+(\d+)", text).group(1))
            elif text.startswith("+") and not text.startswith("+++"):
                added.add(line)
                added_text.append((line, text[1:]))
                line += 1
        if not added:
            continue
        if path.endswith(".py"):
            try:
                tree = ast.parse(git(repo, "show", head + ":" + path))
            except (SyntaxError, ValueError) as exc:
                findings.append({"kind": "placement_parse_error", "path": path, "detail": str(exc)})
                continue
            mutation_lines = _path_mutations(tree, added)
        else:
            mutation_lines = [
                number for number, text in added_text if re.search(r"\bPYTHONPATH\s*\+?=", text)
            ]
        findings.extend(
            {"kind": "import_path_mutation", "path": path, "line": number}
            for number in sorted(set(mutation_lines))
        )
    owners = {p["name"] for path in failing_paths if (p := owner(path, graph["packages"]))}
    for path in changed:
        package = owner(path, graph["packages"])
        if owners and (package is None or package["name"] not in owners):
            findings.append(
                {
                    "kind": "fix_outside_owner",
                    "path": path,
                    "changed_package": package["name"] if package else None,
                    "failure_owners": sorted(owners),
                    "confidence": "review_required",
                }
            )
    return {
        "findings": findings,
        "failure_owners": sorted(owners),
        "ownership_status": "provided" if owners else "no_failure_owner_evidence",
    }


def _path_mutations(tree, added):
    aliases = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                aliases[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                aliases[alias.asname or alias.name] = f"{node.module}.{alias.name}"

    def name(node):
        if isinstance(node, ast.Name):
            return aliases.get(node.id, node.id)
        if isinstance(node, ast.Attribute):
            return name(node.value) + "." + node.attr
        if isinstance(node, ast.Subscript):
            if isinstance(node.slice, ast.Constant) and node.slice.value == "PYTHONPATH":
                return name(node.value) + ".PYTHONPATH"
            return name(node.value)
        return ""

    lines = []
    for node in ast.walk(tree):
        start = getattr(node, "lineno", 0)
        end = getattr(node, "end_lineno", start) or start
        if not any(start <= line <= end for line in added):
            continue
        targets = []
        if isinstance(node, (ast.Assign, ast.Delete)):
            targets = node.targets
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            targets = [node.target]
        elif isinstance(node, ast.Call):
            call = name(node.func)
            if call in {
                "sys.path." + method
                for method in (
                    "append",
                    "insert",
                    "extend",
                    "remove",
                    "pop",
                    "clear",
                    "sort",
                    "reverse",
                )
            }:
                lines.append(start)
            if (
                call in {"os.putenv", "os.environ.setdefault", "os.environ.__setitem__"}
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and node.args[0].value == "PYTHONPATH"
            ):
                lines.append(start)
            if call == "os.environ.update" and (
                any(k.arg == "PYTHONPATH" for k in node.keywords)
                or any(
                    isinstance(n, ast.Constant) and n.value == "PYTHONPATH"
                    for arg in node.args
                    for n in ast.walk(arg)
                )
            ):
                lines.append(start)
        if any(name(target) in {"sys.path", "os.environ.PYTHONPATH"} for target in targets):
            lines.append(start)
    return lines
