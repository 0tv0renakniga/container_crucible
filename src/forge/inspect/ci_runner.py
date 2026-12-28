from __future__ import annotations

import logging
import re
import shutil
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_MAKEFILE_NAMES = ("Makefile", "makefile", "GNUmakefile")
_MAKE_TARGET_RX = re.compile(r"^([A-Za-z_][\w.-]*)\s*:(?![=])")
_TEST_TARGET_NAMES = frozenset({"test", "tests", "check", "pytest"})
_CI_RUNNERS = ("gitlab-ci-local", "gitlab-runner")


@dataclass
class TestSignals:
    """Detected regression-test and CI/CD signals for a repository."""

    has_gitlab_ci: bool = False
    has_github_workflows: bool = False
    ci_configs: list[str] = field(default_factory=list)
    test_dirs: list[str] = field(default_factory=list)
    has_pytest_config: bool = False
    has_unittest_files: bool = False
    makefile_test_targets: list[str] = field(default_factory=list)
    suggested_cmd: str | None = None


@dataclass
class GitSyncStatus:
    """Local git cleanliness snapshot used to warn isolated CI runners."""

    is_git_repo: bool
    untracked: list[str] = field(default_factory=list)
    modified: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        return not self.untracked and not self.modified


@dataclass
class RegressionReport:
    """Separated build vs regression-test outcome."""

    build_status: str
    regression_status: str
    command: str | None = None
    returncode: int | None = None
    output: str = ""
    warnings: list[str] = field(default_factory=list)
    signals: TestSignals | None = None

    @property
    def ok(self) -> bool:
        return self.build_status == "build_pass" and self.regression_status in (
            "regression_pass",
            "skipped_no_tests",
        )

    def summary(self) -> str:
        base = f"{self.build_status} | {self.regression_status}"
        if self.regression_status == "regression_fail" and self.returncode is not None:
            return f"{base} (rc={self.returncode})"
        return base


def _read_text_safe(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        logger.warning(
            "boundary=inspect.ci_runner event=file_read_error path=%s error=%s",
            path,
            exc,
        )
        return ""


def _find_makefile_test_targets(repo: Path) -> list[str]:
    mk = next((repo / n for n in _MAKEFILE_NAMES if (repo / n).is_file()), None)
    if mk is None:
        return []
    found: list[str] = []
    seen: set[str] = set()
    for line in _read_text_safe(mk).splitlines():
        if not line or line.startswith(("\t", " ", "#")):
            continue
        m = _MAKE_TARGET_RX.match(line.strip())
        if not m:
            continue
        name = m.group(1)
        if (name in _TEST_TARGET_NAMES or name.startswith(("test-", "test_"))) and name not in seen:
            seen.add(name)
            found.append(name)
    return found


def detect_test_signals(repo: Path) -> TestSignals:
    """Inspect ``repo`` read-only for test suites and CI definitions."""
    root = Path(repo)
    sig = TestSignals()
    if not root.is_dir():
        logger.warning(
            "boundary=inspect.ci_runner event=repo_missing path=%s "
            'hint="Verify repository directory exists before scanning test signals"',
            root,
        )
        return sig

    if (root / ".gitlab-ci.yml").is_file():
        sig.has_gitlab_ci = True
        sig.ci_configs.append(".gitlab-ci.yml")
    if (root / ".github" / "workflows").is_dir():
        sig.has_github_workflows = True
        sig.ci_configs.append(".github/workflows")

    for cand in ("tests", "test"):
        if (root / cand).is_dir():
            sig.test_dirs.append(cand)

    if (
        (root / "pytest.ini").is_file()
        or (root / "tox.ini").is_file()
        or (
            (root / "pyproject.toml").is_file()
            and "[tool.pytest" in _read_text_safe(root / "pyproject.toml")
        )
        or (
            (root / "setup.cfg").is_file()
            and "[tool:pytest]" in _read_text_safe(root / "setup.cfg")
        )
    ):
        sig.has_pytest_config = True

    test_files: list[Path] = []
    search_dirs = [root / d for d in sig.test_dirs] or [root]
    for sdir in search_dirs:
        try:
            for item in sdir.iterdir():
                if item.is_file() and item.suffix == ".py" and (
                    item.name.startswith("test_")
                    or item.name.endswith("_test.py")
                    or item.name == "run_all.py"
                ):
                    test_files.append(item)
        except OSError as exc:
            logger.warning(
                "boundary=inspect.ci_runner event=dir_scan_error path=%s error=%s",
                sdir,
                exc,
            )
            continue
    sig.has_unittest_files = bool(test_files)

    sig.makefile_test_targets = _find_makefile_test_targets(root)

    if sig.has_pytest_config:
        target = f" {sig.test_dirs[0]}" if sig.test_dirs else ""
        sig.suggested_cmd = f"pytest{target}"
    elif sig.test_dirs and test_files:
        sig.suggested_cmd = f"pytest {sig.test_dirs[0]}"
    elif sig.has_unittest_files:
        sig.suggested_cmd = "python -m unittest discover"
    elif sig.makefile_test_targets:
        sig.suggested_cmd = f"make {sig.makefile_test_targets[0]}"

    if sig.suggested_cmd is None:
        logger.warning(
            "boundary=inspect.ci_runner event=test_signal_miss path=%s "
            'hint="Specify test_cmd manually in config.yaml if regression tests exist"',
            root,
        )

    return sig


def check_git_sync_guardrails(
    repo: Path,
    *,
    runner_name: str = "isolated CI runner",
) -> GitSyncStatus:
    """Warn if untracked/uncommitted local edits would be ignored by CI runners."""
    root = Path(repo)
    if not (root / ".git").exists():
        return GitSyncStatus(is_git_repo=False)

    if not shutil.which("git"):
        logger.warning(
            "boundary=inspect.ci_runner event=git_missing path=%s "
            'hint="Install git or add it to PATH to enable CI sync guardrails"',
            root,
        )
        return GitSyncStatus(
            is_git_repo=True,
            warnings=["git not found in PATH; unable to verify local change sync for CI runner."],
        )

    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        logger.warning(
            "boundary=inspect.ci_runner event=git_status_oserror path=%s error=%s",
            root,
            exc,
        )
        return GitSyncStatus(
            is_git_repo=True,
            warnings=[f"Could not inspect git status for CI sync guardrails: {exc}"],
        )

    if proc.returncode != 0:
        logger.warning(
            "boundary=inspect.ci_runner event=git_status_failed path=%s rc=%d",
            root,
            proc.returncode,
        )
        return GitSyncStatus(
            is_git_repo=True,
            warnings=["git status failed; unable to verify local change sync for CI runner."],
        )

    untracked: list[str] = []
    modified: list[str] = []
    for line in proc.stdout.splitlines():
        if len(line) < 4:
            continue
        code = line[:2]
        path = line[3:]
        if code == "??":
            untracked.append(path)
        else:
            modified.append(path)

    warnings: list[str] = []
    if untracked:
        warnings.append(
            f"{len(untracked)} untracked file(s) present; {runner_name} will ignore untracked "
            "local files unless committed or explicitly synced."
        )
    if modified:
        warnings.append(
            f"{len(modified)} uncommitted change(s) present; {runner_name} runs against "
            "committed HEAD unless changes are committed or mounted."
        )
    return GitSyncStatus(
        is_git_repo=True,
        untracked=untracked,
        modified=modified,
        warnings=warnings,
    )


def plan_ci_runner(
    repo: Path,
    *,
    preferred_runner: str | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
) -> dict[str, Any]:
    """Build a side-effect-free plan for running ``.gitlab-ci.yml`` locally."""
    signals = detect_test_signals(repo)
    if not signals.has_gitlab_ci:
        logger.warning(
            "boundary=inspect.ci_runner event=gitlab_ci_missing path=%s "
            'hint="Add .gitlab-ci.yml to enable local CI runner planning"',
            repo,
        )
        return {
            "available": False,
            "runner": None,
            "command": None,
            "warnings": ["No .gitlab-ci.yml found in repository."],
        }

    candidates = (
        (preferred_runner,)
        if preferred_runner and preferred_runner != "auto"
        else _CI_RUNNERS
    )
    chosen = next((name for name in candidates if which_fn(name)), None)
    runner_label = chosen or (preferred_runner if preferred_runner not in (None, "auto") else "gitlab-ci-local / gitlab-runner")
    sync = check_git_sync_guardrails(repo, runner_name=runner_label)
    warnings = list(sync.warnings)
    if chosen is None:
        logger.warning(
            "boundary=inspect.ci_runner event=ci_runner_missing runner=%s "
            'hint="Install gitlab-ci-local or gitlab-runner to run CI locally"',
            runner_label,
        )
        warnings.append(
            f"Requested CI runner ({runner_label}) not found in PATH; install it to run locally."
        )
        cmd = None
    elif chosen == "gitlab-ci-local":
        cmd = "gitlab-ci-local"
    else:
        cmd = "gitlab-runner exec docker"

    return {
        "available": chosen is not None,
        "runner": chosen,
        "command": cmd,
        "warnings": warnings,
    }


def run_regression_suite(
    repo: Path,
    *,
    build_ok: bool,
    runner: Callable[[str], tuple[int, str]],
    test_cmd: str | None = None,
    enabled: bool = False,
    check_ci_sync: bool = False,
) -> RegressionReport:
    """Opt-in regression-test executor with clear status separation."""
    signals = detect_test_signals(repo)
    if not build_ok:
        logger.warning(
            "boundary=inspect.ci_runner event=regression_skipped reason=build_failed repo=%s",
            repo,
        )
        return RegressionReport(
            build_status="build_fail",
            regression_status="skipped_no_tests",
            warnings=["Skipped regression tests because build failed."],
            signals=signals,
        )

    if not enabled:
        return RegressionReport(
            build_status="build_pass",
            regression_status="skipped_no_tests",
            signals=signals,
        )

    cmd = test_cmd if (test_cmd and test_cmd.strip()) else signals.suggested_cmd
    if not cmd:
        logger.warning(
            "boundary=inspect.ci_runner event=regression_skipped reason=no_tests repo=%s "
            'hint="Provide explicit test_cmd to run regression tests"',
            repo,
        )
        return RegressionReport(
            build_status="build_pass",
            regression_status="skipped_no_tests",
            warnings=["No regression test suite detected and no explicit test_cmd provided."],
            signals=signals,
        )

    warnings: list[str] = []
    if check_ci_sync or signals.has_gitlab_ci:
        warnings.extend(check_git_sync_guardrails(repo).warnings)

    rc, out = runner(cmd)
    status = "regression_pass" if rc == 0 else "regression_fail"
    if rc != 0:
        logger.error(
            "boundary=inspect.ci_runner event=regression_failed repo=%s cmd=%s rc=%d "
            'hint="Inspect test output or run test_cmd directly to diagnose"',
            repo,
            cmd,
            rc,
        )
    return RegressionReport(
        build_status="build_pass",
        regression_status=status,
        command=cmd,
        returncode=rc,
        output=out,
        warnings=warnings,
        signals=signals,
    )


def build_verify_run_cmd(
    image: str,
    *,
    read_only: bool = False,
    drop_caps: bool = False,
    tmpfs_paths: Sequence[str] = ("/tmp",),
    test_cmd: str | None = None,
) -> list[str]:
    """Construct a ``podman run --rm`` command for ``--verify`` smoke checks."""
    cmd = ["podman", "run", "--rm"]
    if read_only:
        cmd.append("--read-only")
        for mp in dict.fromkeys(tmpfs_paths):
            cmd.extend(["--tmpfs", f"{mp}:rw,nosuid,nodev"])
    if drop_caps:
        cmd.extend(["--cap-drop=ALL", "--security-opt=no-new-privileges"])
    cmd.append(image)
    if test_cmd and test_cmd.strip():
        cmd.extend(["/bin/bash", "-lc", test_cmd])
    return cmd


def verify_smoke_run(
    image: str,
    *,
    runner: Callable[[list[str]], tuple[int, str]],
    read_only: bool = False,
    drop_caps: bool = False,
    tmpfs_paths: Sequence[str] = ("/tmp",),
    test_cmd: str | None = None,
) -> RegressionReport:
    """Execute a smoke verification command via an injectable runner."""
    cmd = build_verify_run_cmd(
        image,
        read_only=read_only,
        drop_caps=drop_caps,
        tmpfs_paths=tmpfs_paths,
        test_cmd=test_cmd,
    )
    rc, out = runner(cmd)
    if rc != 0:
        logger.error(
            "boundary=inspect.ci_runner event=verify_smoke_failed image=%s rc=%d "
            "read_only=%s drop_caps=%s "
            'hint="Inspect smoke output and --read-only/--cap-drop permissions"',
            image,
            rc,
            read_only,
            drop_caps,
        )
    return RegressionReport(
        build_status="build_pass",
        regression_status="regression_pass" if rc == 0 else "regression_fail",
        command=" ".join(cmd),
        returncode=rc,
        output=out,
    )
