from __future__ import annotations

from pathlib import Path

import pytest

from forge.inspect.detect import (
    IMPORT_RX,
    PY2_ONLY,
    SKIP_DIRS,
    detect_project,
    scan_python,
)


def _touch(path: Path, content: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


class TestDetectProject:
    def test_empty_repo_is_unknown(self, tmp_path: Path) -> None:
        info = detect_project(tmp_path)
        assert info == {
            "python": False,
            "pkgs": [],
            "pips": [],
            "label": "unknown",
            "build": "cd /app/repo && ls -la",
        }

    @pytest.mark.parametrize("script", ["autogen.sh", "bootstrap", "bootstrap.sh"])
    def test_bootstrap_script_without_configure(self, tmp_path: Path, script: str) -> None:
        _touch(tmp_path / script)
        info = detect_project(tmp_path)
        assert info["label"] == "autotools (bootstrap script)"
        assert f"bash ./{script}" in info["build"]
        assert "./configure" in info["build"]
        assert info["python"] is False

    def test_bootstrap_script_precedence_with_configure_present(self, tmp_path: Path) -> None:
        _touch(tmp_path / "autogen.sh")
        _touch(tmp_path / "configure")
        info = detect_project(tmp_path)
        assert info["label"] == "configure script"

    def test_configure_ac_takes_precedence_over_configure(self, tmp_path: Path) -> None:
        _touch(tmp_path / "autogen.sh")
        _touch(tmp_path / "configure.ac")
        _touch(tmp_path / "configure")
        info = detect_project(tmp_path)
        assert info["label"] == "autotools"
        assert "autoreconf -fi" in info["build"]

    def test_configure_in_detected_as_autotools(self, tmp_path: Path) -> None:
        _touch(tmp_path / "configure.in")
        info = detect_project(tmp_path)
        assert info["label"] == "autotools"

    def test_cmake_detected(self, tmp_path: Path) -> None:
        _touch(tmp_path / "CMakeLists.txt")
        info = detect_project(tmp_path)
        assert info["label"] == "cmake"
        assert info["pkgs"] == ["cmake"]
        assert "cmake -S . -B build" in info["build"]

    def test_meson_detected_enables_python(self, tmp_path: Path) -> None:
        _touch(tmp_path / "meson.build")
        info = detect_project(tmp_path)
        assert info["label"] == "meson"
        assert info["pips"] == ["meson", "ninja"]
        assert info["python"] is True
        assert "meson setup build && ninja -C build" in info["build"]

    @pytest.mark.parametrize(
        "marker", ["pyproject.toml", "setup.py", "setup.cfg", "requirements.txt"]
    )
    def test_python_markers(self, tmp_path: Path, marker: str) -> None:
        _touch(tmp_path / marker)
        info = detect_project(tmp_path)
        assert info["label"] == "python"
        assert info["python"] is True
        assert "pip install ." in info["build"]

    def test_native_plus_python_keeps_native_label(self, tmp_path: Path) -> None:
        _touch(tmp_path / "CMakeLists.txt")
        _touch(tmp_path / "pyproject.toml")
        info = detect_project(tmp_path)
        assert info["label"] == "cmake"
        assert info["python"] is True

    @pytest.mark.parametrize("makefile", ["Makefile", "makefile", "GNUmakefile"])
    def test_makefile_variants(self, tmp_path: Path, makefile: str) -> None:
        _touch(tmp_path / makefile)
        info = detect_project(tmp_path)
        assert info["label"] == "make"
        assert 'make -j"$(nproc)"' in info["build"]

    def test_makefile_and_setup_py_coexistence_prefers_make_with_python_flag(
        self, tmp_path: Path
    ) -> None:
        # Regression fixture for SHIELDS-PTM (Makefile builds Fortran `ptm` + Python `setup.py`).
        _touch(tmp_path / "Makefile", "all: ptm python\n")
        _touch(tmp_path / "setup.py", "from setuptools import setup\n")
        info = detect_project(tmp_path)
        assert info["label"] == "make"
        assert info["python"] is True
        assert 'make -j"$(nproc)"' in info["build"]


class TestScanPython:
    def test_empty_repo(self, tmp_path: Path) -> None:
        assert scan_python(tmp_path) == {
            "files": 0,
            "third_party": [],
            "python_path": [],
            "py2_files": 0,
        }

    def test_ast_imports_relative_future_and_local_exclusion(self, tmp_path: Path) -> None:
        _touch(
            tmp_path / "main.py",
            "from __future__ import annotations\n"
            "import numpy as np\n"
            "import scipy.linalg, yaml\n"
            "from matplotlib.pyplot import plot\n"
            "from . import helper\n"
            "from ..sibling import thing\n"
            "import helper\n"
            "import subpkg\n",
        )
        _touch(tmp_path / "helper.py", "VALUE = 1\n")
        _touch(tmp_path / "subpkg" / "__init__.py", "")
        result = scan_python(tmp_path)
        assert result["files"] == 3
        assert result["py2_files"] == 0
        assert result["third_party"] == ["matplotlib", "numpy", "scipy", "yaml"]
        # subpkg is inside root -> parent is "." -> normpath("/app/repo/.") == "/app/repo"
        assert result["python_path"] == ["/app/repo"]

    def test_nested_package_records_python_path(self, tmp_path: Path) -> None:
        _touch(tmp_path / "src" / "myext" / "__init__.py", "")
        _touch(tmp_path / "scripts" / "run.py", "import myext\nimport requests\n")
        result = scan_python(tmp_path)
        assert result["third_party"] == ["requests"]
        assert result["python_path"] == ["/app/repo/src"]

    def test_skip_dirs_are_excluded(self, tmp_path: Path) -> None:
        _touch(tmp_path / "app.py", "import os\n")
        for skipped in (".git", "build", "dist", "__pycache__", ".venv", "node_modules"):
            assert skipped in SKIP_DIRS
            _touch(tmp_path / skipped / "ignored.py", "import should_not_appear\n")
        result = scan_python(tmp_path)
        assert result["files"] == 1
        assert result["third_party"] == ["os"]

    def test_extensionless_python_shebang_scanned_non_python_ignored(self, tmp_path: Path) -> None:
        _touch(tmp_path / "Plot", "#!/usr/bin/env python3\nimport astropy.units\n")
        _touch(tmp_path / "run_sh", "#!/bin/bash\nimport fake_bash_mod\n")
        _touch(tmp_path / "README", "plain text file\n")
        (tmp_path / "binary_blob").write_bytes(b"\x89PNG\r\n\x1a\nimport nope\n")
        result = scan_python(tmp_path)
        assert result["files"] == 1
        assert result["third_party"] == ["astropy"]

    def test_py2_syntax_error_falls_back_to_regex(self, tmp_path: Path) -> None:
        _touch(
            tmp_path / "legacy.py",
            "from __future__ import division\n"
            "import urllib2, ConfigParser as cp\n"
            "from h5py.highlevel import File\n"
            "import foo.bar, baz as b\n"
            "print 'py2 syntax triggers fallback'\n",
        )
        result = scan_python(tmp_path)
        assert result["files"] == 1
        assert result["py2_files"] == 1
        assert result["third_party"] == ["ConfigParser", "baz", "foo", "h5py", "urllib2"]
        assert "urllib2" in PY2_ONLY
        assert IMPORT_RX.search("from pkg.mod import sym")

    def test_max_files_limit(self, tmp_path: Path) -> None:
        # Note: scan_python checks `len(files) >= max_files` at directory boundaries
        # for *.py files, so files are placed in separate subdirectories here.
        for idx in range(10):
            _touch(tmp_path / f"dir_{idx}" / f"mod_{idx}.py", f"import dep_{idx}\n")
        result = scan_python(tmp_path, max_files=3)
        assert result["files"] == 3
        assert len(result["third_party"]) == 3

    def test_non_utf8_bytes_handled_gracefully(self, tmp_path: Path) -> None:
        (tmp_path / "latin.py").write_bytes(b"# \xff\xfe\nimport json\n")
        result = scan_python(tmp_path)
        assert result["files"] == 1
        assert result["third_party"] == ["json"]

    def test_scans_singular_test_dir_and_flags_md5_py2_only(self, tmp_path: Path) -> None:
        # Regression fixture for netcdf4-python (`test/` dir), LANLGeoMag (`md5`), spacepy (`__main__`).
        _touch(tmp_path / "src" / "netCDF4" / "__init__.py", "import numpy\nimport __main__\n")
        _touch(tmp_path / "test" / "run_all.py", "import netCDF4\nimport cftime\n")
        _touch(tmp_path / "legacy_hash.py", "import md5\n")
        result = scan_python(tmp_path)
        assert result["files"] == 3
        assert result["python_path"] == ["/app/repo/src"]
        assert result["third_party"] == ["cftime", "md5", "numpy"]
        assert "md5" in PY2_ONLY
