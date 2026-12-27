# Forge Package Blueprint

## forge (package root)

### `__init__.py`
Package-level metadata and public re-exports for `forge`. Keep imports lightweight so `import forge` does not trigger Podman checks, CLI parsing, or large JSON loads.

### `__main__.py`
Module entry point enabling `python -m forge` and `[project.scripts]` execution. Delegates immediately to `forge.cli.main()` and passes its integer exit code to `sys.exit()`.

### `cli.py`
Command-line argument parser and top-level dispatcher for `forge`. Handles early-exit authoring/validation flags (`--gen-config`, `--check-config`) before orchestrating `inspect/prober.py` and `write/containerfile.py`.

### `io.py`
Subprocess execution and logging primitives with injectable output paths. Streams `podman` and shell output live to stdout and an explicit log file without relying on module-global file handles or current-working-directory assumptions.

## config

### `config/__init__.py`
Exports the public configuration API (`load_config`, `run_config_wizard`, `validate_config_file`) for callers outside the `config/` subpackage.

### `config/loader.py`
Loads and merges configuration layers in deterministic order: bundled `data/` defaults, user YAML/JSON files, environment overrides, and explicit CLI values. Returns normalized dictionaries or dataclasses without mutating installed package data.

### `config/wizard.py`
Interactive `--gen-config` flow that prompts users for project and target options, optionally pre-fills hints from `inspect/detect.py`, and writes a starter YAML configuration file.

### `config/validator.py`
Pre-flight `--check-config` validation engine. Checks schema types, required keys, filesystem paths, source recipe references, compatibility pins, and target constraints without starting containers.

## inspect

### `inspect/__init__.py`
Exports the inspection stage entry points (`detect_project`, `scan_python`, `diagnose`, `Prober`) for pipeline orchestration.

### `inspect/detect.py`
Static repository inspection for build systems (autotools, CMake, Meson, Make, Python) and Python imports. Operates on a `Path` with no container or network dependencies so it can be unit-tested directly.

### `inspect/diagnose.py`
Pure log-analysis and error-classification functions that map build, linker, `pkg-config`, CMake, and Python failures into ordered `(kind, arg)` remediation actions. Contains no subprocess or Podman calls.

### `inspect/prober.py`
Stateful container probe loop that starts a long-lived Podman container, copies the target repository, runs builds, invokes `diagnose.py`, installs missing RPM/pip/source dependencies, and records verified build state.

## write

### `write/__init__.py`
Exports the primary artifact-writing interfaces (`TargetSpec`, `render_containerfile`) for `cli.py` and callers.

### `write/containerfile.py`
Renders a reproducible `Containerfile` from probed dependencies, environment scripts, hardening rules, version constraints, and a `TargetSpec`. Keeps template assembly deterministic and separate from CLI argument parsing.

### `write/hardening.py`
Defines Podman and OCI hardening controls—such as non-root user setup, dropped capabilities, read-only rootfs guidance, and cache cleanup—and formats them into `Containerfile` directives and runtime notes.

### `write/versioning.py`
Applies dependency pins, pip constraints, and behavior-gate outcomes (such as keeping `numpy<2` when an upgrade breaks tests) so security remediation does not silently regress target projects.

## write/targets

### `write/targets/__init__.py`
Exports built-in target profile factories (`ci_target`, `airflow_target`) and the `TargetSpec` contract.

### `write/targets/base.py`
Defines the `TargetSpec` dataclass capturing mode-specific packages, pip constraints, environment variables, and container entrypoints.

### `write/targets/ci.py`
Builds the `TargetSpec` for GitHub Actions and CI/CD images, favoring fast build/test tooling, deterministic environment variables, and shell-friendly entrypoints.

### `write/targets/airflow.py`
Builds the `TargetSpec` for Apache Airflow processing images, attaching Airflow runtime constraints, DAG/task environment defaults, and `airflow` entrypoint settings.

## registry

### `registry/__init__.py`
Exports registry lookup and manifest-update helpers without forcing network calls on package import.

### `registry/quay_client.py`
Queries external container registries (such as Quay.io or GitHub Container Registry) for available tags, digests, and metadata. Isolates HTTP retries, timeouts, and auth handling from rendering code.

### `registry/updater.py`
Merges newly resolved base-image entries into a target JSON manifest (such as an output copy of `base_quay_imgs.json`) using explicit paths so installed wheel data is never mutated in place.

