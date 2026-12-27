from __future__ import annotations

import pytest

from forge.inspect.diagnose import ERR_LINE, NEVRA, command_action, diagnose


class TestCommandAction:
    @pytest.mark.parametrize(
        "tool",
        ["ninja", "meson", "cython", "pytest", "/opt/venv/bin/ninja"],
    )
    def test_pip_tools(self, tool: str) -> None:
        expected = tool.rsplit("/", 1)[-1]
        assert command_action(tool) == ("pip", expected)

    @pytest.mark.parametrize(
        "tool",
        ["python", "python3", "pip", "pip3", "python3.9", "python3.11", "/usr/bin/python3.12"],
    )
    def test_python_tools(self, tool: str) -> None:
        assert command_action(tool) == ("python", "")

    @pytest.mark.parametrize(
        ("tool", "pkg"),
        [
            ("gcc", "gcc"),
            ("/usr/bin/g++", "gcc-c++"),
            ("gfortran", "gcc-gfortran"),
            ("pkg-config", "pkgconf-pkg-config"),
            ("mpicc", "openmpi-devel"),
            ("makeinfo", "texinfo"),
            ("cargo", "cargo"),
        ],
    )
    def test_dnf_mapped_tools(self, tool: str, pkg: str) -> None:
        assert command_action(tool) == ("dnf", pkg)

    @pytest.mark.parametrize("tool", ["obscuretool", "/usr/local/bin/mycli", "python3x"])
    def test_unknown_tool_falls_back_to_provides(self, tool: str) -> None:
        name = tool.rsplit("/", 1)[-1]
        assert command_action(tool) == ("provides", f"*/bin/{name}")


class TestRegexConstants:
    @pytest.mark.parametrize(
        ("line", "expected"),
        [
            ("zlib-devel-1.2.11-25.el8.x86_64 : Header files for zlib", "zlib-devel"),
            ("openssl-devel-1:1.1.1k-12.el8.x86_64 : Dev files", "openssl-devel"),
            ("autoconf-archive-2019.01.06-1.el8.noarch : Macros", "autoconf-archive"),
        ],
    )
    def test_nevra_matches_package_name(self, line: str, expected: str) -> None:
        m = NEVRA.match(line)
        assert m is not None
        assert m.group("n") == expected

    def test_err_line_case_insensitive(self) -> None:
        assert ERR_LINE.search("ERROR: something went wrong")
        assert ERR_LINE.search("Package foo was NOT FOUND")
        assert ERR_LINE.search("No module named 'bar'")
        assert not ERR_LINE.search("checking whether gcc accepts -g... yes")


class TestDiagnose:
    def test_empty_and_clean_log(self) -> None:
        assert diagnose("") == []
        assert diagnose("All checks passed.\ngsl found.\nBuild complete.") == []

    def test_configure_toolchain_errors(self) -> None:
        log = (
            "configure: error: no acceptable C compiler found in $PATH\n"
            "configure: error: C++ compiler cannot create executables\n"
            "configure: error: No Fortran compiler found\n"
        )
        assert diagnose(log) == [
            ("dnf", "gcc"),
            ("dnf", "gcc-c++"),
            ("dnf", "gcc-gfortran"),
        ]

    def test_lib_keywords_tail_window_vs_configure_error(self) -> None:
        # Old non-configure error line outside the 120-line tail is ignored for LIB_KEYWORDS
        old_err = "error: hdf5 library missing"
        old_cfg = "configure: error: could not find gsl"
        padding = ["ok line"] * 125
        tail_err = "ERROR: missing openssl headers"
        log = "\n".join([old_err, old_cfg, *padding, tail_err])
        acts = diagnose(log)
        assert ("dnf", "openssl-devel") in acts
        assert ("dnf", "gsl-devel") in acts
        assert ("dnf", "hdf5-devel") not in acts

    def test_missing_command_patterns(self) -> None:
        log = (
            "bash: g++: command not found\n"
            "/usr/bin/env: bison: not found\n"
            'Can\'t exec "aclocal": No such file or directory\n'
            "env: 'flex': No such file or directory\n"
            "Unknown compiler(s): ['gfortran']\n"
            'CMake Error: CMake was unable to find a build program corresponding to "Ninja".\n'
        )
        acts = diagnose(log)
        assert ("dnf", "gcc-c++") in acts
        assert ("dnf", "bison") in acts
        assert ("dnf", "automake") in acts
        assert ("dnf", "flex") in acts
        assert ("dnf", "gcc-gfortran") in acts
        assert ("pip", "ninja") in acts

    def test_missing_headers_honors_pyver(self) -> None:
        log = (
            "src/mod.c:1:10: fatal error: Python.h: No such file or directory\n"
            "include/foo.c:2:10: fatal error: sys/bar.hpp: No such file or directory\n"
            "a.cc:3:10: fatal error: baz.hh: No such file or directory\n"
            "b.cc:4:10: fatal error: qux.H: No such file or directory\n"
        )
        acts = diagnose(log, pyver="3.12")
        assert acts == [
            ("dnf", "python3.12-devel"),
            ("provides", "*/sys/bar.hpp"),
            ("provides", "*/baz.hh"),
            ("provides", "*/qux.H"),
        ]

    def test_missing_link_libs(self) -> None:
        log = "/usr/bin/ld: cannot find -lgslcblas\n/usr/bin/ld: cannot find -lstdc++-static\n"
        assert diagnose(log) == [
            ("dnf", "gsl-devel"),
            ("provides", "*/libgslcblas.so"),
            ("provides", "*/libstdc++-static.so"),
        ]

    def test_pkgconfig_and_meson_dependencies(self) -> None:
        log = (
            "No package 'libxml-2.0' found\n"
            "Package 'gtk+-3.0', required by 'virtual:world', not found\n"
            "Package 'foo-bar' was not found\n"
            'Dependency "cairo" not found\n'
            "Run-time dependency glib-2.0 found: NO\n"
        )
        acts = diagnose(log)
        for dep in ("libxml-2.0", "gtk+-3.0", "foo-bar", "cairo", "glib-2.0"):
            assert ("provides", f"pkgconfig({dep})") in acts

    def test_cmake_patterns(self) -> None:
        log = (
            'Could not find a package configuration file provided by "Eigen3"\n'
            "CMake Error at CMakeLists.txt:10 (find_package):\n"
            "  Could NOT find GSL (missing: GSL_LIBRARY)\n"
            "CMake Error at CMakeLists.txt:20 (find_package):\n"
            "  Could NOT find CustomFoo (missing: CustomFoo_LIBRARY)\n"
        )
        acts = diagnose(log)
        assert ("provides", "cmake(Eigen3)") in acts
        assert ("dnf", "gsl-devel") in acts
        assert ("provides", "*/libcustomfoo.so") in acts

    def test_autoconf_macros(self) -> None:
        log = (
            "warning: possibly undefined macro: LT_INIT\n"
            "warning: possibly undefined macro: PKG_CHECK_MODULES\n"
            "warning: possibly undefined macro: AX_BOOST_BASE\n"
            "warning: possibly undefined macro: AM_GNU_GETTEXT\n"
            "warning: possibly undefined macro: AM_PATH_PYTHON\n"
            "warning: possibly undefined macro: UNKNOWN_MACRO\n"
        )
        assert diagnose(log) == [
            ("dnf", "libtool"),
            ("dnf", "pkgconf-pkg-config"),
            ("dnf", "autoconf-archive"),
            ("dnf", "gettext-devel"),
            ("dnf", "automake"),
        ]

    def test_python_module_pyver_and_rust(self) -> None:
        log = (
            "ModuleNotFoundError: No module named 'yaml.loader'\n"
            "ModuleNotFoundError: No module named 'custom_pkg'\n"
            "ERROR: Package 'foo' requires a different Python: 3.9.10 not in '>=3.10'\n"
            "error: can't find Rust compiler\n"
        )
        acts = diagnose(log, pyver="3.9")
        assert acts == [
            ("pip", "pyyaml"),
            ("pip", "custom_pkg"),
            ("pyver", "3.11"),
            ("dnf", "rust"),
            ("dnf", "cargo"),
        ]
        # Already on 3.11 -> no pyver upgrade emitted
        assert ("pyver", "3.11") not in diagnose(log, pyver="3.11")

    def test_ordering_and_deduplication(self) -> None:
        log = (
            "ModuleNotFoundError: No module named 'yaml'\n"
            "ModuleNotFoundError: No module named 'yaml'\n"
            "warning: possibly undefined macro: LT_INIT\n"
            "cannot find -lfoo\n"
            "bar.h: No such file or directory\n"
            "bash: bison: command not found\n"
            "configure: error: C++ compiler missing\n"
            "configure: error: C++ compiler missing\n"
        )
        assert diagnose(log) == [
            ("dnf", "gcc-c++"),
            ("dnf", "bison"),
            ("provides", "*/bar.h"),
            ("provides", "*/libfoo.so"),
            ("dnf", "libtool"),
            ("pip", "pyyaml"),
        ]

    def test_4000_line_blob_cap(self) -> None:
        log = "\n".join(["ModuleNotFoundError: No module named 'ancient'", *["ok"] * 4000])
        assert diagnose(log) == []

    def test_stress_repo_error_patterns(self) -> None:
        # Representative errors from IRBEM, RAM-SCB, netcdf4-python, spacepy, cmake_example.
        log = (
            "make: gfortran: command not found\n"
            "fatal error: netcdf.h: No such file or directory\n"
            "CMake Error at CMakeLists.txt:14 (find_package):\n"
            '  Could not find a package configuration file provided by "pybind11"\n'
            "ModuleNotFoundError: No module named 'Cython'\n"
            "ModuleNotFoundError: No module named 'skbuild'\n"
        )
        acts = diagnose(log)
        assert ("dnf", "gcc-gfortran") in acts
        assert ("provides", "*/netcdf.h") in acts
        assert ("provides", "cmake(pybind11)") in acts
        assert ("pip", "cython") in acts
        assert ("pip", "scikit-build") in acts

    def test_slice4_live_probe_failure_patterns(self) -> None:
        # Real failure lines captured in /tmp/forge-matrix logs.
        cuda_log = (
            "CMake Error at /usr/share/cmake/Modules/CMakeDetermineCUDACompiler.cmake:180 (message):\n"
            "  Failed to find nvcc.\n"
            "  Compiler requires the CUDA toolkit.\n"
        )
        assert ("provides", "*/bin/nvcc") in diagnose(cuda_log)
        # Ensure multi-word prose is not misclassified as a binary name.
        assert diagnose("Failed to find a valid configuration.") == []

        netcdf_log = 'ValueError: Did not find netCDF version 4 headers.\n'
        assert ("dnf", "netcdf-devel") in diagnose(netcdf_log)

        # Parallel Fortran module race (SHIELDS-PTM) has no package fix.
        mod_race = "Fatal Error: Can't open module file 'global.mod' for reading at (1): No such file or directory\n"
        assert diagnose(mod_race) == []
