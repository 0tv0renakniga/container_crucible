from __future__ import annotations

import argparse
import importlib.util
import logging
import sys
from datetime import date
from pathlib import Path

import pytest

from forge import cli
from forge.config import loader, validator
from forge.inspect import ci_runner, detect, prober, stages, venv_plan
from forge.io import SessionIO
from forge.write import compat_gate

_ROOT = Path(__file__).resolve().parent.parent


def _load_script(name: str):
    path = _ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"test_log_script_{name}", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


run_fleet_mod = _load_script("run_fleet")
gen_mod = _load_script("gen_config")
check_mod = _load_script("check_config")


def _make_git_repo(root: Path, name: str, marker: str, content: str) -> Path:
    repo = root / name
    (repo / ".git").mkdir(parents=True)
    (repo / marker).write_text(content, encoding="utf-8")
    return repo


class TestScriptBoundaryLogging:
    def test_run_fleet_logs_paths_skipped_filtered_dryrun_and_summary(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        repo_root = tmp_path / "clones"
        _make_git_repo(repo_root, "alpha", "Makefile", "all:\n\t@true\n")
        _make_git_repo(repo_root, "beta", "Makefile", "all:\n\t@true\n")
        (repo_root / "not_a_git_repo").mkdir(parents=True)
        work_root = tmp_path / "work"

        with caplog.at_level(logging.INFO, logger="forge.scripts.run_fleet"):
            rc, rows = run_fleet_mod.run_fleet(
                repo_root=repo_root,
                work_root=work_root,
                repos=["alpha"],
                dry_run=True,
            )

        assert rc == 0
        assert len(rows) == 1
        msgs = [(r.levelno, r.getMessage()) for r in caplog.records]
        assert any(lvl == logging.INFO and "event=paths_resolved" in m for lvl, m in msgs)
        assert any(
            lvl == logging.WARNING and "event=repos_skipped_no_git" in m and "not_a_git_repo" in m
            for lvl, m in msgs
        )
        assert any(
            lvl == logging.INFO and "event=repos_filtered" in m and "beta" in m
            for lvl, m in msgs
        )
        assert any(
            lvl == logging.INFO and "event=dry_run_command" in m and "alpha" in m
            for lvl, m in msgs
        )
        assert any(lvl == logging.INFO and "event=summary_written" in m for lvl, m in msgs)

    def test_run_fleet_logs_nonzero_missing_artifact_and_canonical_mismatch(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo_root = tmp_path / "clones"
        _make_git_repo(repo_root, "ok_no_artifact", "Makefile", "all:\n\t@true\n")
        _make_git_repo(repo_root, "boom", "Makefile", "all:\n\t@true\n")
        work_root = tmp_path / "work"

        orig_load = run_fleet_mod._load_sibling

        class _MismatchGen:
            @staticmethod
            def build_starter_config(repo_path: Path, **_kw):
                return (
                    {
                        "repo_name": "relative/wrong",
                        "image_name": "forge-test",
                        "build_cmd": "true",
                    },
                    [],
                )

        monkeypatch.setattr(
            run_fleet_mod,
            "_load_sibling",
            lambda name: _MismatchGen if name == "gen_config" else orig_load(name),
        )

        def fake_runner(_cmd: list[str], cwd: Path) -> tuple[int, str]:
            if cwd.name == "boom":
                return 2, "compiler error"
            return 0, "done"

        with caplog.at_level(logging.INFO, logger="forge.scripts.run_fleet"):
            rc, _ = run_fleet_mod.run_fleet(
                repo_root=repo_root,
                work_root=work_root,
                runner=fake_runner,
            )

        assert rc == 1
        msgs = [(r.levelno, r.getMessage()) for r in caplog.records]
        assert any(
            lvl == logging.WARNING and "event=canonical_repo_name_mismatch" in m
            for lvl, m in msgs
        )
        assert any(
            lvl == logging.WARNING and "event=preflight_failed" in m
            for lvl, m in msgs
        )

        # Now restore real gen_config to hit execution nonzero & missing_artifact
        caplog.clear()
        monkeypatch.setattr(run_fleet_mod, "_load_sibling", orig_load)
        with caplog.at_level(logging.INFO, logger="forge.scripts.run_fleet"):
            rc2, _ = run_fleet_mod.run_fleet(
                repo_root=repo_root,
                work_root=tmp_path / "work2",
                runner=fake_runner,
            )
        assert rc2 == 1
        msgs2 = [(r.levelno, r.getMessage()) for r in caplog.records]
        assert any(
            lvl == logging.ERROR and "event=forge_exit_nonzero" in m and "hint=" in m
            for lvl, m in msgs2
        )
        assert any(
            lvl == logging.WARNING and "event=missing_artifact" in m and "Containerfile" in m
            for lvl, m in msgs2
        )

    def test_gen_and_check_scripts_log_missing_and_fallback_conditions(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.INFO, logger="forge.scripts.gen_config"):
            assert gen_mod.main(["--repo", str(tmp_path / "nope")]) == 1
        assert any(
            r.levelno == logging.ERROR and "event=repo_missing" in r.getMessage()
            for r in caplog.records
        )

        # Empty dir triggers unknown project + missing test signal + floating :latest warning
        empty_repo = tmp_path / "empty_repo"
        empty_repo.mkdir()
        caplog.clear()
        with caplog.at_level(logging.INFO, logger="forge.scripts.gen_config"):
            gen_mod.build_starter_config(empty_repo, base_image="quay.io/org/app:latest")
        gen_msgs = [(r.levelno, r.getMessage()) for r in caplog.records]
        assert any(lvl == logging.WARNING and "event=project_detection_unknown" in m for lvl, m in gen_msgs)
        assert any(lvl == logging.WARNING and "event=test_signal_missing" in m for lvl, m in gen_msgs)
        assert any(lvl == logging.WARNING and "event=floating_base_image" in m for lvl, m in gen_msgs)

        # check_config logs relative repo_name, missing file, and venv conflict
        cfg = tmp_path / "rel.yaml"
        cfg.write_text("repo_name: empty_repo\n", encoding="utf-8")
        caplog.clear()
        with caplog.at_level(logging.INFO, logger="forge.scripts.check_config"):
            res = check_mod.inspect_config(cfg, check_repo_exists=True)
        assert res["ok"] is True
        chk_msgs = [(r.levelno, r.getMessage()) for r in caplog.records]
        assert any(lvl == logging.WARNING and "event=relative_repo_name" in m for lvl, m in chk_msgs)
        assert any(lvl == logging.WARNING and "event=no_test_signals" in m for lvl, m in chk_msgs)

        caplog.clear()
        with caplog.at_level(logging.ERROR, logger="forge.scripts.check_config"):
            assert check_mod.main([str(tmp_path / "missing.yaml")]) == 1
        assert any(
            "event=config_load_failed" in r.getMessage() and "hint=" in r.getMessage()
            for r in caplog.records
        )


class TestCoreBoundaryLogging:
    def test_cli_logs_podman_missing_and_relative_repo_and_nonzero(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        monkeypatch.setattr(cli.shutil, "which", lambda _name: None)
        with caplog.at_level(logging.WARNING, logger="forge.cli"):
            assert cli.main(["-c", str(tmp_path / "cfg.yaml")]) == 1
        assert any(
            r.levelno == logging.ERROR and "event=podman_missing" in r.getMessage()
            for r in caplog.records
        )

        # Relative repo_name + non-zero Prober exit
        repo = tmp_path / "myrepo"
        repo.mkdir()
        (repo / "Makefile").write_text("all:\n\t@true\n", encoding="utf-8")
        cfg = tmp_path / "config.yaml"
        cfg.write_text("repo_name: myrepo\n", encoding="utf-8")

        class _FailProber:
            def __init__(self, *_a, **_kw) -> None:
                pass

            def run(self) -> int:
                return 3

        monkeypatch.setattr(cli.shutil, "which", lambda _name: "/usr/bin/podman")
        monkeypatch.setattr(cli, "Prober", _FailProber)
        monkeypatch.chdir(tmp_path)
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="forge.cli"):
            assert cli.main(["-c", str(cfg)]) == 3
        cli_msgs = [(r.levelno, r.getMessage()) for r in caplog.records]
        assert any(lvl == logging.WARNING and "event=relative_repo_name_resolved" in m for lvl, m in cli_msgs)
        assert any(lvl == logging.ERROR and "event=prober_exit_nonzero" in m for lvl, m in cli_msgs)

    def test_loader_and_validator_log_fallbacks_and_errors(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        empty_yaml = tmp_path / "empty.yaml"
        empty_yaml.write_text("", encoding="utf-8")
        with caplog.at_level(logging.INFO, logger="forge.config.loader"):
            assert loader.load_config_file(empty_yaml) == {}
            loader.load_config(overrides={"image_name": "demo", "env": {"API_TOKEN": "supersecret"}})
        loader_msgs = [(r.levelno, r.getMessage()) for r in caplog.records]
        assert any(lvl == logging.WARNING and "event=empty_config_fallback" in m for lvl, m in loader_msgs)
        assert any(lvl == logging.INFO and "event=overrides_applied" in m for lvl, m in loader_msgs)
        # Ensure override secret values are never logged
        assert all("supersecret" not in m for _, m in loader_msgs)

        bad_json = tmp_path / "bad.json"
        bad_json.write_text("{broken", encoding="utf-8")
        caplog.clear()
        with caplog.at_level(logging.ERROR, logger="forge.config.loader"), pytest.raises(ValueError):
            loader.load_config_file(bad_json)
        assert any("event=config_parse_failed" in r.getMessage() for r in caplog.records)

        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="forge.config.validator"):
            res = validator.validate_config(
                {"repo_name": "missing_dir", "unknown_field": 1},
                base_dir=tmp_path,
                check_repo_exists=True,
            )
        assert not res.ok
        val_msgs = [(r.levelno, r.getMessage()) for r in caplog.records]
        assert any(lvl == logging.WARNING and "event=relative_repo_name" in m for lvl, m in val_msgs)
        assert any(lvl == logging.ERROR and "event=repo_name_missing" in m for lvl, m in val_msgs)
        assert any(lvl == logging.WARNING and "event=validation_warning" in m for lvl, m in val_msgs)

    def test_io_logs_errors_and_redacts_secrets(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        io = SessionIO(work_dir=tmp_path, echo=False)
        with caplog.at_level(logging.WARNING, logger="forge.io"):
            rc_empty, _ = io.stream([])
            rc_missing, _ = io.stream(["definitely-not-a-real-forge-binary-xyz"])
            rc_fail, _ = io.stream(
                [sys.executable, "-c", "import sys; sys.exit(2)", "--token", "TOPSECRET123", "API_KEY=VALSECRET456"]
            )
        assert rc_empty == 127
        assert rc_missing == 127
        assert rc_fail == 2
        msgs = [(r.levelno, r.getMessage()) for r in caplog.records]
        assert any(lvl == logging.ERROR and "event=empty_command" in m for lvl, m in msgs)
        assert any(lvl == logging.ERROR and "event=exec_oserror" in m for lvl, m in msgs)
        assert any(lvl == logging.WARNING and "event=exec_nonzero" in m for lvl, m in msgs)
        assert all("TOPSECRET123" not in m and "VALSECRET456" not in m for _, m in msgs)

    def test_compat_gate_logs_fallback_expired_waiver_and_no_fallback_error(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING, logger="forge.write.compat_gate"):
            compat_gate.parse_findings({"mystery_key": 1})
            finding = compat_gate.VulnerabilityFinding(vuln_id="CVE-1", package="foo")
            expired = compat_gate.Waiver(
                vuln_id="CVE-1",
                package="foo",
                owner="alice",
                reason="temp",
                expires=date(2020, 1, 1),
            )
            compat_gate.evaluate_compat_gate(
                [finding],
                compat_check=lambda _f: False,
                waivers=[expired],
                today=date(2026, 1, 1),
            )
        msgs = [(r.levelno, r.getMessage()) for r in caplog.records]
        assert any(lvl == logging.WARNING and "event=generic_findings_fallback" in m for lvl, m in msgs)
        assert any(lvl == logging.WARNING and "event=waiver_expired" in m for lvl, m in msgs)
        assert any(lvl == logging.ERROR and "event=gate_rejected_no_fallback" in m for lvl, m in msgs)

    def test_inspect_modules_log_edge_cases(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        # detect: unknown + missing + py2 fallback
        missing = tmp_path / "does_not_exist"
        empty = tmp_path / "plain"
        empty.mkdir()
        (empty / "old.py").write_text("print 'py2'\nimport os\n", encoding="utf-8")

        with caplog.at_level(logging.WARNING, logger="forge.inspect.detect"):
            detect.detect_project(missing)
            detect.detect_project(empty)
            detect.scan_python(empty)
        det_msgs = [(r.levelno, r.getMessage()) for r in caplog.records]
        assert any(lvl == logging.WARNING and "event=repo_missing" in m for lvl, m in det_msgs)
        assert any(lvl == logging.WARNING and "event=project_unknown" in m for lvl, m in det_msgs)
        assert any(lvl == logging.WARNING and "event=ast_parse_fallback_summary" in m for lvl, m in det_msgs)

        # stages: empty BuildEnv prefix fallback + cycle error
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="forge.inspect.stages"):
            stages.BuildEnv(prefixes=[])
            with pytest.raises(ValueError):
                stages.order_stages(
                    [
                        stages.BuildStage(kind="submodule", name="a", script="true", depends_on=["b"]),
                        stages.BuildStage(kind="submodule", name="b", script="true", depends_on=["a"]),
                    ]
                )
        st_msgs = [(r.levelno, r.getMessage()) for r in caplog.records]
        assert any(lvl == logging.WARNING and "event=build_env_default_prefix" in m for lvl, m in st_msgs)
        assert any(lvl == logging.ERROR and "event=cyclic_stage_dependency" in m for lvl, m in st_msgs)

        # venv_plan: bad pyproject + dependency conflict
        bad_py = tmp_path / "bad_py"
        bad_py.mkdir()
        (bad_py / "pyproject.toml").write_text("[broken", encoding="utf-8")
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="forge.inspect.venv_plan"):
            venv_plan.read_local_pyproject_meta(bad_py)
            venv_plan.build_venv_install_plan(
                [
                    venv_plan.LocalPythonProject(
                        name="pkg",
                        path="/app/pkg",
                        dependencies=["numpy==2.0.0"],
                    )
                ],
                constraints=["numpy==1.26.4"],
            )
        vp_msgs = [(r.levelno, r.getMessage()) for r in caplog.records]
        assert any(lvl == logging.WARNING and "event=pyproject_read_failed" in m for lvl, m in vp_msgs)
        assert any(lvl == logging.ERROR and "event=dependency_conflict" in m for lvl, m in vp_msgs)

        # ci_runner: test_signal_miss + regression_failed
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="forge.inspect.ci_runner"):
            ci_runner.detect_test_signals(empty)
            ci_runner.run_regression_suite(
                empty,
                build_ok=True,
                enabled=True,
                test_cmd="false",
                runner=lambda _c: (1, "failed"),
            )
        ci_msgs = [(r.levelno, r.getMessage()) for r in caplog.records]
        assert any(lvl == logging.WARNING and "event=test_signal_miss" in m for lvl, m in ci_msgs)
        assert any(lvl == logging.ERROR and "event=regression_failed" in m for lvl, m in ci_msgs)

        # prober: stage_config_error + invalid_work_dir
        caplog.clear()
        args = argparse.Namespace(config="c.yaml", max_loops=1, verify=False, keep=False, mode=None)
        with caplog.at_level(logging.WARNING, logger="forge.inspect.prober"):
            p = prober.Prober(
                {
                    "repo_name": str(empty),
                    "image_name": "demo",
                    "submodule_builds": [{"name": "bad name!", "script": "true"}],
                },
                tmp_path / "c.yaml",
                args,
                work_dir=empty,
                io=SessionIO(work_dir=tmp_path / "work", echo=False),
            )
            assert p.stage_error is not None
            with pytest.raises(ValueError):
                p.stage_context()
        pr_msgs = [(r.levelno, r.getMessage()) for r in caplog.records]
        assert any(lvl == logging.ERROR and "event=stage_config_error" in m for lvl, m in pr_msgs)
        assert any(lvl == logging.ERROR and "event=invalid_work_dir" in m for lvl, m in pr_msgs)
