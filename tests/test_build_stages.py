from __future__ import annotations

import argparse
import subprocess
from pathlib import Path

import pytest

from forge.config.validator import validate_config
from forge.inspect.prober import Prober
from forge.inspect.stages import BuildEnv, BuildStage, order_stages, wrap_stage_script
from forge.io import SessionIO
from forge.write import render_containerfile


class TestBuildEnv:
    def test_propagates_six_vars_and_never_pythonpath(self) -> None:
        env = BuildEnv(
            prefixes=["/usr/local"],
            python_venv_bin="/opt/venv/bin",
            extra_cppflags=["-DPROD=1"],
            extra_ldflags=["-Wl,-rpath,/opt/mylib/lib"],
        ).with_prefix("/opt/mylib")
        d = env.to_env_dict()
        assert set(d) == {
            "PATH",
            "LD_LIBRARY_PATH",
            "PKG_CONFIG_PATH",
            "CMAKE_PREFIX_PATH",
            "CPPFLAGS",
            "LDFLAGS",
        }
        assert "PYTHONPATH" not in d
        assert "/opt/venv/bin" in d["PATH"]
        assert "/opt/mylib/bin" in d["PATH"]
        assert "/opt/mylib/lib" in d["LD_LIBRARY_PATH"]
        assert "/opt/mylib/lib/pkgconfig" in d["PKG_CONFIG_PATH"]
        assert "/opt/mylib" in d["CMAKE_PREFIX_PATH"]
        assert "-I/opt/mylib/include" in d["CPPFLAGS"]
        assert "-DPROD=1" in d["CPPFLAGS"]
        assert "-L/opt/mylib/lib" in d["LDFLAGS"]
        assert "export PKG_CONFIG_PATH=" in env.to_shell_exports()


class TestBuildStagesAndMarkers:
    def test_validation_ordering_and_cycle_detection(self) -> None:
        b = BuildStage(kind="submodule", name="sub_b", script="echo b", depends_on=["sub_a"])
        a = BuildStage(kind="submodule", name="sub_a", script="echo a")
        assert [s.name for s in order_stages([b, a])] == ["sub_a", "sub_b"]

        with pytest.raises(ValueError, match="Duplicate"):
            order_stages([a, BuildStage(kind="submodule", name="sub_a", script="echo dup")])
        with pytest.raises(ValueError, match="unknown stage"):
            order_stages([BuildStage(kind="submodule", name="x", script="echo x", depends_on=["nope"])])
        with pytest.raises(ValueError, match="Cyclic"):
            order_stages(
                [
                    BuildStage(kind="submodule", name="c1", script="echo 1", depends_on=["c2"]),
                    BuildStage(kind="submodule", name="c2", script="echo 2", depends_on=["c1"]),
                ]
            )
        with pytest.raises(ValueError, match="Invalid BuildStage.name"):
            BuildStage(kind="submodule", name="bad/name", script="echo x")
        with pytest.raises(ValueError, match="cwd"):
            BuildStage(kind="submodule", name="ok", script="echo x", cwd="../escape")

    def test_idempotency_markers_done_skipped_and_failure(self, tmp_path: Path) -> None:
        marker_dir = tmp_path / "markers"
        counter = tmp_path / "count.txt"
        st = BuildStage(
            kind="submodule",
            name="mylib",
            script=f"echo x >> {counter}",
            marker_dir=str(marker_dir),
        )
        wrapped = wrap_stage_script(st, BuildEnv())

        # First run creates .done and executes body
        r1 = subprocess.run(["bash", "-lc", wrapped], capture_output=True, text=True, check=False)
        assert r1.returncode == 0
        assert Path(st.done_marker).is_file()
        assert len(counter.read_text(encoding="utf-8").splitlines()) == 1

        # Second run skips body cleanly
        r2 = subprocess.run(["bash", "-lc", wrapped], capture_output=True, text=True, check=False)
        assert r2.returncode == 0
        assert "already complete" in r2.stdout
        assert len(counter.read_text(encoding="utf-8").splitlines()) == 1

        # skip_if creates .skipped without running body
        st_skip = BuildStage(
            kind="executable",
            name="opttool",
            script=f"echo nope >> {counter}",
            skip_if="true",
            marker_dir=str(marker_dir),
        )
        r_skip = subprocess.run(
            ["bash", "-lc", wrap_stage_script(st_skip)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert r_skip.returncode == 0
        assert Path(st_skip.skipped_marker).is_file()
        assert len(counter.read_text(encoding="utf-8").splitlines()) == 1

        # Failing stage writes neither .done nor .skipped
        st_fail = BuildStage(
            kind="executable",
            name="broken",
            script="exit 7",
            marker_dir=str(marker_dir),
        )
        r_fail = subprocess.run(
            ["bash", "-lc", wrap_stage_script(st_fail)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert r_fail.returncode == 7
        assert not Path(st_fail.done_marker).exists()
        assert not Path(st_fail.skipped_marker).exists()


class TestValidatorContainerfileAndProber:
    def test_validator_wave3_keys(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        ok = validate_config(
            {
                "repo_name": str(repo),
                "marker_dir": "/var/lib/forge/markers",
                "build_env": {"prefixes": ["/opt/deps"]},
                "submodule_builds": [{"name": "core", "script": "make"}],
                "executable_builds": [{"name": "cli", "script": "make cli"}],
            }
        )
        assert ok.ok is True
        assert ok.warnings == []

        bad = validate_config(
            {
                "repo_name": str(repo),
                "marker_dir": "/",
                "build_env": {"PYTHONPATH": ["/bad"]},
                "submodule_builds": [
                    {"name": "a", "script": "echo a", "depends_on": ["b"]},
                    {"name": "b", "script": "echo b", "depends_on": ["a"]},
                ],
            }
        )
        assert bad.ok is False
        joined = "\n".join(bad.errors)
        assert "marker_dir" in joined
        assert "PYTHONPATH" in joined
        assert "Cyclic" in joined

    def test_render_containerfile_orders_submodules_before_build_and_executables_after(self) -> None:
        sub = BuildStage(kind="submodule", name="depsub", script="echo sub", prefix="/opt/sub")
        exe = BuildStage(kind="executable", name="tool", script="echo exe")
        env = BuildEnv(prefixes=["/usr/local"])
        cf = render_containerfile(
            base_image="ubi8:8.10",
            repo="repo",
            packages=["gcc"],
            build_cmd="echo mainbuild",
            submodule_builds=[sub],
            executable_builds=[exe],
            build_env=env,
            enable_crb=False,
        )
        assert "ENV CMAKE_PREFIX_PATH=/usr/local:/opt/sub:/usr" in cf
        assert "PYTHONPATH" not in cf
        assert cf.index("echo sub") < cf.index("echo mainbuild") < cf.index("echo exe")

    def test_prober_propagates_env_and_aborts_on_cyclic_stages(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / "Makefile").write_text("all:\n\t@true\n", encoding="utf-8")
        work = tmp_path / "work"
        io = SessionIO(work_dir=work, log_path=work / "probe.log", echo=False)
        args = argparse.Namespace(max_loops=1, verify=False, keep=False, mode=None)

        prober_ok = Prober(
            {
                "repo_name": str(repo),
                "submodule_builds": [{"name": "libsub", "script": "echo sub", "prefix": "/opt/sub"}],
                "executable_builds": [{"name": "appbin", "script": "echo exe"}],
            },
            tmp_path / "cfg.yaml",
            args,
            work_dir=work,
            io=io,
        )
        assert "/opt/sub/lib/pkgconfig" in prober_ok.env_text()
        script = prober_ok.script_build()
        assert script.index("echo sub") < script.index('make -j"$(nproc)"') < script.index("echo exe")

        started = False

        def fail_start() -> bool:
            nonlocal started
            started = True
            return True

        prober_bad = Prober(
            {
                "repo_name": str(repo),
                "submodule_builds": [
                    {"name": "x", "script": "echo x", "depends_on": ["y"]},
                    {"name": "y", "script": "echo y", "depends_on": ["x"]},
                ],
            },
            tmp_path / "cfg_bad.yaml",
            args,
            work_dir=work,
            io=io,
        )
        prober_bad.start = fail_start  # type: ignore[method-assign]
        with io:
            rc = prober_bad.run()
        assert rc == 1
        assert started is False
        assert "Cyclic" in (work / "probe.log").read_text(encoding="utf-8")
