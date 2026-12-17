from system_review_graph.packages import build_package_graph


def package(root, name, source="", deps=(), extras=""):
    directory = root / name
    (directory / "src" / name).mkdir(parents=True)
    (directory / "pyproject.toml").write_text(
        f'[project]\nname="{name}"\ndependencies={list(deps)!r}\n' + extras
    )
    (directory / "src" / name / "__init__.py").write_text(source)
    return directory


def test_graph(tmp_path):
    package(
        tmp_path,
        "alpha",
        "import beta\nimport gamma\n",
        ["beta"],
        '[project.optional-dependencies]\nextra=["gamma"]\n',
    )
    package(tmp_path, "beta", "import alpha\n", ["gamma"])
    package(tmp_path, "gamma")
    graph = build_package_graph(tmp_path)
    kinds = {f["kind"] for f in graph["findings"]}
    assert kinds == {
        "undeclared_import",
        "declared_but_unused",
        "dependency_cycle",
        "optional_module_load",
    }
    assert graph["dependencies"]["alpha"] == ["beta", "gamma"]


def test_optional_guards_and_nested_imports(tmp_path):
    package(
        tmp_path,
        "alpha",
        """
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import beta
try:
    import beta
except ImportError:
    pass
def run():
    import beta
class Eager:
    import beta
""",
        extras='[project.optional-dependencies]\nextra=["beta"]\n',
    )
    package(tmp_path, "beta")
    graph = build_package_graph(tmp_path)
    eager = [f for f in graph["findings"] if f["kind"] == "optional_module_load"]
    assert len(eager) == 1
    assert eager[0]["line"] == 12


def test_cache_and_deleted_file(tmp_path):
    directory = package(tmp_path, "alpha", "import beta")
    package(tmp_path, "beta")
    first = build_package_graph(tmp_path)
    second = build_package_graph(tmp_path, first, [])
    assert second["stats"]["parsed"] == 0
    assert second["imports"] == first["imports"]
    (directory / "src/alpha/__init__.py").unlink()
    third = build_package_graph(tmp_path, second, ["alpha/src/alpha/__init__.py"])
    assert third["imports"] == []


def test_parse_errors_and_namespace_packages(tmp_path):
    directory = package(tmp_path, "alpha", "this is invalid syntax!")
    (directory / "src/shared").mkdir()
    (directory / "src/shared/a.py").write_text("import beta")
    package(tmp_path, "beta")
    result = build_package_graph(tmp_path)
    assert any(f["kind"] == "parse_error" for f in result["findings"])
    assert result["imports"][0]["target"] == "beta"


def test_relative_namespace_import_and_guard_else(tmp_path):
    a = package(tmp_path, "alpha")
    b = package(tmp_path, "beta")
    (a / "src/shared/alpha").mkdir(parents=True)
    (b / "src/shared/beta").mkdir(parents=True)
    (a / "src/shared/alpha/__init__.py").write_text("from ..beta import run")
    (b / "src/shared/beta/__init__.py").write_text("def run(): pass")
    graph = build_package_graph(tmp_path)
    assert graph["imports"][0]["target"] == "beta"

    from system_review_graph.packages import parse_source

    imports = parse_source("""if TYPE_CHECKING:
    import hidden
else:
    import eager
try:
    import guarded
except ImportError:
    import fallback
""")
    assert [i["module_load"] for i in imports] == [False, True, False, True]


def test_cache_invalidates_changed_metadata_and_same_stat_source(tmp_path):
    import os

    a = package(tmp_path, "alpha", "import beta")
    package(tmp_path, "beta")
    previous = build_package_graph(tmp_path)
    path = a / "src/alpha/__init__.py"
    stat = path.stat()
    path.write_text("import math")
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    result = build_package_graph(tmp_path, previous, ["alpha/src/alpha/__init__.py"])
    assert result["imports"] == []
    (a / "pyproject.toml").write_text('[project]\nname="alpha"\ndependencies=["beta"]')
    result = build_package_graph(tmp_path, result, ["alpha/pyproject.toml"])
    assert result["dependencies"]["alpha"] == ["beta"]
    assert result["stats"]["parsed"] == 0


def test_incremental_matches_full_after_add_rename_and_cache_version(tmp_path):
    a = package(tmp_path, "alpha", "import beta")
    package(tmp_path, "beta")
    old = build_package_graph(tmp_path)
    (a / "src/alpha/__init__.py").rename(a / "src/alpha/worker.py")
    (a / "src/alpha/new.py").write_text("import beta")
    package(tmp_path, "gamma", "import alpha")
    updated = build_package_graph(tmp_path, old, ["alpha/src/alpha/worker.py"])
    fresh = build_package_graph(tmp_path)
    assert {k: v for k, v in updated.items() if k != "stats"} == {
        k: v for k, v in fresh.items() if k != "stats"
    }
    old["cache_version"] = -1
    assert build_package_graph(tmp_path, old)["stats"]["reused"] == 0
