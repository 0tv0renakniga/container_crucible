from __future__ import annotations

import importlib.util
import json
from pathlib import Path

_SCRIPT_PATH = Path(__file__).resolve().parent.parent / "scripts" / "collect_matrix.py"
_SPEC = importlib.util.spec_from_file_location("collect_matrix", _SCRIPT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
cm = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(cm)


def _make_repo(root: Path, name: str, *, git_as_file: bool = False) -> Path:
    repo = root / name
    repo.mkdir(parents=True, exist_ok=True)
    if git_as_file:
        (repo / ".git").write_text("gitdir: ../.git/modules/sub\n", encoding="utf-8")
    else:
        (repo / ".git").mkdir()
    return repo


class TestDiscoverAndFilter:
    def test_auto_discovers_sorted_git_subdirs_only(self, tmp_path: Path) -> None:
        _make_repo(tmp_path, "zeta")
        _make_repo(tmp_path, "alpha", git_as_file=True)
        (tmp_path / "not_a_repo").mkdir()
        (tmp_path / "plain_file.txt").write_text("ignore", encoding="utf-8")

        assert cm.discover_repos(tmp_path) == ["alpha", "zeta"]
        assert cm.discover_repos(tmp_path / "does_not_exist") == []

    def test_repos_flag_filters_and_output_writes_json_and_markdown(
        self, tmp_path: Path, capsys
    ) -> None:
        repo_a = _make_repo(tmp_path / "clones", "alpha")
        (repo_a / "pyproject.toml").write_text(
            '[project]\nname = "alpha"\ndependencies = ["numpy>=1.24", "pyyaml"]\n',
            encoding="utf-8",
        )
        repo_b = _make_repo(tmp_path / "clones", "beta")
        (repo_b / "Makefile").write_text("all: build\nbuild:\n\t@true\n", encoding="utf-8")

        json_out = tmp_path / "out" / "matrix.json"
        rc = cm.main(
            [
                "--repo-root",
                str(tmp_path / "clones"),
                "--repos",
                "alpha",
                "--format",
                "json",
                "--output",
                str(json_out),
            ]
        )
        assert rc == 0
        assert capsys.readouterr().out == ""
        rows = json.loads(json_out.read_text(encoding="utf-8"))
        assert [r["repo"] for r in rows] == ["alpha"]
        assert rows[0]["detect"]["python"] is True
        assert rows[0]["detect"]["pkgs"] == []
        assert rows[0]["detect"]["pips"] == []
        assert "pip install ." in rows[0]["detect"]["build"]
        assert rows[0]["declared_python_deps"]["pyproject_dependencies"] == [
            "numpy>=1.24",
            "pyyaml",
        ]

        md_out = tmp_path / "out" / "matrix.md"
        rc = cm.main(
            [
                "--repo-root",
                str(tmp_path / "clones"),
                "--format",
                "markdown",
                "--output",
                str(md_out),
            ]
        )
        assert rc == 0
        assert capsys.readouterr().out == ""
        md = md_out.read_text(encoding="utf-8")
        assert "`alpha`" in md and "`beta`" in md
        assert r"\|\|" in md  # escaped shell `||` from python build command
        assert "`pkgs`" in md and "`pips`" in md and "`build`" in md
        assert "`all`, `build`" in md
        assert "numpy>=1.24, pyyaml" in md


class TestMakefileTargets:
    def test_extracts_real_targets_and_skips_noise(self, tmp_path: Path) -> None:
        repo = tmp_path / "proj"
        repo.mkdir()
        (repo / "Makefile").write_text(
            "# comment: not a target\n"
            "CC := gcc\n"
            "OPT ?= -O3\n"
            "SRCS += foo.c\n"
            "PROG = app\n"
            ".PHONY: all clean\n"
            "$(OBJS): %.o : %.c\n"
            "\t$(CC) -c $<\n"
            "%.o: %.f90\n"
            "\tgfortran -c $<\n"
            "all: ptm python\n"
            "ptm python: setup.py\n"
            "\t@echo building\n"
            "clean: clean-ptm\n"
            "\trm -f app\n",
            encoding="utf-8",
        )
        assert cm.extract_makefile_targets(repo) == ["all", "ptm", "python", "clean"]

    def test_missing_makefile_returns_empty_list(self, tmp_path: Path) -> None:
        assert cm.extract_makefile_targets(tmp_path) == []


class TestDeclaredPythonDeps:
    def test_reads_requirements_and_pyproject_without_executing_setup_py(
        self, tmp_path: Path
    ) -> None:
        repo = tmp_path / "pyrepo"
        repo.mkdir()
        # Marker to prove setup.py is never executed
        marker = tmp_path / "setup_was_executed"
        (repo / "setup.py").write_text(
            f"from pathlib import Path; Path({str(marker)!r}).write_text('boom')\n",
            encoding="utf-8",
        )
        (repo / "requirements.txt").write_text(
            "# comment\n"
            "-r requirements-dev.txt\n"
            "numpy>=1.25  # numeric\n"
            "git+https://example.com/pkg.git#egg=pkg\n"
            "\n",
            encoding="utf-8",
        )
        (repo / "requirements-dev.txt").write_text("pytest>=8\n", encoding="utf-8")
        (repo / "pyproject.toml").write_text(
            '[project]\nname = "demo"\ndependencies = ["scipy>=1.10", "h5py"]\n',
            encoding="utf-8",
        )

        deps = cm.extract_declared_python_deps(repo)
        assert not marker.exists()
        assert deps["errors"] == []
        assert deps["requirements_files"] == {
            "requirements-dev.txt": ["pytest>=8"],
            "requirements.txt": ["numpy>=1.25", "git+https://example.com/pkg.git#egg=pkg"],
        }
        assert deps["pyproject_dependencies"] == ["scipy>=1.10", "h5py"]

    def test_parse_failures_mark_unavailable(self, tmp_path: Path) -> None:
        repo = tmp_path / "bad"
        repo.mkdir()
        (repo / "pyproject.toml").write_text("[project\nbroken = true\n", encoding="utf-8")
        deps = cm.extract_declared_python_deps(repo)
        assert deps["pyproject_dependencies"] == "unavailable"
        assert any("pyproject.toml" in e for e in deps["errors"])

        (repo / "pyproject.toml").write_text(
            '[project]\nname = "bad"\ndependencies = "not-a-list"\n',
            encoding="utf-8",
        )
        deps2 = cm.extract_declared_python_deps(repo)
        assert deps2["pyproject_dependencies"] == "unavailable"
        assert any("list of strings" in e for e in deps2["errors"])
