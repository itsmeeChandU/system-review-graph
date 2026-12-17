"""Read-only benchmark; print aggregate measurements, never repository identifiers."""

from __future__ import annotations

import argparse
import json
import platform
import sys
import time

from system_review_graph.environment import inspect_environment
from system_review_graph.impact import change_impact, changed_files, fix_placement
from system_review_graph.package_manifest import ingest_manifest
from system_review_graph.packages import build_package_graph


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--diff", default="HEAD~1..HEAD")
    parser.add_argument("--interpreter", default=sys.executable)
    args = parser.parse_args()
    results = {"python": platform.python_version(), "platform": platform.system(), "seconds": {}}

    def measure(label, function):
        start = time.perf_counter()
        value = function()
        results["seconds"][label] = round(time.perf_counter() - start, 4)
        return value

    graph = measure("full_package_graph", lambda: build_package_graph(args.repo))
    environment = measure(
        "environment", lambda: inspect_environment(args.repo, graph, args.interpreter)
    )
    impact = measure("impact", lambda: change_impact(args.repo, graph, args.diff))
    fixes = measure("fix_placement", lambda: fix_placement(args.repo, graph, args.diff))
    user = {
        "workflows": [
            {
                "step_id": "review",
                "packages": [p["name"] for p in graph["packages"]],
                "gates": ["verify"],
            }
        ],
        "decision_gates": [{"gate_id": "verify", "paths": ["**/*.py"]}],
        "contracts": [{"name": "test-receipt", "required_fields": ["status"]}],
    }
    manifest = measure("manifest_ingestion", lambda: ingest_manifest(graph, user))
    # Include JSON load/save overhead, as a CLI cache round trip would.
    serialized = json.dumps(graph)

    def incremental():
        updated = build_package_graph(
            args.repo, json.loads(serialized), changed_files(args.repo, args.diff), user
        )
        json.dumps(updated)
        return updated

    updated = measure("incremental_rebuild", incremental)
    results.update(
        {
            "packages": len(graph["packages"]),
            "stats": graph["stats"],
            "incremental_stats": updated["stats"],
            "changed_files": len(impact["changed_files"]),
            "findings": len(graph["findings"]),
            "environment_findings": len(environment["findings"]),
            "fix_findings": len(fixes["findings"]),
            "gaps": len(manifest["gap_register"]),
        }
    )
    print(json.dumps(results, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
