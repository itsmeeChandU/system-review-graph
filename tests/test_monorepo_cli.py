import json
import sys

from test_packages import package

from system_review_graph.cli import main
from system_review_graph.mcp_server import handle_message


def test_cli_and_mcp(tmp_path, capsys):
    package(tmp_path, "alpha")
    out = tmp_path / "graph.json"
    assert main(["package-graph", "--repo", str(tmp_path), "--out", str(out)]) == 0
    assert json.loads(out.read_text())["packages"][0]["name"] == "alpha"
    assert (
        main(
            [
                "environment",
                "--repo",
                str(tmp_path),
                "--graph-path",
                str(out),
                "--interpreter",
                sys.executable,
            ]
        )
        == 0
    )
    assert "findings" in json.loads(capsys.readouterr().out)
    for name, extra in [
        ("srg_package_graph", {}),
        ("srg_environment", {"interpreter": sys.executable}),
    ]:
        response = handle_message(
            {
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": {"repo": str(tmp_path), **extra}},
            }
        )
        assert "result" in response
        assert response["result"]["structuredContent"]["packages"]


def test_diff_commands_cli_mcp_and_invalid_revision(tmp_path, capsys):
    import subprocess

    from test_impact import commit

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    directory = package(tmp_path, "alpha")
    commit(tmp_path)
    (directory / "src/alpha/__init__.py").write_text("import sys\nsys.path.clear()")
    commit(tmp_path)
    for command in ("impact", "fix-placement"):
        assert main([command, "--repo", str(tmp_path), "--diff", "HEAD~1..HEAD"]) == 0
        result = json.loads(capsys.readouterr().out)
        assert result
        response = handle_message(
            {
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "srg_" + command.replace("-", "_"),
                    "arguments": {"repo": str(tmp_path), "diff": "HEAD~1..HEAD"},
                },
            }
        )
        assert response["result"]["structuredContent"] == result
    assert main(["impact", "--repo", str(tmp_path), "--diff", "missing..HEAD"]) == 2
    assert "error" in json.loads(capsys.readouterr().out)
