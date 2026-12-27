from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pytest

from forge.inspect import prober as prober_mod
from forge.io import SessionIO


class TestSessionIO:
    def test_relative_log_path_resolves_under_work_dir(self, tmp_path: Path) -> None:
        io = SessionIO(work_dir=tmp_path, log_path=Path("logs/run.log"), echo=False)
        assert io.log_path == tmp_path / "logs" / "run.log"
        with io:
            io.say("hello")
        assert (tmp_path / "logs" / "run.log").read_text(encoding="utf-8") == "\n>>> hello\n"

    def test_none_log_path_writes_nothing(self, tmp_path: Path, capsys) -> None:
        io = SessionIO(work_dir=tmp_path, log_path=None, echo=True)
        with io:
            io.say("banner")
            rc, out = io.stream([sys.executable, "-c", "print('ok')"])
        assert rc == 0
        assert out.strip() == "ok"
        captured = capsys.readouterr()
        assert ">>> banner" in captured.out
        assert "ok" in captured.out
        assert list(tmp_path.iterdir()) == []

    def test_say_without_context_manager_appends_cleanly(self, tmp_path: Path) -> None:
        log = tmp_path / "direct.log"
        io = SessionIO(work_dir=tmp_path, log_path=log, echo=False)
        io.say("first")
        io.say("second")
        content = log.read_text(encoding="utf-8")
        assert ">>> first\n" in content
        assert ">>> second\n" in content

    def test_stream_captures_stderr_and_stdout_and_returncode(self, tmp_path: Path) -> None:
        log = tmp_path / "stream.log"
        script = "import sys; print('out-line'); print('err-line', file=sys.stderr); sys.exit(3)"
        with SessionIO(work_dir=tmp_path, log_path=log, echo=False) as io:
            rc, out = io.stream([sys.executable, "-c", script])
        assert rc == 3
        assert "out-line" in out
        assert "err-line" in out
        logged = log.read_text(encoding="utf-8")
        assert "out-line" in logged
        assert "err-line" in logged
        assert logged.startswith("$ ")

    def test_stream_echo_false_suppresses_stdout(self, tmp_path: Path, capsys) -> None:
        with SessionIO(work_dir=tmp_path, log_path=tmp_path / "q.log", echo=True) as io:
            rc, out = io.stream([sys.executable, "-c", "print('secret')"], echo=False)
        assert rc == 0
        assert "secret" in out
        assert capsys.readouterr().out == ""

    def test_stream_truncates_header_after_six_args(self, tmp_path: Path) -> None:
        log = tmp_path / "hdr.log"
        cmd = [sys.executable, "-c", "pass", "a", "b", "c", "extra"]
        with SessionIO(work_dir=tmp_path, log_path=log, echo=False) as io:
            rc, _ = io.stream(cmd)
        assert rc == 0
        first_line = log.read_text(encoding="utf-8").splitlines()[0]
        assert first_line.endswith(" ...")

    def test_stream_missing_binary_returns_127(self, tmp_path: Path) -> None:
        with SessionIO(work_dir=tmp_path, log_path=None, echo=False) as io:
            rc, out = io.stream(["definitely-not-a-real-binary-xyz"])
        assert rc == 127
        assert out

    def test_stream_empty_command_returns_127(self, tmp_path: Path) -> None:
        with SessionIO(work_dir=tmp_path, log_path=None, echo=False) as io:
            rc, out = io.stream([])
        assert rc == 127
        assert "empty" in out

    def test_stream_respects_cwd(self, tmp_path: Path) -> None:
        sub = tmp_path / "subdir"
        sub.mkdir()
        with SessionIO(work_dir=tmp_path, log_path=None, echo=False) as io:
            rc, out = io.stream([sys.executable, "-c", "import os; print(os.getcwd())"], cwd=sub)
        assert rc == 0
        assert Path(out.strip()) == sub

    def test_context_manager_truncates_existing_log(self, tmp_path: Path) -> None:
        log = tmp_path / "run.log"
        log.write_text("stale content\n", encoding="utf-8")
        with SessionIO(work_dir=tmp_path, log_path=log, echo=False) as io:
            io.say("fresh")
        assert "stale content" not in log.read_text(encoding="utf-8")
        assert ">>> fresh" in log.read_text(encoding="utf-8")

    def test_two_sessions_are_isolated(self, tmp_path: Path) -> None:
        log_a = tmp_path / "a.log"
        log_b = tmp_path / "b.log"
        with (
            SessionIO(work_dir=tmp_path, log_path=log_a, echo=False) as io_a,
            SessionIO(work_dir=tmp_path, log_path=log_b, echo=False) as io_b,
        ):
            io_a.say("only-a")
            io_b.say("only-b")
        assert "only-a" in log_a.read_text(encoding="utf-8")
        assert "only-b" not in log_a.read_text(encoding="utf-8")
        assert "only-b" in log_b.read_text(encoding="utf-8")
        assert "only-a" not in log_b.read_text(encoding="utf-8")

    def test_prober_uses_injected_work_dir_and_io(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / "Makefile").write_text("all:\n\t@true\n", encoding="utf-8")
        work = tmp_path / "work"
        log = work / "probe.log"

        assert not hasattr(prober_mod, "LOGF")
        io = SessionIO(work_dir=work, log_path=log, echo=False)
        args = argparse.Namespace(max_loops=0, verify=False, keep=False, mode=None)
        prober = prober_mod.Prober(
            {"repo_name": str(repo)},
            tmp_path / "cfg.yaml",
            args,
            work_dir=work,
            io=io,
        )

        with io:
            prober.write_support_files()
            prober.write_containerfile()

        assert (work / "forge-env.sh").is_file()
        assert (work / "Containerfile").is_file()
        assert (work / "repo" / "Makefile").is_file()
        cf_text = (work / "Containerfile").read_text(encoding="utf-8")
        assert "COPY repo /app/repo" in cf_text
        assert str(repo) not in cf_text
        assert log.is_file()
        assert "Wrote " in log.read_text(encoding="utf-8")

    def test_stage_context_preserves_git_reuses_inner_and_guards_overlap(
        self, tmp_path: Path
    ) -> None:
        # External repo with .git is copied into <work_dir>/repo without mutating source
        repo = tmp_path / "src_repo"
        (repo / ".git").mkdir(parents=True)
        (repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        (repo / "Makefile").write_text("all:\n\t@true\n", encoding="utf-8")
        work = tmp_path / "work"
        io = SessionIO(work_dir=work, log_path=work / "probe.log", echo=False)
        args = argparse.Namespace(max_loops=1, verify=True, keep=False, mode=None)
        prober = prober_mod.Prober(
            {"repo_name": str(repo)}, tmp_path / "cfg.yaml", args, work_dir=work, io=io
        )
        rel = prober.stage_context()
        assert rel == "repo"
        assert (work / "repo" / ".git" / "HEAD").is_file()
        assert (repo / "Makefile").is_file()

        # Repo already inside work_dir is referenced relatively without copying
        inner = work / "nested" / "app"
        inner.mkdir(parents=True)
        (inner / "Makefile").write_text("all:\n\t@true\n", encoding="utf-8")
        inner_prober = prober_mod.Prober(
            {"repo_name": str(inner)}, tmp_path / "cfg2.yaml", args, work_dir=work, io=io
        )
        assert inner_prober.stage_context() == "nested/app"

        # work_dir identical to or inside repo is rejected
        bad_prober = prober_mod.Prober(
            {"repo_name": str(repo)}, tmp_path / "cfg3.yaml", args, work_dir=repo / "build", io=io
        )
        with pytest.raises(ValueError, match="cannot be identical to or inside repo"):
            bad_prober.stage_context()

        # --verify builds using explicit -f Containerfile and work_dir context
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
        build_cmds = [c for c in recorded if c[:2] == ["podman", "build"]]
        assert build_cmds == [
            ["podman", "build", "-f", str(work / "Containerfile"), "-t", prober.image, str(work)]
        ]

    def test_python_prepare_does_not_mark_aliased_installed_pip_unresolved(
        self, tmp_path: Path
    ) -> None:
        # Regression: pylab/mpl_toolkits/pkg_resources map to matplotlib/setuptools.
        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / "app.py").write_text(
            "import matplotlib\nimport pylab\nimport mpl_toolkits\n",
            encoding="utf-8",
        )
        work = tmp_path / "work"
        io = SessionIO(work_dir=work, log_path=work / "probe.log", echo=False)
        args = argparse.Namespace(max_loops=1, verify=False, keep=False, mode=None)
        prober = prober_mod.Prober(
            {"repo_name": str(repo)},
            tmp_path / "cfg.yaml",
            args,
            work_dir=work,
            io=io,
        )
        calls: list[str] = []

        def fake_sh(script: str, echo: bool = True) -> tuple[int, str]:
            calls.append(script)
            if "importlib.util.find_spec" in script:
                return 0, "MISSING matplotlib\nMISSING pylab\nMISSING mpl_toolkits\n"
            return 0, "Successfully installed matplotlib"

        prober.sh = fake_sh  # type: ignore[method-assign]
        with io:
            prober.python_prepare()

        assert prober.unresolved == []
        assert prober.pips == ["matplotlib"]
        assert sum(1 for c in calls if c == "pip install matplotlib") == 1
        assert "already satisfied by pip 'matplotlib'" in (work / "probe.log").read_text(
            encoding="utf-8"
        )
