# forge

`forge` (from the `container_crucible` repository) probes a target repository inside a Podman container, discovers missing build/runtime dependencies, and generates a `Containerfile` and `config.yaml`.

## Current Baseline (`forge` branch)

The working implementation lives in `src/forge/` (post-Slice 8; the legacy root `forge.py` is retired), is verified against `test_repo_clones/LANLGeoMag`, and treats root `config.yaml` and `Containerfile` as optional baseline artifacts rather than required files. Waves 1–3 parity work is complete: context-relative `COPY` staging, `runtime_user`/`permissions`/read-only `--verify`, and `submodule_builds`/`executable_builds` with idempotency markers.

- Target blueprints live in `docs/directory_structure.md` and `docs/forge_architecture.md`.
- Refactor phases and handoff rules live in `docs/refactor_phases.md` (now including Slices 4–8).
- Stress-test repository coverage is documented in `docs/stress_test_repos.md`.

## Quick Start

Run through the installed console script:

```bash
uv run forge --config config.yaml
```

Or run as a Python module:

```bash
uv run python -m forge --config config.yaml
```

Both entry points accept the optional `--mode {ci,airflow}` flag to select the rendered `Containerfile` target profile:

```bash
uv run forge --config config.yaml --mode ci
uv run forge --config config.yaml --mode airflow
```

When `--mode` is omitted, `forge` defaults to baseline rendering (no target profile). Config loading and validation run before any probe container is started; load and validation errors are written to stderr and exit with a non-zero status.

## Current Package Layout

- `src/forge/cli.py` — argument parser and `main()` entry point; loads and validates config before probing, then runs `Prober`.
- `src/forge/__main__.py` — `python -m forge` entry point delegating to `forge.cli.main()` (also wired to the `forge` console script).
- `src/forge/io.py` — top-level `SessionIO` helper for streaming subprocess output and logging with injectable `work_dir` / `log_path`.
- `src/forge/inspect/` — `detect.py` (static build-system and Python import scanning), `diagnose.py` (log regexes to dependency fixes), `prober.py` (Podman probe/retry loop), `venv_plan.py` (multi-project `/opt/venv` ordering, editable installs, conflict reporting, and `PYTHONPATH` shadowing guard), `stages.py` (`BuildEnv`, `BuildStage`, `order_stages`, `wrap_stage_script`), and `ci_runner.py` (test/CI signal detection, regression status separation, and GitLab runner sync guardrails).
- `src/forge/config/` — `loader.py` (bundled defaults and YAML/JSON config loading) and `validator.py` (config schema/path validation returning `ValidationResult`).
- `src/forge/data/` — bundled lookup tables and templates (`packages.json`, `source_recipes.json`, `base_quay_imgs.json`, `env_template.sh`) loaded via `importlib.resources`.
- `src/forge/registry/` — `consolidate.py` (`podman images -a` inventory, `Containerfile`/manifest parsing, set-intersection consolidation, and `src/forge/data/` write guard).
- `src/forge/write/` — `containerfile.py` (renderer), `hardening.py` (hardening options and helpers), `versioning.py` (constraint normalization and compatibility pinning), `compat_gate.py` (offline compatibility gating), and `targets/` (`base.py`, `ci.py`, `airflow.py`) for target-specific profiles.

### Repository Scripts

- `scripts/gen_config.py` — generates starter YAML/JSON configs using `detect_project` and `detect_test_signals`, with `--with-hardening` and `Config.pl` / `Makefile` hints.
- `scripts/check_config.py` — single-config preflight check covering schema validation, test/CI signals, and optional `VenvInstallPlan` checks.
- `scripts/collect_matrix.py` — auto-discovers `.git` subdirectories under `--repo-root` and exports static Markdown/JSON inventory matrices (optional `--with-podman`).
- `scripts/consolidate_images.py` — builds markdown or JSON consolidation reports from local Podman images and `Containerfile` paths/globs, with optional fixture input and a `src/forge/data/` output guard.
- `scripts/check_fleet.py` — validates one or more forge config files or directories and reports optional multi-project venv plans, with `--skip-repo-check` and text/JSON output.
- `scripts/run_fleet.py` — orchestrates the 4-stage fleet workflow (matrix -> isolated staging -> preflight -> bounded sequential/parallel `forge` runs) and writes a TSV/JSON summary.

## Batch / Fleet Run

`forge` itself does not have a `--batch` or `--all` flag — each invocation probes one repository inside an isolated `work_dir` (never run inside the target repository). To process a directory of cloned repos (e.g. `~/new_repo_clones`), use `scripts/run_fleet.py`:

```bash
# Dry-run: export matrix, stage per-repo configs, and run preflight validation
uv run python scripts/run_fleet.py \
  --repo-root ~/new_repo_clones \
  --work-root /tmp/forge-fleet \
  --dry-run

# Live run (sequential default; use --jobs cautiously to bound Podman/disk usage)
uv run python scripts/run_fleet.py \
  --repo-root ~/new_repo_clones \
  --work-root /tmp/forge-fleet \
  --max-loops 3 --jobs 1 --verify
```

Running ~80 repositories can consume substantial disk and Podman container/image storage (especially with `--keep` or `--verify`); prefer `--dry-run` first and keep `--jobs` low.

Current unit-test coverage lives in `tests/` (170 tests): `test_detect.py`, `test_diagnose.py`, `test_config_validator.py`, `test_io.py`, `test_write.py`, `test_collect_matrix.py`, `test_multi_project_venv.py`, `test_ci_runner.py`, `test_consolidate.py`, `test_compat_gate.py`, `test_parity_a.py`, `test_build_stages.py`, `test_maturity_scripts.py`, `test_onboarding_scripts.py`, and `test_fleet_runner.py`.

### Library APIs (Post-Slice 8)

Consolidation (`forge.registry.consolidate`), regression suites (`forge.inspect.ci_runner`), and compatibility gating (`forge.write.compat_gate`) are currently library APIs; no new CLI flags have been added for them yet. Existing CLI flags and entry points remain unchanged.

`forge.write.compat_gate` handles offline Trivy/OSV/Syft/generic SBOM and vulnerability ingestion, the `accepted` / `pinned_fallback` / `waived` gate, waiver expiration handling, and `numpy<2` reuse.

### Optional Config Keys (Waves 2–3)

Waves 2–3 add optional config keys — `runtime_user`, `permissions`, `verify_read_only`, `submodule_builds`, `executable_builds`, `build_env`, and `marker_dir` — which are validated by `forge.config.validator` and wired into `Containerfile` rendering and `Prober` execution. CLI flags and entry points are unchanged.

### Accessing `inspect.diagnose` Module Constants

`src/forge/inspect/__init__.py` re-exports the `diagnose` function, so `import forge.inspect.diagnose as d` resolves to that function rather than the module. To access module-level constants such as `NEVRA`, `ERR_LINE`, `COMMAND_TO_PKG`, `PIP_TOOLS`, `MACRO_TO_PKG`, `LIB_KEYWORDS`, or `MODULE_TO_PIP`, use:

```python
import importlib

diagnose_mod = importlib.import_module("forge.inspect.diagnose")
print(diagnose_mod.NEVRA)
```
