container_crucible/
├── pyproject.toml
├── README.md
├── docs/
│   ├── directory_structure.md
│   ├── forge_architecture.md
│   ├── quickstart_unseen_repo.md
│   ├── refactor_phases.md
│   ├── stress_matrix.md
│   └── stress_test_repos.md
├── examples/
│   ├── basic_python.yaml
│   ├── hardened_readonly.yaml
│   └── staged_native.yaml
├── scripts/
│   ├── check_config.py            # single-config preflight check (schema, signals, venv plan)
│   ├── check_fleet.py             # multi-config validator and venv-plan checker
│   ├── collect_matrix.py          # auto-discovering static inventory & optional Podman probes
│   ├── consolidate_images.py      # local image + Containerfile golden-layer report
│   ├── gen_config.py              # starter config generator (--with-hardening, hints)
│   └── run_fleet.py               # 4-stage fleet runner (matrix -> stage -> check -> run)
├── src/
│   └── forge/
│       ├── __init__.py
│       ├── __main__.py            # calls cli.main() (also wired to `forge` console script)
│       ├── cli.py                 # parses -c, -n, --verify, --keep, --mode {ci,airflow}
│       ├── io.py                  # SessionIO: streaming subprocess + injectable work_dir/log_path
│       ├── config/
│       │   ├── __init__.py
│       │   ├── loader.py          # importlib.resources defaults + YAML/JSON loading & merging
│       │   └── validator.py       # schema, path, hardening, stage, and venv-plan key checks
│       ├── data/
│       │   ├── __init__.py
│       │   ├── base_quay_imgs.json
│       │   ├── env_template.sh
│       │   ├── packages.json
│       │   └── source_recipes.json
│       ├── inspect/
│       │   ├── __init__.py        # exports command_action, detect_project, diagnose, scan_python
│       │   ├── ci_runner.py       # test/CI signals, regression statuses, --verify cmd builder
│       │   ├── detect.py          # build system + Python import scanner
│       │   ├── diagnose.py        # log regexes -> (kind, arg) fixes
│       │   ├── prober.py          # Podman probe/retry loop & build-context staging
│       │   ├── stages.py          # BuildEnv, BuildStage, order_stages, .done/.skipped markers
│       │   └── venv_plan.py       # multi-project /opt/venv ordering & PYTHONPATH guard
│       ├── registry/
│       │   ├── __init__.py
│       │   └── consolidate.py     # podman images -a parsing, intersections, deltas, reports
│       └── write/
│           ├── __init__.py
│           ├── compat_gate.py     # offline vuln/SBOM ingestion, waivers & numpy<2 fallback gate
│           ├── containerfile.py   # Containerfile renderer + fail-closed validate_copy_source
│           ├── hardening.py       # HardeningOptions, PermissionRule, USER/chown/chmod helpers
│           ├── versioning.py      # constraint normalization & compatibility pinning
│           └── targets/
│               ├── __init__.py
│               ├── airflow.py     # Airflow runtime target profile
│               ├── base.py        # TargetSpec dataclass
│               └── ci.py          # GitHub Actions / CI target profile
└── tests/
    ├── test_build_stages.py
    ├── test_ci_runner.py
    ├── test_collect_matrix.py
    ├── test_compat_gate.py
    ├── test_config_validator.py
    ├── test_consolidate.py
    ├── test_detect.py
    ├── test_diagnose.py
    ├── test_fleet_runner.py
    ├── test_io.py
    ├── test_maturity_scripts.py
    ├── test_multi_project_venv.py
    ├── test_onboarding_scripts.py
    ├── test_parity_a.py
    └── test_write.py
