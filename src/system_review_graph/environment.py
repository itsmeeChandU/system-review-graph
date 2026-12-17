"""Inspect a selected interpreter without importing application modules."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

# Run as a standalone program in the target interpreter, which need not have SRG installed.
PROBE = r"""
import importlib.metadata as metadata
import importlib.util
import json
import os
import sys
from urllib.parse import unquote, urlparse

packages = json.load(sys.stdin)
rows = []
for package in packages:
    evidence = []
    try:
        distribution = metadata.distribution(package['name'])
        direct = json.loads(distribution.read_text('direct_url.json') or '{}')
        url = urlparse(direct.get('url', ''))
        if url.scheme == 'file':
            evidence.append({'kind': 'direct_url', 'path': unquote(url.path),
                             'editable': direct.get('dir_info', {}).get('editable', False)})
    except metadata.PackageNotFoundError:
        pass
    except (ValueError, OSError) as exc:
        evidence.append({'kind': 'metadata_error', 'detail': str(exc)})
    for module in package['modules']:
        # Editable finders are loaded by site initialization. Read their mappings,
        # including stale entries that find_spec no longer returns.
        for loaded in list(sys.modules.values()):
            mapping = vars(loaded).get('MAPPING') if loaded is not None else None
            if isinstance(mapping, dict) and isinstance(mapping.get(module), str):
                evidence.append({'kind': 'editable_finder', 'module': module,
                                 'path': mapping[module]})
        try:
            spec = importlib.util.find_spec(module)
            if spec:
                paths = list(spec.submodule_search_locations or [])
                if spec.origin and spec.origin not in {'built-in', 'frozen'}:
                    paths.append(spec.origin)
                for path in paths:
                    evidence.append({'kind': 'spec', 'module': module, 'path': path})
            else:
                evidence.append({'kind': 'unresolved', 'module': module})
        except (ImportError, AttributeError, ValueError) as exc:
            evidence.append({'kind': 'resolution_error', 'module': module, 'detail': str(exc)})
    for item in evidence:
        if 'path' in item:
            item['path'] = os.path.realpath(item['path'])
            item['exists'] = os.path.exists(item['path'])
    rows.append({'package': package['name'], 'evidence': evidence})
print(json.dumps(rows))
"""


def inspect_environment(repo, graph, interpreter, timeout=30):
    """Interpreter startup can execute .pth hooks; only inspect trusted environments."""
    interpreter = str(Path(interpreter).absolute())
    result = subprocess.run(
        [interpreter, "-B", "-c", PROBE],
        input=json.dumps(graph["packages"]),
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd=Path(interpreter).parent,
    )
    if result.returncode:
        raise ValueError(f"environment probe failed: {result.stderr.strip()}")
    try:
        rows = json.loads(result.stdout)
    except ValueError as exc:
        raise ValueError("interpreter did not return valid probe JSON") from exc
    root = Path(repo).resolve()
    packages = {p["name"]: p for p in graph["packages"]}
    findings = []
    for row in rows:
        package = packages[row["package"]]
        expected = (root / package["path"]).resolve()
        for item in row["evidence"]:
            if "path" in item:
                path = Path(item["path"])
                if not item["exists"]:
                    findings.append(
                        {
                            **item,
                            "kind": "missing_source",
                            "package": row["package"],
                            "evidence_kind": item["kind"],
                        }
                    )
                elif not path.is_relative_to(expected):
                    findings.append(
                        {
                            "kind": "different_source_tree",
                            "package": row["package"],
                            "path": str(path),
                            "evidence_kind": item["kind"],
                        }
                    )
            elif item["kind"] in {"unresolved", "resolution_error", "metadata_error"}:
                findings.append({"package": row["package"], **item})
        if not row["evidence"]:
            findings.append({"kind": "unresolved", "package": row["package"]})
    return {"packages": rows, "findings": findings}
