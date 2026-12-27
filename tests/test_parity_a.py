from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from forge.config.validator import validate_config
from forge.inspect.ci_runner import build_verify_run_cmd, verify_smoke_run
from forge.inspect.prober import Prober
from forge.io import SessionIO
from forge.write import (
    HardeningOptions,
    PermissionRule,
    permission_directives,
    render_containerfile,
)


class TestPermissionRuleAndHardening:
    def test_validates_permission_rule_inputs(self) -> None:
        rule = PermissionRule(path="/app/data", mode="0755", owner="app:app", recursive=True)
        assert permission_directives([rule]) == [
            "RUN chown -R app:app /app/data && chmod -R 0755 /app/data"
        ]
        non_rec = PermissionRule(path="/etc/app.conf", mode="644", recursive=False)
        assert permission_directives([non_rec]) == ["RUN chmod 644 /etc/app.conf"]
        assert permission_directives([]) == []

        for kwargs in (
            {"path": "/", "mode": "755"},
            {"path": "relative/path", "mode": "755"},
            {"path": "/app/../etc", "mode": "755"},
            {"path": "/app;rm -rf /", "mode": "755"},
            {"path": "/app/data"},
            {"path": "/app/data", "mode": "999"},
            {"path": "/app/data", "owner": "root;id"},
        ):
            with pytest.raises(ValueError):
                PermissionRule(**kwargs)  # type: ignore[arg-type]

    def test_from_config_none_when_unconfigured_and_orders_directives(self) -> None:
        assert HardeningOptions.from_config({"repo_name": "x"}) is None

        opts = HardeningOptions.from_config(
            {
                "runtime_user": {"name": "runner", "uid": 2001, "gid": 2002},
                "permissions": [{"path": "/app/out", "mode": "0775", "owner": "runner:runner"}],
                "drop_caps": True,
                "read_only_rootfs": True,
            }
        )
        assert opts is not None
        cf = render_containerfile(
            base_image="ubi8:8.10",
            repo="repo",
            packages=["gcc"],
            build_cmd="make",
            hardening=opts,
            enable_crb=False,
        )
        pos_add = cf.index("groupadd --gid 2002 runner")
        pos_perm = cf.index("chown -R runner:runner /app/out && chmod -R 0775 /app/out")
        pos_user = cf.index("USER 2001:2002")
        pos_guide = cf.index("# Hardening: run with --cap-drop=ALL")
        pos_cmd = cf.index('CMD ["/bin/bash", "-l"]')
        assert pos_add < pos_perm < pos_user < pos_guide < pos_cmd


class TestValidatorWave2Keys:
    def test_accepts_valid_and_rejects_invalid_wave2_keys(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        ok = validate_config(
            {
                "repo_name": str(repo),
                "runtime_user": {"name": "appuser", "uid": 10001, "gid": 10001},
                "permissions": [{"path": "/app/cache", "mode": "0770", "owner": "10001:10001"}],
                "verify_read_only": True,
            }
        )
        assert ok.ok is True
        assert ok.warnings == []

        bad = validate_config(
            {
                "repo_name": str(repo),
                "runtime_user": {"name": "BAD USER", "uid": True},
                "permissions": [
                    {"path": "/", "mode": "888"},
                    {"path": "/app/x"},
                ],
                "verify_read_only": "yes",
            }
        )
        assert bad.ok is False
        joined = "\n".join(bad.errors)
        assert "runtime_user.name" in joined
        assert "runtime_user.uid" in joined
        assert "permissions[0].path" in joined
        assert "permissions[0].mode" in joined
        assert "permissions[1]" in joined
        assert "verify_read_only" in joined


class TestVerifySmokeAndProberWiring:
    def test_build_verify_run_cmd_and_smoke_run(self) -> None:
        assert build_verify_run_cmd("img:1") == ["podman", "run", "--rm", "img:1"]

        hardened = build_verify_run_cmd(
            "img:1",
            read_only=True,
            drop_caps=True,
            tmpfs_paths=("/tmp", "/tmp", "/var/tmp"),
            test_cmd="python -c 'print(1)'",
        )
        assert hardened == [
            "podman",
            "run",
            "--rm",
            "--read-only",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev",
            "--tmpfs",
            "/var/tmp:rw,nosuid,nodev",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "img:1",
            "/bin/bash",
            "-lc",
            "python -c 'print(1)'",
        ]

        rep_ok = verify_smoke_run(
            "img:1",
            runner=lambda cmd: (0, "ok"),
            read_only=True,
            drop_caps=True,
        )
        assert rep_ok.ok is True
        assert rep_ok.summary() == "build_pass | regression_pass"

        rep_fail = verify_smoke_run(
            "img:1",
            runner=lambda cmd: (1, "read-only fs error"),
            read_only=True,
        )
        assert rep_fail.ok is False
        assert rep_fail.summary() == "build_pass | regression_fail (rc=1)"

    def test_prober_passes_hardening_and_read_only_verify_flags(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / "Makefile").write_text("all:\n\t@true\n", encoding="utf-8")
        work = tmp_path / "work"
        io = SessionIO(work_dir=work, log_path=work / "probe.log", echo=False)
        args = argparse.Namespace(max_loops=1, verify=True, keep=False, mode=None)
        cfg = {
            "repo_name": str(repo),
            "runtime_user": "forgeuser",
            "permissions": [{"path": "/app/data", "mode": "0755"}],
            "verify_read_only": True,
        }
        prober = Prober(cfg, tmp_path / "cfg.yaml", args, work_dir=work, io=io)

        recorded: list[list[str]] = []

        def fake_stream(cmd, echo=None, cwd=None):
            recorded.append(list(cmd))
            return 0, ""

        io.stream = fake_stream  # type: ignore[method-assign]
        prober.start = lambda: True  # type: ignore[method-assign]
        prober.sh = lambda script, echo=True: (0, "")  # type: ignore[method-assign]
        with io:
            rc = prober.run()

        assert rc == 0
        cf = (work / "Containerfile").read_text(encoding="utf-8")
        assert cf.index("groupadd --gid 10001 forgeuser") < cf.index("chmod -R 0755 /app/data")
        assert cf.index("chmod -R 0755 /app/data") < cf.index("USER 10001:10001")
        run_cmds = [c for c in recorded if c[:2] == ["podman", "run"]]
        assert run_cmds == [
            [
                "podman",
                "run",
                "--rm",
                "--read-only",
                "--tmpfs",
                "/tmp:rw,nosuid,nodev",
                prober.image,
            ]
        ]
