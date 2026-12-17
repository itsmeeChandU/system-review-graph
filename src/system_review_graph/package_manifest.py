"""Join user-owned routes, verifier gates and Project OS contracts to packages."""

from __future__ import annotations

from copy import deepcopy

from system_review_graph.packages import canonical, matches
from system_review_graph.repo_context_bundle import PROJECT_OS_VERSION


def ingest_manifest(graph, manifest):
    if not isinstance(manifest, dict):
        raise ValueError("user manifest must be an object")
    result = deepcopy(graph)
    known = {p["name"] for p in graph["packages"]}
    for key, identity in [("workflows", "step_id"), ("decision_gates", "gate_id")]:
        rows = manifest.get(key, [])
        if not isinstance(rows, list):
            raise ValueError(f"{key} must be an array")
        seen = set()
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get(identity), str):
                raise ValueError(f"{key} entries require {identity}")
            if not row[identity] or row[identity] in seen:
                raise ValueError(f"duplicate or empty {identity}")
            seen.add(row[identity])
            for field in ["packages", "paths"] + (["gates"] if key == "workflows" else []):
                values = row.get(field, [])
                if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
                    raise ValueError(f"{field} must be an array of strings")
            unknown = set(row.get("packages", [])) - known
            if unknown:
                raise ValueError(
                    "manifest references unknown packages: " + ", ".join(sorted(unknown))
                )
            if any(p.startswith("/") or ".." in p.split("/") for p in row.get("paths", [])):
                raise ValueError("manifest paths must be repository-relative")
        result[key] = deepcopy(rows)
    gate_ids = {r["gate_id"] for r in result["decision_gates"]}
    if any(set(r.get("gates", [])) - gate_ids for r in result["workflows"]):
        raise ValueError("workflow references unknown decision gate")
    contracts = manifest.get("contracts", [])
    if not isinstance(contracts, list) or not all(isinstance(c, dict) for c in contracts):
        raise ValueError("contracts must be an array of objects")
    result["contracts"] = deepcopy(contracts)
    project = manifest.get("project_os")
    if project is not None:
        if not isinstance(project, dict) or project.get("schema_version") != PROJECT_OS_VERSION:
            raise ValueError("unsupported Project OS contract version")
        result["contracts"].append(deepcopy(project))
        commands = project.get("verification", {}).get("commands", [])
        for command in commands:
            if not isinstance(command, dict) or not command.get("id") or not command.get("argv"):
                raise ValueError("Project OS verifier requires id and argv")
            gate_id = "project-os:" + command["id"]
            result["decision_gates"].append(
                {
                    "gate_id": gate_id,
                    "name": command["id"],
                    "argv": command["argv"],
                    "paths": command.get("paths", ["*"]),
                }
            )
        for lane in project.get("workflow", {}).get("lanes", []):
            if isinstance(lane, str):
                lane = {"id": lane}
            if not isinstance(lane, dict) or not lane.get("id"):
                raise ValueError("Project OS lane requires id")
            result["workflows"].append(
                {
                    "step_id": "project-os:" + lane["id"],
                    "name": lane["id"],
                    "paths": lane.get("paths", ["*"]),
                    "gates": ["project-os:" + c["id"] for c in commands],
                }
            )
    aliases = manifest.get("import_names", {})
    if aliases:
        # Overrides belong to graph construction; reject here rather than pretend to apply them.
        raise ValueError("import_names overrides are not supported; use source package layouts")
    result["gap_register"] = []
    result["action_register"] = []
    for row in result["workflows"] + result["decision_gates"]:
        identity = row.get("step_id") or row.get("gate_id")
        if not row.get("packages") and not row.get("paths"):
            result["gap_register"].append({"kind": "unbound_manifest_entry", "id": identity})
            result["action_register"].append({"id": identity, "action": "Bind packages or paths"})
    for finding in graph["findings"]:
        affected = set(finding.get("packages", [])) | {
            canonical(finding.get("source", "")),
            canonical(finding.get("target", "")),
        }

        def bound(row, affected=affected, finding=finding):
            return bool(affected & set(row.get("packages", []))) or matches(
                finding.get("path", ""), row.get("paths", [])
            )

        routes = [r["step_id"] for r in result["workflows"] if bound(r)]
        gates = sorted(
            {r["gate_id"] for r in result["decision_gates"] if bound(r)}
            | {g for r in result["workflows"] if r["step_id"] in routes for g in r.get("gates", [])}
        )
        contracts = [
            c.get("name") or c.get("schema_version") or c.get("id", "contract")
            for c in result["contracts"]
            if bound(c) or not c.get("packages") and not c.get("paths")
        ]
        result["gap_register"].append(
            {**finding, "workflows": routes, "decision_gates": gates, "contracts": contracts}
        )
        actions = {
            "undeclared_import": "Declare the dependency or remove the cross-package import",
            "declared_but_unused": "Verify dynamic usage before removing the dependency",
            "dependency_cycle": "Review the cycle and move shared contracts to an owner",
            "optional_module_load": "Guard or defer the optional import",
            "parse_error": "Repair parsing before relying on test selection",
        }
        result["action_register"].append(
            {
                "kind": finding["kind"],
                "package": finding.get("source"),
                "workflows": routes,
                "decision_gates": gates,
                "contracts": contracts,
                "action": actions.get(finding["kind"], "Inspect package evidence"),
            }
        )
    return result
