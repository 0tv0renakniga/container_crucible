# Refactor Phases (`forge` Branch)

This document defines the incremental handoff slices from the working `forge.py` monolith to the `src/forge/` package layout. Each slice must keep `forge.py` runnable and stay scoped to its boundary.

## Global Done Criteria

- `uv run pytest` passes with no container daemon required for unit tests.
- The agent lists every created, modified, and deleted file.
- The agent explicitly calls out any behavior or CLI flag differences relative to `forge.py`.
- No edits are made inside `test_repo_clones/`.

---

## Slice 1: Pure Extraction (`inspect/detect.py`, `inspect/diagnose.py`)

### Goal
Move pure, side-effect-free repository scanning and error-diagnosis logic out of `forge.py` into `src/forge/inspect/` while keeping `forge.py` delegating to them.

### Deliverables
- `src/forge/inspect/__init__.py`
- `src/forge/inspect/detect.py` (`detect_project`, `scan_python`, `SKIP_DIRS`, `PY2_ONLY`, `IMPORT_RX`)
- `src/forge/inspect/diagnose.py` (`command_action`, `diagnose`, `NEVRA`, `ERR_LINE`)
- `tests/test_detect.py` and `tests/test_diagnose.py`
- Thin import/delegation updates in `forge.py`

### Non-Goals
- Changing Podman container lifecycle, `LOGF`, or `Containerfile` output format.
- Adding new CLI flags or subcommands.

### Verification
- `uv run pytest tests/test_detect.py tests/test_diagnose.py`
- `python3 forge.py --help` succeeds.

---

## Slice 2: I/O, Config & Bundled Data (`io.py`, `data/`, `config/`)

### Goal
Eliminate module-global `LOGF` and current-working-directory assumptions by introducing injectable paths, and move static lookup tables into package data.

### Deliverables
- `src/forge/io.py` (streamed subprocess runner and logger bound to an explicit `log_path` / `work_dir`)
- `src/forge/data/packages.json`, `src/forge/data/source_recipes.json`, `src/forge/data/env_template.sh`, `src/forge/data/base_quay_imgs.json`
- `src/forge/config/loader.py` and `src/forge/config/validator.py` (loading via `importlib.resources` without mutating installed wheel files)
- Updated `forge.py` / `inspect/prober.py` wiring to accept explicit paths
- `tests/test_config_validator.py`

### Non-Goals
- Live Quay/GHCR API syncing (`registry/`).
- Interactive `--gen-config` wizard polish beyond minimal scaffolding.

### Verification
- `uv run pytest` passes with `tmp_path` fixtures and zero writes to repo root during tests.
- Probe run on `test_repo_clones/LANLGeoMag` writes logs/artifacts to the requested directory.

---

## Slice 3: Writers & Entry Points (`write/`, `__main__.py`, `cli.py`)

### Goal
Separate artifact rendering from probing by adding `src/forge/write/` and wiring `forge.__main__:main` and `[project.scripts]`.

### Deliverables
- `src/forge/write/__init__.py`
- `src/forge/write/containerfile.py`
- `src/forge/write/hardening.py`
- `src/forge/write/versioning.py`
- `src/forge/write/targets/__init__.py`, `base.py`, `ci.py`, `airflow.py`
- `src/forge/cli.py` and `src/forge/__main__.py`
- `pyproject.toml` `[project.scripts]` entry (`forge = "forge.__main__:main"`)
- Unit tests for `Containerfile` rendering, target specs, and pinning rules

### Non-Goals
- Automated CVE scanner ingestion or `numpy` v1->v2 compatibility gating in CI.
- Modifying `LANLGeoMag` source code.

### Verification
- `uv run pytest` passes.
- `uv run python -m forge --help` and `uv run forge --help` match `forge.py --help` flags.
- Generated `Containerfile` matches baseline expectations for `LANLGeoMag`.
