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

---

## Slice 4: Multi-Repo Stress Matrix & Real Verification (No `--help`-Only Bar)

### Goal
Raise verification past `--help` by running `forge` against `test_repo_clones/LANLGeoMag` and adjacent C/Fortran/Python stress targets (`PRBEM/IRBEM`, `aburrell/aacgmv2`, `spacepy/spacepy`, and optionally `lanl/RAM-SCB` or `lanl/SHIELDS-PTM`), capturing failure modes as fixtures.

### Deliverables
- Harness/script or documented run matrix under `docs/` or `scripts/` (still keeping cloned repos untracked under `test_repo_clones/`).
- Recorded build/runtime smoke assertions (import checks, CLI/library smoke execution, exit codes) beyond `--help`.
- Regression fixtures in `tests/` for newly discovered `diagnose.py` / `detect.py` misses.

### Verification
- Documented pass/fail matrix across the selected repos plus `uv run pytest -v`.

---

## Slice 5: Multi-Project Venv & Editable Install Edge Cases

### Goal
Handle installing multiple local Python projects from `test_repo_clones/` into the same container `/opt/venv` (including `pip install --no-build-isolation -e .` workflows) without clobbering shared dependencies or `PYTHONPATH`.

### Deliverables
- Ordered/constraint-aware install handling in the probe/build layer for multiple local packages.
- Conflict detection/reporting for overlapping Python package bounds and editable-install failures.
- Unit tests using `tmp_path` / mocked runners for multi-package install ordering.

### Verification
- `uv run pytest -v` and a container probe run installing >1 local Python project into `/opt/venv`.

---

## Slice 6: Existing CI/CD & Regression Test Execution

### Goal
Execute existing project regression suites after build/install succeeds, including optional local GitLab-style CI execution (Podman-backed `gitlab-runner` or `gitlab-ci-local` when CI config exists) while respecting tracked-file sync constraints.

### Deliverables
- Detection and opt-in runner hook for repo test suites and CI definitions.
- Clear reporting separating **build pass**, **regression test pass/fail**, and **skipped (no tests)**.
- Guardrails/warnings when untracked local edits would be ignored by isolated CI runners.

### Verification
- `uv run pytest -v` and at least one end-to-end probe run executing a repo's regression suite.

---

## Slice 7: Base Image Consolidation & Golden Layer Derivation

### Goal
Add utility tooling to inventory local images (`podman images -a` / `localhost` filtering), collect generated `Containerfile`s or registry metadata, and compute dependency/package intersections to propose consolidated base images.

### Deliverables
- Inventory and set-intersection module (e.g. under `src/forge/registry/` or a small consolidation helper).
- Report/candidate output showing shared RPM/pip/source-recipe sets and per-project deltas.
- Unit tests verifying intersection, delta calculation, and empty/disjoint inputs.

### Verification
- `uv run pytest -v` and a dry-run consolidation report over ≥2 sample `Containerfile`s or image manifests.

---

## Slice 8: Vulnerability Scanning & Compat-Gated Remediation

### Goal
Deferred until Slices 4–7 stabilize real builds: ingest vulnerability/SBOM reports, gate upgrades (such as `numpy` 1.x → 2.x) on target project regression tests, and emit pins/waivers when upgrades break behavior.

### Deliverables
- Scanner ingestion, `compat_gate.py`, and policy/waiver output alongside the generated `Containerfile`.
- Tests covering upgrade-accepted, upgrade-rejected-and-pinned, and waiver-expiration cases.

### Verification
- `uv run pytest -v` and policy/gate dry-run fixtures.

