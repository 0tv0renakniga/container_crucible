from __future__ import annotations

import json
from pathlib import Path

import pytest

from forge.cli import build_parser
from forge.write import (
    NUMPY_COMPAT_PIN,
    HardeningOptions,
    TargetSpec,
    airflow_target,
    apply_numpy_compat_pin,
    cache_cleanup_suffix,
    ci_target,
    format_constraints_file,
    merge_constraints,
    normalize_constraints,
    pip_install_cmd,
    render_containerfile,
    runtime_guidance,
    user_directives,
    validate_copy_source,
    write_containerfile,
)


class TestTargets:
    def test_target_spec_normalizes_and_copies_fields(self) -> None:
        pkgs = ["git", "git", "curl"]
        env = {"A": "1"}
        ep = ["/bin/sh", "-c"]
        spec = TargetSpec(
            name="  custom  ",
            extra_packages=pkgs,
            pip_constraints=["  numpy<2 ", "", "scipy>=1.11"],
            env=env,
            entrypoint=ep,
        )
        pkgs.append("mutated")
        env["A"] = "999"
        ep.append("extra")
        assert spec.name == "custom"
        assert spec.extra_packages == ["git", "curl"]
        assert spec.pip_constraints == ["numpy<2", "scipy>=1.11"]
        assert spec.env == {"A": "1"}
        assert spec.entrypoint == ["/bin/sh", "-c"]

    def test_target_spec_validation_errors(self) -> None:
        with pytest.raises(ValueError, match="name"):
            TargetSpec(name="   ")
        with pytest.raises(ValueError, match="entrypoint"):
            TargetSpec(name="ok", entrypoint=[])
        with pytest.raises(ValueError, match="entrypoint"):
            TargetSpec(name="ok", entrypoint=["/bin/sh", ""])

    def test_ci_target_defaults_and_overrides(self) -> None:
        spec = ci_target(
            extra_packages=["jq", "git"],
            pip_constraints=["pytest>=8"],
            env={"CI": "github", "FOO": "bar"},
            entrypoint=["pytest"],
        )
        assert spec.name == "ci"
        assert spec.extra_packages == ["git", "jq"]
        assert spec.env["CI"] == "github"
        assert spec.env["PIP_NO_CACHE_DIR"] == "1"
        assert spec.env["FOO"] == "bar"
        assert spec.entrypoint == ["pytest"]

    def test_airflow_target_defaults_and_custom_home(self) -> None:
        spec = airflow_target(airflow_home="/data/airflow", extra_packages=["unzip"])
        assert spec.name == "airflow"
        assert "ca-certificates" in spec.extra_packages
        assert "unzip" in spec.extra_packages
        assert spec.env["AIRFLOW_HOME"] == "/data/airflow"
        assert spec.env["AIRFLOW__CORE__LOAD_EXAMPLES"] == "False"


class TestVersioning:
    def test_normalize_and_merge_constraints(self) -> None:
        assert normalize_constraints(None) == []
        assert normalize_constraints(["  a==1 ", "", "a==1", "b>=2"]) == ["a==1", "b>=2"]
        merged = merge_constraints(["numpy>=1.24", "scipy>=1.10"], ["NUMPY<2", "pandas==2.1"])
        assert merged == ["NUMPY<2", "scipy>=1.10", "pandas==2.1"]

    def test_apply_numpy_compat_pin(self) -> None:
        assert apply_numpy_compat_pin(["scipy>=1.10"], numpy_compat_failed=False) == ["scipy>=1.10"]
        assert apply_numpy_compat_pin(["scipy>=1.10"], numpy_compat_failed=True) == [
            "scipy>=1.10",
            NUMPY_COMPAT_PIN,
        ]
        # Does not override an explicit numpy constraint
        assert apply_numpy_compat_pin(["numpy==1.26.4"], numpy_compat_failed=True) == [
            "numpy==1.26.4"
        ]

    def test_format_constraints_file_and_pip_install_cmd(self) -> None:
        assert format_constraints_file([]) == ""
        assert format_constraints_file(["numpy<2", "scipy>=1.11"]) == "numpy<2\nscipy>=1.11\n"
        assert pip_install_cmd([]) == ""
        assert pip_install_cmd(["numpy", "spacepy"]) == "pip install numpy && pip install spacepy"
        assert (
            pip_install_cmd(["numpy", "a b"], constraints_path="/tmp/c.txt")
            == "pip install -c /tmp/c.txt numpy && pip install -c /tmp/c.txt 'a b'"
        )


class TestHardening:
    def test_hardening_options_validation(self) -> None:
        with pytest.raises(ValueError, match="non_root_user"):
            HardeningOptions(non_root_user="root;rm -rf /")
        with pytest.raises(ValueError, match="uid"):
            HardeningOptions(non_root_user="app", uid=0)
        with pytest.raises(ValueError, match="gid"):
            HardeningOptions(non_root_user="app", gid=True)  # type: ignore[arg-type]

    def test_hardening_helpers(self) -> None:
        assert cache_cleanup_suffix(None) == " && dnf clean all"
        assert cache_cleanup_suffix(HardeningOptions(clean_caches=False)) == ""
        assert user_directives(HardeningOptions()) == []
        assert runtime_guidance(HardeningOptions()) == []

        opts = HardeningOptions(
            non_root_user="forgeuser",
            uid=1001,
            gid=1002,
            drop_caps=True,
            read_only_rootfs=True,
        )
        directives = user_directives(opts, chown_paths=("/app", "/opt/venv"))
        assert "groupadd --gid 1002 forgeuser" in directives[0]
        assert "chown -R 1001:1002 /app /opt/venv" in directives[0]
        assert directives[1] == "USER 1001:1002"

        guidance = runtime_guidance(opts)
        assert any("--cap-drop=ALL" in line for line in guidance)
        assert any("--read-only" in line for line in guidance)


class TestContainerfileRenderer:
    def test_baseline_render_matches_legacy_structure(self) -> None:
        rendered = render_containerfile(
            base_image="registry.access.redhat.com/ubi8/ubi:8.10",
            repo="myrepo",
            packages=["make", "gcc"],
            build_cmd="cd /app/repo && make",
            python=True,
            python_version="3.11",
            pip_packages=["numpy", "scipy"],
            python_path=["/app/repo/Python"],
            test_cmd="pytest -q",
            enable_crb=True,
            enable_crb_script="echo crb",
        )
        assert rendered.startswith("FROM registry.access.redhat.com/ubi8/ubi:8.10\nWORKDIR /app\n")
        assert "ENV VIRTUAL_ENV=/opt/venv" in rendered
        assert "ENV PYTHONPATH=/app/repo/Python" in rendered
        assert "COPY forge-env.sh /etc/profile.d/forge.sh" in rendered
        assert 'RUN ["/bin/bash", "-lc", "echo crb"]' in rendered
        assert 'RUN ["/bin/bash", "-lc", "dnf install -y make gcc && dnf clean all"]' in rendered
        assert "pip install numpy && pip install scipy" in rendered
        assert "COPY myrepo /app/repo" in rendered
        assert "ENTRYPOINT" not in rendered
        assert "USER " not in rendered
        assert f'CMD {json.dumps(["/bin/bash", "-lc", "pytest -q"])}' in rendered

    def test_target_hardening_and_numpy_compat_pin(self, tmp_path: Path) -> None:
        out_path = tmp_path / "nested" / "Containerfile"
        target = airflow_target(
            extra_packages=["git"],
            pip_constraints=["scipy>=1.11"],
            entrypoint=["/usr/local/bin/run-job"],
        )
        hardening = HardeningOptions(
            non_root_user="runner",
            uid=2000,
            gid=2000,
            drop_caps=True,
            read_only_rootfs=True,
        )
        written = write_containerfile(
            out_path,
            base_image="registry.access.redhat.com/ubi8/ubi:8.10",
            repo="proj",
            packages=["make", "git"],
            build_cmd="cd /app/repo && make",
            python=True,
            pip_packages=["numpy", "scipy"],
            enable_crb=False,
            target=target,
            hardening=hardening,
            numpy_compat_failed=True,
        )
        assert written == out_path
        text = out_path.read_text(encoding="utf-8")
        # Deduplicated extra package "git"
        assert "dnf install -y make git ca-certificates && dnf clean all" in text
        assert "ENV AIRFLOW_HOME=/opt/airflow" in text
        assert "numpy<2" in text
        assert "/tmp/forge-constraints.txt" in text
        assert "pip install -c /tmp/forge-constraints.txt numpy" in text
        assert "USER 2000:2000" in text
        assert "--cap-drop=ALL" in text
        assert "--read-only" in text
        assert 'ENTRYPOINT ["/usr/local/bin/run-job"]' in text
        assert 'CMD ["/bin/bash", "-l"]' in text

    def test_validate_copy_source_and_fail_closed_render(self, tmp_path: Path) -> None:
        assert validate_copy_source("repo") == "repo"
        assert validate_copy_source("sub/myrepo/") == "sub/myrepo"

        ctx = tmp_path / "ctx"
        inner = ctx / "nested" / "proj"
        inner.mkdir(parents=True)
        assert validate_copy_source(inner, context_dir=ctx) == "nested/proj"

        for bad in ("", "   ", ".", "/abs/repo", "../escape", "sub/../../escape"):
            with pytest.raises(ValueError):
                validate_copy_source(bad)

        with pytest.raises(ValueError, match="escapes build context"):
            validate_copy_source(tmp_path / "outside", context_dir=ctx)

        with pytest.raises(ValueError, match="context-relative"):
            render_containerfile(
                base_image="ubi8:8.10",
                repo="/abs/path/to/repo",
                packages=["gcc"],
                build_cmd="make",
                enable_crb=False,
            )

        with pytest.raises(ValueError, match="'..'"):
            render_containerfile(
                base_image="ubi8:8.10",
                repo="proj",
                packages=["gcc"],
                build_cmd="make",
                enable_crb=False,
                env_file_name="../forge-env.sh",
            )


class TestCLIParser:
    def test_preserves_legacy_flags_and_adds_mode(self) -> None:
        parser = build_parser()
        default_args = parser.parse_args([])
        assert default_args.config == "config.yaml"
        assert default_args.max_loops == 0
        assert default_args.verify is False
        assert default_args.keep is False
        assert default_args.mode is None

        parsed = parser.parse_args(
            ["-c", "custom.yaml", "-n", "3", "--verify", "--keep", "--mode", "airflow"]
        )
        assert parsed.config == "custom.yaml"
        assert parsed.max_loops == 3
        assert parsed.verify is True
        assert parsed.keep is True
        assert parsed.mode == "airflow"

        ci_parsed = parser.parse_args(["--mode", "ci"])
        assert ci_parsed.mode == "ci"

        with pytest.raises(SystemExit):
            parser.parse_args(["--mode", "unknown"])
