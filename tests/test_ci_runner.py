from __future__ import annotations

import subprocess
from pathlib import Path

from forge.config.validator import validate_config
from forge.inspect.ci_runner import (
    check_git_sync_guardrails,
    detect_test_signals,
    plan_ci_runner,
    run_regression_suite,
)


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    (repo / "tracked.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "tracked.py"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)


class TestDetectTestSignals:
    def test_empty_repo_has_no_signals(self, tmp_path: Path) -> None:
        sig = detect_test_signals(tmp_path)
        assert sig.has_gitlab_ci is False
        assert sig.has_github_workflows is False
        assert sig.test_dirs == []
        assert sig.makefile_test_targets == []
        assert sig.suggested_cmd is None

    def test_detects_gitlab_ci_pytest_and_singular_test_dir(self, tmp_path: Path) -> None:
        (tmp_path / ".gitlab-ci.yml").write_text("test:\n  script: pytest\n", encoding="utf-8")
        (tmp_path / "test").mkdir()
        (tmp_path / "test" / "test_core.py").write_text("def test_ok(): pass\n", encoding="utf-8")
        (tmp_path / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf-8")

        sig = detect_test_signals(tmp_path)
        assert sig.has_gitlab_ci is True
        assert ".gitlab-ci.yml" in sig.ci_configs
        assert sig.test_dirs == ["test"]
        assert sig.has_pytest_config is True
        assert sig.suggested_cmd == "pytest test"

    def test_detects_makefile_test_targets_fallback(self, tmp_path: Path) -> None:
        (tmp_path / "Makefile").write_text(
            "all:\n\t@true\ncheck:\n\t@true\ntest-unit:\n\t@true\n",
            encoding="utf-8",
        )
        sig = detect_test_signals(tmp_path)
        assert sig.makefile_test_targets == ["check", "test-unit"]
        assert sig.suggested_cmd == "make check"


class TestGitSyncGuardrailsAndCIPlan:
    def test_warns_on_untracked_and_modified_files(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        _init_git_repo(repo)
        clean = check_git_sync_guardrails(repo)
        assert clean.is_git_repo is True
        assert clean.clean is True
        assert clean.warnings == []

        (repo / "untracked.py").write_text("y = 2\n", encoding="utf-8")
        (repo / "tracked.py").write_text("x = 99\n", encoding="utf-8")
        dirty = check_git_sync_guardrails(repo, runner_name="gitlab-ci-local")
        assert dirty.clean is False
        assert "untracked.py" in dirty.untracked
        assert "tracked.py" in dirty.modified
        joined = "\n".join(dirty.warnings)
        assert "untracked" in joined.lower()
        assert "uncommitted" in joined.lower()
        assert "gitlab-ci-local" in joined

    def test_plan_ci_runner_reports_availability_and_sync_warnings(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        _init_git_repo(repo)
        (repo / ".gitlab-ci.yml").write_text("test:\n  script: pytest\n", encoding="utf-8")
        (repo / "scratch.py").write_text("draft = True\n", encoding="utf-8")

        missing_plan = plan_ci_runner(repo, which_fn=lambda _: None)
        assert missing_plan["available"] is False
        assert missing_plan["command"] is None
        assert any("untracked" in w.lower() for w in missing_plan["warnings"])
        assert any("not found" in w.lower() for w in missing_plan["warnings"])

        avail_plan = plan_ci_runner(
            repo,
            preferred_runner="gitlab-ci-local",
            which_fn=lambda name: "/usr/local/bin/gitlab-ci-local" if name == "gitlab-ci-local" else None,
        )
        assert avail_plan["available"] is True
        assert avail_plan["command"] == "gitlab-ci-local"
        assert any("untracked" in w.lower() for w in avail_plan["warnings"])


class TestRunRegressionSuite:
    def test_status_separation_build_fail_and_skipped(self, tmp_path: Path) -> None:
        called = False

        def runner(cmd: str) -> tuple[int, str]:
            nonlocal called
            called = True
            return 0, "ok"

        # build failed -> never runs tests
        r_fail = run_regression_suite(tmp_path, build_ok=False, runner=runner, enabled=True)
        assert r_fail.build_status == "build_fail"
        assert r_fail.regression_status == "skipped_no_tests"
        assert r_fail.ok is False
        assert called is False

        # opt-in disabled -> build_pass + skipped_no_tests
        r_off = run_regression_suite(tmp_path, build_ok=True, runner=runner, enabled=False)
        assert r_off.build_status == "build_pass"
        assert r_off.regression_status == "skipped_no_tests"
        assert r_off.ok is True
        assert r_off.summary() == "build_pass | skipped_no_tests"
        assert called is False

        # enabled, no tests detected -> build_pass + skipped_no_tests
        r_none = run_regression_suite(tmp_path, build_ok=True, runner=runner, enabled=True)
        assert r_none.build_status == "build_pass"
        assert r_none.regression_status == "skipped_no_tests"
        assert called is False

    def test_regression_pass_and_fail(self, tmp_path: Path) -> None:
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_demo.py").write_text("def test_a(): pass\n", encoding="utf-8")

        r_pass = run_regression_suite(
            tmp_path,
            build_ok=True,
            runner=lambda cmd: (0, f"ran: {cmd}"),
            enabled=True,
        )
        assert r_pass.build_status == "build_pass"
        assert r_pass.regression_status == "regression_pass"
        assert r_pass.command == "pytest tests"
        assert r_pass.ok is True
        assert r_pass.summary() == "build_pass | regression_pass"

        r_fail = run_regression_suite(
            tmp_path,
            build_ok=True,
            runner=lambda cmd: (2, "2 failed"),
            test_cmd="pytest -k smoke",
            enabled=True,
        )
        assert r_fail.build_status == "build_pass"
        assert r_fail.regression_status == "regression_fail"
        assert r_fail.returncode == 2
        assert r_fail.ok is False
        assert r_fail.summary() == "build_pass | regression_fail (rc=2)"


class TestValidatorSlice5And6Keys:
    def test_accepts_slice5_and_slice6_keys_without_unknown_warnings(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        cfg = {
            "repo_name": str(repo),
            "editable": True,
            "no_build_isolation": True,
            "pip_constraints": ["numpy<2"],
            "extra_python_projects": [{"name": "core", "path": "/app/extras/core"}],
            "run_regression_tests": True,
            "ci_runner": "gitlab-ci-local",
        }
        res = validate_config(cfg)
        assert res.ok is True
        assert res.warnings == []

    def test_rejects_invalid_slice5_and_slice6_types(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        cfg = {
            "repo_name": str(repo),
            "editable": "yes",
            "run_regression_tests": 1,
            "ci_runner": "jenkins",
            "extra_python_projects": [{"name": ""}],
        }
        res = validate_config(cfg)
        assert res.ok is False
        joined = "\n".join(res.errors)
        assert "editable" in joined
        assert "run_regression_tests" in joined
        assert "ci_runner" in joined
        assert "extra_python_projects[0].name" in joined
        assert "extra_python_projects[0].path" in joined
