from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from forge import cli

_ROOT = Path(__file__).resolve().parent.parent


def _load_script(name: str):
    path = _ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


fleet_runner = _load_script("run_fleet")
gen_mod = _load_script("gen_config")


def _make_git_repo(root: Path, name: str, marker: str, content: str) -> Path:
    repo = root / name
    (repo / ".git").mkdir(parents=True)
    (repo / marker).write_text(content, encoding="utf-8")
    return repo


class TestPathParity:
    def test_cli_validates_relative_repo_name_against_config_dir(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        cfg_dir = tmp_path / "configs"
        repo = cfg_dir / "myrepo"
        repo.mkdir(parents=True)
        (repo / "Makefile").write_text("all:\n\t@true\n", encoding="utf-8")
        cfg_path = cfg_dir / "config.yaml"
        cfg_path.write_text("repo_name: myrepo\n", encoding="utf-8")

        captured: dict[str, object] = {}

        class FakeProber:
            def __init__(self, cfg, cpath, args, work_dir=None, io=None):
                captured["repo_name"] = cfg["repo_name"]

            def run(self) -> int:
                return 0

        # Run from a DIFFERENT cwd than cfg_dir
        other_cwd = tmp_path / "other"
        other_cwd.mkdir()
        monkeypatch.chdir(other_cwd)
        monkeypatch.setattr(cli.shutil, "which", lambda _name: "/usr/bin/podman")
        monkeypatch.setattr(cli, "Prober", FakeProber)

        rc = cli.main(["-c", str(cfg_path)])
        assert rc == 0
        assert captured["repo_name"] == str(repo.resolve())

    def test_gen_config_resolves_relative_repo_name(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        repo = tmp_path / "relrepo"
        repo.mkdir()
        (repo / "Makefile").write_text("all:\n\t@true\n", encoding="utf-8")
        monkeypatch.chdir(tmp_path)
        cfg, _ = gen_mod.build_starter_config(Path("relrepo"))
        assert cfg["repo_name"] == str(repo.resolve())


class TestRunFleetScript:
    def test_dry_run_stages_matrix_configs_and_tsv_summary(self, tmp_path: Path) -> None:
        repo_root = tmp_path / "clones"
        _make_git_repo(repo_root, "alpha", "Makefile", "all:\n\t@true\n")
        _make_git_repo(repo_root, "beta", "pyproject.toml", '[project]\nname = "beta"\n')
        work_root = tmp_path / "work"

        rc, rows = fleet_runner.run_fleet(
            repo_root=repo_root,
            work_root=work_root,
            with_hardening=True,
            dry_run=True,
        )
        assert rc == 0
        assert [r["repo"] for r in rows] == ["alpha", "beta"]
        assert all(r["preflight"] == "pass" and r["run_status"] == "dry-run" for r in rows)
        assert (work_root / "matrix.md").is_file()
        assert (work_root / "alpha" / "config.yaml").is_file()
        assert (work_root / "beta" / "config.yaml").is_file()
        summary = (work_root / "fleet_summary.tsv").read_text(encoding="utf-8")
        assert "alpha" in summary and "beta" in summary and "dry-run" in summary

    def test_run_with_mocked_runner_and_json_summary(self, tmp_path: Path) -> None:
        repo_root = tmp_path / "clones"
        _make_git_repo(repo_root, "ok_repo", "Makefile", "all:\n\t@true\n")
        _make_git_repo(repo_root, "fail_repo", "Makefile", "all:\n\t@true\n")
        work_root = tmp_path / "work"
        calls: list[tuple[list[str], Path]] = []

        def fake_runner(cmd: list[str], cwd: Path) -> tuple[int, str]:
            calls.append((cmd, cwd))
            if cwd.name == "fail_repo":
                return 1, "boom: build failed"
            return 0, "ok"

        rc, rows = fleet_runner.run_fleet(
            repo_root=repo_root,
            work_root=work_root,
            summary_format="json",
            verify=True,
            max_loops=2,
            jobs=2,
            runner=fake_runner,
        )
        assert rc == 1
        assert len(calls) == 2
        assert all("--verify" in c for c, _ in calls)
        by_repo = {r["repo"]: r for r in rows}
        assert by_repo["ok_repo"]["run_status"] == "pass"
        assert by_repo["fail_repo"]["run_status"] == "fail"
        assert "boom" in by_repo["fail_repo"]["notes"]
        saved = json.loads((work_root / "fleet_summary.json").read_text(encoding="utf-8"))
        assert len(saved) == 2

    def test_missing_repo_root_and_data_dir_guardrail(self, tmp_path: Path) -> None:
        rc, rows = fleet_runner.run_fleet(
            repo_root=tmp_path / "empty",
            work_root=tmp_path / "work",
            dry_run=True,
        )
        assert rc == 1
        assert rows == []

        bad_work = _ROOT / "src" / "forge" / "data" / "bad_work"
        assert fleet_runner.main(["--repo-root", str(tmp_path), "--work-root", str(bad_work)]) == 1
