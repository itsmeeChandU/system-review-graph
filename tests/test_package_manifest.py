import pytest
from test_packages import package

from system_review_graph.package_manifest import ingest_manifest
from system_review_graph.packages import build_package_graph
from system_review_graph.repo_context_bundle import PROJECT_OS_VERSION


def test_routes_bind_findings_and_contracts(tmp_path):
    package(tmp_path, "alpha", "import beta")
    package(tmp_path, "beta")
    graph = build_package_graph(tmp_path)
    manifest = {
        "workflows": [{"step_id": "route", "packages": ["alpha"], "gates": ["check"]}],
        "decision_gates": [{"gate_id": "check", "packages": ["alpha"]}],
        "contracts": [{"name": "response", "required_fields": ["id"]}],
        "project_os": {
            "schema_version": PROJECT_OS_VERSION,
            "workflow": {"lanes": ["build"]},
            "verification": {"commands": [{"id": "tests", "argv": ["pytest"]}]},
        },
    }
    result = ingest_manifest(graph, manifest)
    assert result["gap_register"][0]["workflows"] == ["route", "project-os:build"]
    assert result["action_register"][0]["decision_gates"] == ["check", "project-os:tests"]
    assert len(result["contracts"]) == 2
    assert result["decision_gates"][-1]["gate_id"] == "project-os:tests"
    assert graph["contracts"] == []


@pytest.mark.parametrize(
    "manifest",
    [
        {"workflows": [{"step_id": "r", "packages": ["missing"]}]},
        {"workflows": [{"step_id": "r", "gates": ["missing"]}]},
        {"decision_gates": [{"gate_id": "g", "paths": ["../outside"]}]},
        {"project_os": {"schema_version": "future"}},
        {"contracts": "invalid"},
    ],
)
def test_invalid_manifest(tmp_path, manifest):
    with pytest.raises(ValueError):
        ingest_manifest(build_package_graph(tmp_path), manifest)


def test_package_manifest_builds_existing_report(tmp_path):
    from system_review_graph.builder import build_system_review
    from system_review_graph.render import _action_register_rows, _gap_register_rows
    from system_review_graph.validate import validate_manifest

    package(tmp_path, "alpha", "import beta")
    package(tmp_path, "beta")
    manifest = build_package_graph(tmp_path)
    assert validate_manifest(manifest) == []
    graph = build_system_review(manifest)
    assert _gap_register_rows(graph)[0][0] == "undeclared_import"
    assert "Declare the dependency" in _action_register_rows(graph)[0][0]
