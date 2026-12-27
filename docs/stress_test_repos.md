# Stress-Test Repositories for `forge`

These public repositories complement `test_repo_clones/LANLGeoMag` (C + GNU Autotools + scientific libraries) to raise verification past `--help` and expose build, linker, packaging, and runtime edge cases in `forge`.

## Heliophysics & Space-Physics Targets

- **PRBEM/IRBEM**
  - URL: https://github.com/PRBEM/IRBEM
  - Why selected: Multi-language Fortran/C build targets (`make OS=... ENV=...`) with external coefficient datasets; stresses mixed-language symbol resolution, compiler flags, and non-Autotools makefiles.
- **aburrell/aacgmv2**
  - URL: https://github.com/aburrell/aacgmv2
  - Why selected: Python wrapper around the AACGM-v2 C library; stresses C-extension packaging, NumPy ABI compatibility, and bundled coefficient/resource lookups across Python versions.
- **spacepy/spacepy**
  - URL: https://github.com/spacepy/spacepy
  - Why selected: Integrates compiled Fortran/C extensions with scientific Python stacks; stresses sequential sdist install ordering (e.g., `numpy` before dependent packages), `PYTHONPATH`, and extension imports.
- **lanl/RAM-SCB**
  - URL: https://github.com/lanl/RAM-SCB
  - Why selected: HPC-style magnetosphere modeling code; stresses MPI/compiler toolchains, math library discovery, and environment-variable assumptions outside pure pip wheels.
- **lanl/SHIELDS-PTM**
  - URL: https://github.com/lanl/SHIELDS-PTM
  - Why selected: Adjacent LANL particle-tracing repository; stresses multi-component build scripts, non-standard paths, and repeatable UBI/Podman probe loops.

## Adjacent Scientific C/C++ + Python Targets

- **Unidata/netcdf4-python**
  - URL: https://github.com/Unidata/netcdf4-python
  - Why selected: Wraps native NetCDF/HDF5 C libraries with Cython/Python bindings; exposes `PKG_CONFIG_PATH`, `-I`/`-L` header/library search failures, and `LD_LIBRARY_PATH` mismatches.
- **pybind/cmake_example**
  - URL: https://github.com/pybind/cmake_example
  - Why selected: Minimal CMake + `pybind11` bridge; isolates CMake config-package lookup (`cmake(...)`), `scikit-build`/setuptools build-isolation edge cases, and Python header detection.

## Verification past `--help`

Validate targets end-to-end against a real UBI/RHEL Podman image: confirm build success, smoke-test runtime imports, and check resolved `.so` shared libraries inside the container rather than relying only on CLI help output.

