# Slice 4 Stress-Test Matrix

Record actual `forge` runs against `test_repo_clones/*` (do not commit edits inside cloned repos).

## Run Matrix

| Repo | Commit SHA | README | Top-Level Markers | Expected `forge` Detect Branch | Likely Pitfall | Smoke Command (Beyond `--help`) | Probe Status | Smoke Status | Notes / Follow-up Issue |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `LANLGeoMag` | `f9a6df2e` | `README.md` | `configure.ac`, `tests` | `autotools` | Autotools + Python wrapper baseline | Import/run `LANLGeoMag` Python/C smoke check | | | Baseline reference |
| `IRBEM` | `b334492` | `README.install` | `Makefile` | `make` | Non-Autotools `Makefile`, Fortran/C flags, external data | Build `Makefile` target + verify `python/` wrapper | | | |
| `aacgmv2` | `5f85579` | `README.rst` | `pyproject.toml`, `setup.cfg`, `setup.py` | `python` | C extension packaging, NumPy ABI, bundled coefficients | `python -c "import aacgmv2; print(aacgmv2.wrapper.aacgmv2_info)"` | | | |
| `spacepy` | `fe61c254` | `README.md` | `pyproject.toml`, `requirements.txt`, `setup.py`, `tests` | `python` | Sequential sdist ordering (`numpy` first), Fortran/C, `PYTHONPATH` | `python -c "import spacepy"` + targeted `tests/` run | | | |
| `RAM-SCB` | `8508522` | `README.md` | `Dockerfile`, `Dockerfile.RoR`, `Makefile` | `make` | MPI/Fortran/Perl/XML setup, existing `Dockerfile` parity | Verify compiled binary/script entry + compare `Dockerfile` | | | |
| `SHIELDS-PTM` | `562bba2` | `README.md` | `Makefile`, `setup.py` | `make` (over `python`?) | `Makefile` + `setup.py` coexistence, split build targets | Run `ptm_python` import/smoke check + binary check | | | |
| `netcdf4-python` | `ceee5c56` | `README.htmldocs` | `pyproject.toml`, `setup.cfg`, `setup.py`, `test` | `python` | Native `netCDF-c`/HDF5, `test/` (not `tests/`), `LD_LIBRARY_PATH` | `python -c "import netCDF4"` + subset of `test/` | | | |
| `cmake_example` | `3cd8376` | `README.md` | `CMakeLists.txt`, `noxfile.py`, `pyproject.toml`, `tests` | `cmake` | CMake + `pybind11` build isolation, Python headers | `python -c "import cmake_example"` (or module) + `tests/` | | | |

## Per-Run Capture Checklist

1. **Verify SHA before re-running:** `git -C test_repo_clones/<repo> rev-parse --short HEAD`
2. **Isolate artifacts:** Run each probe with its own `work_dir` / log path so repos never overwrite `Containerfile` or logs.
3. **Classify failures:**
   - `detect` miss: wrong build system or missed Python/C imports (watch `SHIELDS-PTM` with both `Makefile` and `setup.py`).
   - `diagnose` miss: unmapped error regex -> add fixture to `tests/test_diagnose.py`.
   - `env`/`ABI` failure: missing `PKG_CONFIG_PATH`, `LD_LIBRARY_PATH`, NumPy ABI, or MPI/Fortran flags.
4. **Promote regressions:** Add unit tests to `tests/test_detect.py` or `tests/test_diagnose.py` before starting Slice 5.

