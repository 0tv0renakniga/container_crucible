# Quickstart: Onboarding an Unseen Repository

Follow this four-step workflow to probe, verify, and harden a repository with `forge` without polluting the repo root or modifying the source checkout.

## 1. Generate a Starter Config

```bash
mkdir -p /tmp/forge-work/myrepo
uv run python scripts/gen_config.py \
  --repo /path/to/myrepo \
  --output /tmp/forge-work/myrepo/config.yaml
```

Add `--with-hardening` to scaffold `runtime_user`, `permissions`, and `verify_read_only: true`:

```bash
uv run python scripts/gen_config.py \
  --repo /path/to/myrepo \
  --with-hardening \
  --output /tmp/forge-work/myrepo/config.yaml
```

Review the generated file (especially `base_image` — pin a specific tag instead of `:latest` for reproducible builds — and any commented `submodule_builds:` hints emitted for `Config.pl` or non-Autotools `Makefile` repos).

## 2. Preflight Check

```bash
uv run python scripts/check_config.py /tmp/forge-work/myrepo/config.yaml
```

This runs schema validation (`validate_config`), read-only test/CI signal detection (`detect_test_signals`), and multi-project `VenvInstallPlan` checks when `extra_python_projects` is present. Fix any `[FAIL]` errors before starting a container.

## 3. Probe + `--verify` in an Isolated Work Directory

Run `forge` from the isolated work directory so `Containerfile`, `forge-env.sh`, `forge.log`, and the staged `repo/` copy stay together and self-contained (never overwriting repo-root files):

```bash
cd /tmp/forge-work/myrepo
uv run --project /path/to/container_crucible forge -c config.yaml --verify
```

Wave 1 automatically stages external `repo_name` checkouts into `<work_dir>/repo` (preserving `.git` for version-stamped builds) and emits `COPY repo /app/repo`. Wave 2 `--verify` builds with `podman build -f Containerfile -t <image> <work_dir>` and runs with `--read-only` / `--tmpfs /tmp` when `verify_read_only: true` or `read_only_rootfs: true` is set.

## 4. Triage `forge.log` on Failure

Inspect the final build/verify lines in `/tmp/forge-work/myrepo/forge.log`:

```bash
grep -n -E "^>>> |error:|Error:|ERROR:|Fatal Error|No such file|Unable to find|FAILED" forge.log | tail -n 40
```

Common failure patterns seen across the Slice 4 stress matrix:

- **Build passes, `--verify` fails (e.g., `IRBEM`):** The library (`./libirbem.so`) compiled and `Containerfile` was written, but the runtime smoke command failed under the final environment or `--read-only` rootfs. Inspect `test_cmd`, runtime `PATH`/`LD_LIBRARY_PATH`, or writable temp paths (`--tmpfs /tmp`, explicit `permissions` rules) and re-run with `--keep` if you need an interactive shell (`podman exec -it <image>-probe bash -l`).
- **Missing generated makefile (e.g., `RAM-SCB` `Makefile:4: Makefile.def: No such file or directory`):** A pre-build generator (`./Config.pl`) must run before `make`. Add a `submodule_builds:` stage (see [examples/staged_native.yaml](file:///home/scotty/dev/container_crucible/examples/staged_native.yaml)) — `submodule_builds` run **before** the main build with `.done`/`.skipped` idempotency markers.
- **Missing UBI 8 `-devel` RPM (e.g., `netcdf4-python` `netcdf-devel`):** Add a `source_builds:` recipe (built into `/usr/local`, automatically picked up via `BuildEnv`).
- **Parallel Fortran `.mod` race (e.g., `SHIELDS-PTM` `Can't open module file 'global.mod'`):** Override `build_cmd` to run serial `make` without `-j`.

## Copy-Pasteable Examples

- [examples/basic_python.yaml](file:///home/scotty/dev/container_crucible/examples/basic_python.yaml) — minimal Python package config
- [examples/hardened_readonly.yaml](file:///home/scotty/dev/container_crucible/examples/hardened_readonly.yaml) — non-root `runtime_user`, `permissions`, and `verify_read_only: true`
- [examples/staged_native.yaml](file:///home/scotty/dev/container_crucible/examples/staged_native.yaml) — `submodule_builds` + `build_env` + `marker_dir` for pre-build generators like `Config.pl`
