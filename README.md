# forge

`forge` (from the `container_crucible` repository) probes a target repository inside a Podman container, discovers missing build/runtime dependencies, and generates a `Containerfile` and `config.yaml`.

## Current Baseline (`forge` branch)

The working reference implementation is currently `forge.py` paired with `config.yaml` and `Containerfile`, verified against `test_repo_clones/LANLGeoMag`.

- Target blueprints live in `docs/directory_structure.md` and `docs/forge_architecture.md`.
- Refactor phases and handoff rules live in `docs/refactor_phases.md`.

## Quick Start (Current Baseline)

```bash
python3 forge.py --config config.yaml

