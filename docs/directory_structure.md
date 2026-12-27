container_crucible/
├── pyproject.toml
├── README.md
├── src/
│   └── forge/
│       ├── __init__.py
│       ├── __main__.py            # calls cli.main()
│       ├── cli.py                 # parses --mode {ci,airflow}, --gen-config, --check-config
│       ├── io.py                  # streaming subprocess + injectable log_path
│       ├── config/
│       │   ├── __init__.py
│       │   ├── loader.py          # loads defaults + user YAML/JSON + env + CLI overrides
│       │   ├── wizard.py          # --gen-config interactive YAML creator
│       │   └── validator.py     # --check-config schema, path, and policy checks
│       ├── data/
│       │   ├── base_quay_imgs.json
│       │   ├── packages.json
│       │   ├── source_recipes.json
│       │   └── env_template.sh
│       ├── inspect/
│       │   ├── __init__.py
│       │   ├── detect.py          # build system + Python import scanner
│       │   ├── diagnose.py        # log regexes -> (kind, arg) fixes
│       │   └── prober.py          # podman probe/retry loop
│       ├── write/
│       │   ├── __init__.py
│       │   ├── containerfile.py   # shared Containerfile renderer
│       │   ├── hardening.py       # non-root, dropped caps, read-only guidance
│       │   ├── versioning.py      # pins & compat constraints (e.g., numpy<2)
│       │   └── targets/
│       │       ├── __init__.py
│       │       ├── base.py        # TargetSpec dataclass
│       │       ├── ci.py          # GitHub Actions / CI profile
│       │       └── airflow.py     # Airflow runtime & constraint profile
│       └── registry/
│           ├── __init__.py
│           ├── quay_client.py   # Quay / GHCR API tag & digest queries
│           └── updater.py       # writes/merges updated base_quay_imgs.json to a target path
├── examples/
│   ├── config.yaml
│   ├── github-actions-ci.yml
│   └── airflow_dag.py
└── tests/
    ├── test_detect.py
    ├── test_diagnose.py
    └── test_config_validator.py

