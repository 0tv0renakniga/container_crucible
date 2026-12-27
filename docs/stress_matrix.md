# Slice 4 Stress-Test Matrix

Recorded `forge` static inspection and live Podman probe triage against `test_repo_clones/*` using isolated artifacts under `/tmp/forge-matrix` (do not commit edits inside cloned repos).

Generate or refresh summaries with:

```bash
uv run python scripts/collect_matrix.py
uv run python scripts/collect_matrix.py --format json
uv run python scripts/collect_matrix.py --with-podman --work-root /tmp/forge-matrix
```

## Run Matrix (`/tmp/forge-matrix`, `max_loops=3`, `verify=False`)

All 4 passing probes built real artifacts and emitted a `Containerfile`; none of the 4 failing probes exhausted `max_loops=3`. Runtime smoke checks were `not-run` because `scripts/collect_matrix.py --with-podman` ran with `verify=False` (containers removed after `Containerfile` generation) and Podman storage is read-only inside the agent sandbox.

| Repo | Commit SHA | Detect Label (`python`) | `scan_python` Summary | Probe Status | `Containerfile` | Smoke Status | Failure Class / Exact Root Cause or Audit Notes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `LANLGeoMag` | `f9a6df2e` | `autotools` (`False`) | 93 files, 8 py2, `['/app/repo/Python', '/app/repo/Python/ctypesgen']`, 44 imports (`PY2_ONLY`: `md5`) | `pass` (attempt 3/3) | Yes (2094 B) | `not-run` (`verify=False`; sandbox Podman read-only) | Built `gsl-2.8` + `hdf5-1.14.4-3` from source, installed `lgmpy`/`Lgm_Wrap.py`. Audit: false-unresolved `pylab` (fixed in `prober.py`); bogus pip tries on local modules (`Lgm_Wrap`, `LstarVersusPA`, `dream_option_parser`, `unittest_pretty`) |
| `IRBEM` | `b334492` | `make` (`False`) | 9 files, 0 py2, `['/app/repo/python']`, 19 imports | `pass` (attempt 2/3) | Yes (1306 B) | `not-run` (`verify=False`; sandbox Podman read-only) | Installed `gcc-gfortran`, built `bin/libirbem.linux64.gfortran64.so` -> `./libirbem.so`. Audit: false-unresolved `mpl_toolkits` (fixed in `prober.py`); docs imports pulled in `sphinx`/`docutils` |
| `aacgmv2` | `5f85579` | `python` (`True`) | 14 files, 0 py2, `['/app/repo']`, 15 imports | `pass` (attempt 1/3) | Yes (1135 B) | `not-run` (`verify=False`; sandbox Podman read-only) | Built & installed `aacgmv2-2.7.1-cp311-cp311-linux_x86_64.whl` (`probe_commands: []`). Audit: dev scripts pulled in `pyproject_parser`/`pytest`; `ENV PYTHONPATH=/app/repo` may shadow installed `.so` wheel |
| `spacepy` | `fe61c254` | `python` (`True`) | 116 files, 4 py2, `['/app/repo']`, 82 imports (`PY2_ONLY`: `ConfigParser`) | `pass` (attempt 2/3) | Yes (1381 B) | `not-run` (`verify=False`; sandbox Podman read-only) | Compiled `libspacepy.so` + installed `gcc-gfortran` + built `spacepy-0.9.0a0-cp37-abi3-linux_x86_64.whl`. Audit: false-unresolved `pylab`/`pkg_resources` (fixed); installed unrelated PyPI `Nio-3.4.2` (intended conda `PyNIO`); tried `pip install __main__` (fixed); `PYTHONPATH=/app/repo` triggered pip "Not uninstalling spacepy at /app/repo" warning |
| `RAM-SCB` | `8508522` | `make` (`False`) | 9 files, 0 py2, `[]`, 26 imports (`PY2_ONLY`: `cStringIO`, `urllib2`) | `fail (rc=1)` (attempt 1/3) | No | `not-run` (probe failed) | **`detect` miss** (missing pre-build step): `Makefile:4: Makefile.def: No such file or directory`. Repo `Dockerfile` runs `./Config.pl -install -compiler=gfortran -mpi=openmpi -openmp -gsl -ncdf && make` and installs `libnetcdff-dev`. Noise: `pip install paraview` failed (no wheel) |
| `SHIELDS-PTM` | `562bba2` | `make` (`True`) *(fixed)* | 25 files, 0 py2, `['/app/repo']`, 21 imports | `fail (rc=1)` (attempt 2/3) | No | `not-run` (probe failed) | **`env`/build-flag miss** (parallel `make -j` race): attempt 1 installed `gcc-gfortran`; attempt 2 failed `Fatal Error: Can't open module file 'global.mod' for reading at (1): No such file or directory` (`src/interpolation.o`). `ptm_python` finished installing in parallel. Audit: false-unresolved `mpl_toolkits` (fixed in `prober.py`) |
| `netcdf4-python` | `ceee5c56` | `python` (`True`) | 84 files, 0 py2, `['/app/repo/src']`, 36 imports | `fail (rc=1)` (attempt 1/3) | No | `not-run` (probe failed) | **`packages`/`source_recipes` gap**: `ValueError: Did not find netCDF version 4 headers.` -> `diagnose` correctly proposed `dnf: netcdf-devel`, then `dnf install -y netcdf-devel` failed `Error: Unable to find a match: netcdf-devel` (no UBI 8 RPM and no `source_recipes.json` entry) |
| `cmake_example` | `3cd8376` | `cmake` (`True`, `pkgs=['cmake']`) | 4 files, 0 py2, `['/app/repo/src']`, 4 imports | `fail (rc=1)` (attempt 1/3) | No | `not-run` (probe failed) | **`diagnose` + `env`/toolchain miss**: `CMakeDetermineCUDACompiler.cmake:180: Failed to find nvcc.` (`Compiler requires the CUDA toolkit.`). Pinned commit is `cuda_example` (`LANGUAGES CXX CUDA`); `diagnose.py` updated to emit `provides */bin/nvcc`, though UBI 8 has no default CUDA RPM |

## Fixes Applied During Slice 4 Triage

- **`src/forge/inspect/prober.py`:** In `python_prepare()`, skip `name in self.pips` and clear `self.last_out` before `add_pip(name)`. Previously, aliases mapped via `MODULE_TO_PIP` (`pylab`/`mpl_toolkits` -> `matplotlib`, `pkg_resources` -> `setuptools`) returned `False` from `add_pip()` when the target package was already installed, fell through to `diagnose()` on stale `self.last_out`, and falsely appended the alias to `self.unresolved`.
- **`src/forge/inspect/detect.py`:**
  - Moved `has("Makefile", "makefile", "GNUmakefile")` ahead of `elif python:` (`SHIELDS-PTM` fix).
  - Added `"md5"` to `PY2_ONLY` (`LANLGeoMag` fix).
  - Discarded `"__main__"` alongside `"__future__"` (`spacepy` fix — stopped `pip install __main__`).
- **`src/forge/inspect/diagnose.py`:** Added single-token `Failed to find ([\w.+/-]+)\.` matcher in section 3 so CMake errors like `Failed to find nvcc.` resolve to `("provides", "*/bin/nvcc")` without matching multi-word prose.

## Audit Notes & Deferred Follow-ups

- **Stderr logging gap:** `print(..., file=sys.stderr)` messages (such as `!! could not resolve modules ...`) were not captured in `SessionIO`'s `forge.log` (only `say()` and streamed subprocess stdout/stderr were).
- **PyPI name-collision risk (`spacepy`):** Scanning `import Nio` installed the unrelated PyPI package `Nio-3.4.2` (`safepickle`) instead of skipping conda-only `PyNIO`.
- **`PYTHONPATH=/app/repo` shadowing (`aacgmv2`, `spacepy`):** Adding `/app/repo` to `PYTHONPATH` after `pip install .` can shadow compiled wheels in `/opt/venv` and triggered pip's `"Not uninstalling spacepy at /app/repo"` warning.
- **`netcdf-devel` source recipe:** Add a `source_recipes.json` entry (after `hdf5-devel`) if `netcdf4-python` support on stock UBI 8 is desired.
- **Parallel Fortran `make -j` fallback (`SHIELDS-PTM`):** Retry with serial `make` when logs contain `Can't open module file`.
- **Pre-build script detection (`RAM-SCB`):** Detect `Config.pl` / custom pre-build instructions (or require explicit `probe_commands` / `build_cmd` in config).
- **Pure-Python repos with convenience `Makefile`s:** Monitor `Makefile` precedence for docs/lint-only Makefiles.
- **Runtime smoke checks:** Re-run with `--verify` (or `podman build` + smoke command per repo) on a host with writable Podman storage to turn `Smoke Status` from `not-run` to pass/fail.

## Per-Run Capture Checklist

1. **Verify SHA before re-running:** `git -C test_repo_clones/<repo> rev-parse --short HEAD`
2. **Isolate artifacts:** Run each probe with its own `work_dir` / log path so repos never overwrite `Containerfile` or logs.
3. **Classify failures:**
   - `detect` miss: wrong build system or missed Python/C imports (watch `SHIELDS-PTM` with both `Makefile` and `setup.py`).
   - `diagnose` miss: unmapped error regex -> add fixture to `tests/test_diagnose.py`.
   - `env`/`ABI` failure: missing `PKG_CONFIG_PATH`, `LD_LIBRARY_PATH`, NumPy ABI, or MPI/Fortran flags.
4. **Promote regressions:** Add unit tests to `tests/test_detect.py` or `tests/test_diagnose.py` before starting Slice 5.
