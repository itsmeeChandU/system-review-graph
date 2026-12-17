import json
import subprocess
import sys

import pytest
from test_packages import package

from system_review_graph.environment import inspect_environment
from system_review_graph.packages import build_package_graph


def test_real_interpreter_does_not_import_application(tmp_path):
    package(tmp_path, "not_installed_anywhere", 'raise RuntimeError("must not import")')
    result = inspect_environment(tmp_path, build_package_graph(tmp_path), sys.executable)
    assert result["findings"][0]["kind"] == "unresolved"


def test_stale_editable_and_wrong_tree(tmp_path, monkeypatch):
    package(tmp_path, "alpha")
    outside = tmp_path / "other"
    outside.mkdir()
    rows = [
        {
            "package": "alpha",
            "evidence": [
                {"kind": "editable_finder", "path": str(outside / "gone"), "exists": False},
                {"kind": "spec", "path": str(outside), "exists": True},
            ],
        }
    ]
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(a, 0, json.dumps(rows), "")
    )
    result = inspect_environment(tmp_path, build_package_graph(tmp_path), sys.executable)
    assert [f["kind"] for f in result["findings"]] == ["missing_source", "different_source_tree"]


def test_failed_probe(tmp_path, monkeypatch):
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(a, 1, "", "bad interpreter")
    )
    with pytest.raises(ValueError, match="probe failed"):
        inspect_environment(tmp_path, {"packages": []}, sys.executable)


def test_real_stale_editable_metadata_and_finder(tmp_path):
    import os
    import venv

    package(tmp_path, "alpha")
    graph = build_package_graph(tmp_path)
    env = tmp_path / ".venv"
    venv.EnvBuilder(with_pip=False, symlinks=os.name != "nt").create(env)
    interpreter = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    site = subprocess.check_output(
        [str(interpreter), "-c", "import site; print(site.getsitepackages()[0])"], text=True
    ).strip()
    from pathlib import Path

    site = Path(site)
    site.mkdir(parents=True, exist_ok=True)
    missing = tmp_path / "deleted_tree" / "alpha"
    (site / "_test_editable.py").write_text(f'MAPPING = {{"alpha": {str(missing)!r}}}')
    (site / "editable.pth").write_text("import _test_editable\n")
    metadata = site / "alpha-1.0.dist-info"
    metadata.mkdir()
    (metadata / "METADATA").write_text("Name: alpha\nVersion: 1.0\n")
    (metadata / "direct_url.json").write_text(
        json.dumps({"url": missing.parent.as_uri(), "dir_info": {"editable": True}})
    )
    result = inspect_environment(tmp_path, graph, interpreter)
    assert sum(f["kind"] == "missing_source" for f in result["findings"]) == 2
    assert any(f["kind"] == "unresolved" for f in result["findings"])
    # Creating a real module in the wrong environment must not execute it.
    (site / "alpha.py").write_text('raise RuntimeError("do not import application")')
    result = inspect_environment(tmp_path, graph, interpreter)
    assert any(f["kind"] == "different_source_tree" for f in result["findings"])
