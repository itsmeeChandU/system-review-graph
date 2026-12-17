import subprocess

from test_packages import package

from system_review_graph.impact import change_impact, fix_placement
from system_review_graph.packages import build_package_graph


def commit(root):
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "fixture",
        ],
        check=True,
    )


def test_reverse_closure_and_fix_placement(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    a = package(tmp_path, "alpha")
    package(tmp_path, "beta", "import alpha", ["alpha"])
    package(tmp_path, "gamma", "import beta", ["beta"])
    commit(tmp_path)
    (a / "src/alpha/__init__.py").write_text('import sys\nsys.path.insert(0, "bad")\n')
    commit(tmp_path)
    graph = build_package_graph(tmp_path)
    graph["workflows"] = [{"step_id": "route", "packages": ["beta"], "gates": ["verify"]}]
    impact = change_impact(tmp_path, graph, "HEAD~1..HEAD")
    assert impact["packages"] == ["alpha"]
    assert impact["test_packages"] == ["alpha", "beta", "gamma"]
    assert impact["decision_gates"] == ["verify"]
    fix = fix_placement(tmp_path, graph, "HEAD~1..HEAD", ["beta/src/beta/__init__.py"])
    assert {f["kind"] for f in fix["findings"]} == {"import_path_mutation", "fix_outside_owner"}
    assert not fix_placement(tmp_path, graph, "HEAD~1..HEAD", launchers=["alpha/src/alpha/*"])[
        "findings"
    ]


def test_deleted_packages_and_unowned_changes(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    a = package(tmp_path, "alpha")
    package(tmp_path, "beta", deps=["alpha"])
    commit(tmp_path)
    previous = build_package_graph(tmp_path)
    (a / "pyproject.toml").unlink()
    (tmp_path / "shared.txt").write_text("changed")
    commit(tmp_path)
    graph = build_package_graph(tmp_path)
    result = change_impact(tmp_path, graph, "HEAD~1..HEAD", previous)
    assert result["deleted_packages"] == ["alpha"]
    assert result["test_packages"] == ["beta"]
    assert result["conservative_all_tests"]


def test_mutation_ast_aliases_and_read_access():
    import ast

    from system_review_graph.impact import _path_mutations

    tree = ast.parse("""import sys as runtime
from os import environ as env
print(runtime.path[0])
x = runtime.path.copy()
runtime.path += ['x']
env['PYTHONPATH'] = 'x'
env.update(PYTHONPATH='x')
runtime.path.insert(
  0,
  'x',
)
""")
    assert _path_mutations(tree, set(range(1, 12))) == [5, 6, 7, 8]
    assert _path_mutations(tree, {10}) == [8]


def test_deleted_package_without_previous_graph(tmp_path):
    import shutil

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    directory = package(tmp_path, "alpha")
    package(tmp_path, "beta", deps=["alpha"])
    commit(tmp_path)
    shutil.rmtree(directory)
    commit(tmp_path)
    result = change_impact(tmp_path, build_package_graph(tmp_path), "HEAD~1..HEAD")
    assert result["packages"] == ["alpha"]
    assert result["deleted_packages"] == ["alpha"]
    assert result["test_packages"] == ["beta"]
