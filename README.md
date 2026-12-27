# forge

`forge` (from the `container_crucible` repository) probes a target repository inside a Podman container, discovers missing build/runtime dependencies, and generates a `Containerfile` and `config.yaml`.

## Current Baseline (`forge` branch)

The working implementation lives in the `src/forge/` package (post-Slice 3; the legacy root `forge.py` has been retired) and is paired with `config.yaml` and `Containerfile`, verified against `test_repo_clones/LANLGeoMag`. The root `config.yaml` and `Containerfile` are baseline artifacts for this reference workflow.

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
- `src/forge/inspect/` — `detect.py` (static build-system and Python import scanning), `diagnose.py` (log regexes to dependency fixes), and `prober.py` (Podman probe/retry loop).
- `src/forge/config/` — `loader.py` (bundled defaults and YAML/JSON config loading) and `validator.py` (config schema/path validation returning `ValidationResult`).
- `src/forge/data/` — bundled lookup tables and templates (`packages.json`, `source_recipes.json`, `base_quay_imgs.json`, `env_template.sh`) loaded via `importlib.resources`.
- `src/forge/write/` — `containerfile.py` (renderer), `hardening.py`, `versioning.py`, and `targets/` (`base.py`, `ci.py`, `airflow.py`) for target-specific profiles.

Current unit-test coverage lives in `tests/`: `test_detect.py`, `test_diagnose.py`, `test_config_validator.py`, `test_io.py`, and `test_write.py`.

### Accessing `inspect.diagnose` Module Constants

`src/forge/inspect/__init__.py` re-exports the `diagnose` function, so `import forge.inspect.diagnose as d` resolves to that function rather than the module. To access module-level constants such as `NEVRA`, `ERR_LINE`, `COMMAND_TO_PKG`, `PIP_TOOLS`, `MACRO_TO_PKG`, `LIB_KEYWORDS`, or `MODULE_TO_PIP`, use:

```python
import importlib

diagnose_mod = importlib.import_module("forge.inspect.diagnose")
print(diagnose_mod.NEVRA)
```
