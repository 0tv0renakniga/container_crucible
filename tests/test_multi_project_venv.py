from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from forge.inspect.prober import Prober
from forge.inspect.venv_plan import (
    LocalPythonProject,
    build_venv_install_plan,
    diagnose_editable_failure,
    normalize_pkg_key,
    project_install_cmd,
    read_local_pyproject_meta,
    safe_python_paths,
)
from forge.io import SessionIO


class TestMultiProjectOrdering:
    def test_orders_by_dependency_and_explicit_order(self) -> None:
        app = LocalPythonProject(
            name="spacepy",
            path="/app/extras/spacepy",
            dependencies=["numpy>=1.24", "aacgmv2>=2.6"],
        )
        lib = LocalPythonProject(
            name="aacgmv2",
            path="/app/extras/aacgmv2",
            dependencies=["numpy>=1.20"],
        )
        plan = build_venv_install_plan([app, lib], preinstalled_packages=["numpy"])
        assert plan.ok is True
        assert [p.name for p in plan.ordered_projects] == ["aacgmv2", "spacepy"]
        assert plan.commands == [
            "pip install /app/extras/aacgmv2",
            "pip install /app/extras/spacepy",
        ]

        # Explicit order overrides alphabetical/input order
        p1 = LocalPythonProject(name="second", path="/app/b", order=20)
        p2 = LocalPythonProject(name="first", path="/app/a", order=10)
        explicit_plan = build_venv_install_plan([p1, p2])
        assert [p.name for p in explicit_plan.ordered_projects] == ["first", "second"]

    def test_warns_on_cyclic_dependencies_and_inverted_explicit_order(self) -> None:
        a = LocalPythonProject(name="pkg_a", path="/app/a", dependencies=["pkg-b"])
        b = LocalPythonProject(name="pkg_b", path="/app/b", dependencies=["pkg_a"])
        cyc = build_venv_install_plan([a, b])
        assert any("Cyclic" in w for w in cyc.warnings)
        assert [p.name for p in cyc.ordered_projects] == ["pkg_a", "pkg_b"]

        inv_a = LocalPythonProject(name="app", path="/app/app", dependencies=["core"], order=1)
        inv_b = LocalPythonProject(name="core", path="/app/core", order=2)
        inv = build_venv_install_plan([inv_a, inv_b])
        assert any("before its dependency" in w for w in inv.warnings)

    def test_project_validation_errors(self) -> None:
        assert normalize_pkg_key("My_Pkg>=1.0") == "my-pkg"
        with pytest.raises(ValueError, match="name"):
            LocalPythonProject(name=" ", path="/app/x")
        with pytest.raises(ValueError, match="path"):
            LocalPythonProject(name="x", path="")
        with pytest.raises(ValueError, match="order"):
            LocalPythonProject(name="x", path="/app/x", order=True)  # type: ignore[arg-type]


class TestEditableAndNoBuildIsolation:
    def test_editable_command_construction_and_constraints(self) -> None:
        proj = LocalPythonProject(
            name="demo",
            path="/app/my demo",
            editable=True,
            no_build_isolation=True,
        )
        assert (
            project_install_cmd(proj)
            == "pip install --no-build-isolation -e '/app/my demo'"
        )
        assert (
            project_install_cmd(proj, constraints_path="/tmp/c.txt")
            == "pip install --no-build-isolation -c /tmp/c.txt -e '/app/my demo'"
        )

    def test_missing_build_isolation_requirement_warns(self) -> None:
        proj = LocalPythonProject(
            name="cuda_ext",
            path="/app/cuda_ext",
            editable=True,
            no_build_isolation=True,
            build_requires=["scikit-build-core>=0.11", "pybind11>=3.0"],
        )
        plan = build_venv_install_plan([proj], preinstalled_packages=["pybind11"])
        assert plan.ok is True  # warnings do not mark plan invalid
        assert len(plan.conflicts) == 1
        assert plan.conflicts[0].severity == "warning"
        assert plan.conflicts[0].package == "scikit-build-core"
        assert "missing build-isolation requirement" in plan.conflicts[0].reason

    def test_diagnose_editable_failure_messages(self) -> None:
        proj = LocalPythonProject(
            name="ext",
            path="/app/ext",
            editable=True,
            no_build_isolation=True,
        )
        output = (
            "ModuleNotFoundError: No module named 'skbuild'\n"
            "error: invalid command 'editable_wheel'\n"
            "ResolutionImpossible: conflicting dependencies\n"
            "Permission denied: '/opt/venv/lib'\n"
        )
        hints = diagnose_editable_failure(proj, output)
        joined = "\n".join(hints)
        assert "scikit-build" in joined
        assert "--no-build-isolation" in joined
        assert "setuptools" in joined
        assert "conflict" in joined.lower()
        assert "Permission denied" in joined


class TestConflictDetection:
    def test_detects_incompatible_pins_and_bounds(self) -> None:
        a = LocalPythonProject(
            name="a",
            path="/app/a",
            dependencies=["numpy==1.26.4", "scipy>=2.0"],
        )
        b = LocalPythonProject(
            name="b",
            path="/app/b",
            dependencies=["numpy==2.0.1", "scipy<2.0"],
        )
        plan = build_venv_install_plan([a, b])
        assert plan.ok is False
        pkgs = {c.package for c in plan.conflicts if c.severity == "error"}
        assert pkgs == {"numpy", "scipy"}

    def test_detects_constraint_vs_project_conflict_and_ignores_compatible(self) -> None:
        proj = LocalPythonProject(
            name="spacepy",
            path="/app/spacepy",
            dependencies=["numpy>=1.24", "h5py>=3.0"],
        )
        bad = build_venv_install_plan([proj], constraints=["numpy==1.21.0"])
        assert bad.ok is False
        assert bad.conflicts[0].package == "numpy"

        good = build_venv_install_plan([proj], constraints=["numpy<2", "h5py==3.11.0"])
        assert good.ok is True
        assert good.conflicts == []

    def test_read_local_pyproject_meta(self, tmp_path: Path) -> None:
        (tmp_path / "pyproject.toml").write_text(
            '[build-system]\nrequires = ["setuptools>=68", "wheel"]\n'
            '[project]\nname = "demo"\ndependencies = ["numpy>=1.24"]\n',
            encoding="utf-8",
        )
        deps, breqs = read_local_pyproject_meta(tmp_path)
        assert deps == ["numpy>=1.24"]
        assert breqs == ["setuptools>=68", "wheel"]

        missing_dir = tmp_path / "empty"
        missing_dir.mkdir()
        assert read_local_pyproject_meta(missing_dir) == ([], [])


class TestPythonPathGuardAndProberIntegration:
    def test_safe_python_paths_prevents_wheel_shadowing(self) -> None:
        # Pure python pip install drops /app/repo to avoid shadowing /opt/venv wheels
        assert (
            safe_python_paths(
                python=True,
                python_version="3.11",
                install_cmd="",
                repo_python_paths=["/app/repo"],
                pip_installed=True,
            )
            == []
        )
        # Editable install also drops /app/repo (PEP 660 finder handles imports)
        assert (
            safe_python_paths(
                python=True,
                python_version="3.11",
                install_cmd="",
                repo_python_paths=["/app/repo/src"],
                pip_installed=False,
                editable=True,
            )
            == []
        )
        # Native build without pip install preserves /usr/local site-packages + repo dirs
        assert safe_python_paths(
            python=True,
            python_version="3.11",
            install_cmd="cd /app/repo && make install && ldconfig",
            repo_python_paths=["/app/repo/Python", "/app/repo/Python/ctypesgen"],
            pip_installed=False,
        ) == [
            "/usr/local/lib/python3.11/site-packages",
            "/usr/local/lib64/python3.11/site-packages",
            "/app/repo/Python",
            "/app/repo/Python/ctypesgen",
        ]
        # Explicit python_path always honored
        assert safe_python_paths(
            python=True,
            python_version="3.11",
            install_cmd="",
            repo_python_paths=["/app/custom"],
            pip_installed=True,
            explicit_python_path=True,
        ) == ["/app/custom"]

    def test_prober_builds_multi_project_plan_and_aborts_on_conflict(
        self, tmp_path: Path
    ) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / "pyproject.toml").write_text(
            '[project]\nname = "main"\ndependencies = ["numpy"]\n',
            encoding="utf-8",
        )
        work = tmp_path / "work"
        io = SessionIO(work_dir=work, log_path=work / "probe.log", echo=False)
        args = argparse.Namespace(max_loops=1, verify=False, keep=False, mode=None)

        # Valid multi-project plan
        cfg_ok = {
            "repo_name": str(repo),
            "extra_python_projects": [
                {
                    "name": "downstream",
                    "path": "/app/extras/downstream",
                    "editable": True,
                    "no_build_isolation": True,
                    "dependencies": ["upstream>=1.0"],
                },
                {
                    "name": "upstream",
                    "path": "/app/extras/upstream",
                },
            ],
        }
        prober = Prober(cfg_ok, tmp_path / "cfg.yaml", args, work_dir=work, io=io)
        assert prober.py_paths() == []
        assert prober.venv_plan is not None
        assert prober.venv_plan.ok is True
        script = prober.script_build()
        pos_up = script.index("pip install /app/extras/upstream")
        pos_down = script.index("pip install --no-build-isolation -e /app/extras/downstream")
        assert pos_up < pos_down

        # Conflicting plan aborts before starting container
        cfg_bad = {
            "repo_name": str(repo),
            "pip_constraints": ["numpy==1.26.4"],
            "extra_python_projects": [
                {
                    "name": "badpkg",
                    "path": "/app/extras/badpkg",
                    "dependencies": ["numpy==2.1.0"],
                }
            ],
        }
        bad_prober = Prober(cfg_bad, tmp_path / "cfg_bad.yaml", args, work_dir=work, io=io)
        with io:
            rc = bad_prober.run()
        assert rc == 1
        assert "incompatible equality pins" in (work / "probe.log").read_text(encoding="utf-8")
