#!/usr/bin/env python3
"""Preflight check a single forge config: schema, test signals, and venv plan."""
from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml

from forge.config.loader import load_config_file
from forge.config.validator import validate_config
from forge.inspect.ci_runner import detect_test_signals
from forge.inspect.venv_plan import LocalPythonProject, build_venv_install_plan


def inspect_config(cfg_path: Path, *, check_repo_exists: bool = True) -> dict[str, Any]:
    """Load, validate, detect test/CI signals, and plan multi-project venv installs."""
    errors: list[str] = []
    warnings: list[str] = []
    signals_info: dict[str, Any] | None = None
    plan_info: dict[str, Any] | None = None

    try:
        cfg = load_config_file(cfg_path)
    except (OSError, TypeError, ValueError, yaml.YAMLError, json.JSONDecodeError) as exc:
        return {
            "path": str(cfg_path),
            "ok": False,
            "errors": [str(exc)],
            "warnings": [],
            "signals": None,
            "venv_plan": None,
        }

    val = validate_config(cfg, base_dir=cfg_path.parent, check_repo_exists=check_repo_exists)
    errors.extend(val.errors)
    warnings.extend(val.warnings)

    repo_name = cfg.get("repo_name")
    if isinstance(repo_name, str) and repo_name.strip():
        repo_path = Path(repo_name)
        if not repo_path.is_absolute():
            repo_path = cfg_path.parent / repo_path
        if repo_path.is_dir():
            sig = detect_test_signals(repo_path)
            signals_info = {
                "has_gitlab_ci": sig.has_gitlab_ci,
                "has_github_workflows": sig.has_github_workflows,
                "test_dirs": sig.test_dirs,
                "makefile_test_targets": sig.makefile_test_targets,
                "suggested_cmd": sig.suggested_cmd,
            }

    raw_extras = cfg.get("extra_python_projects")
    if isinstance(raw_extras, list) and raw_extras and not any(
        "extra_python_projects" in e for e in val.errors
    ):
        try:
            projects = [LocalPythonProject.from_mapping(item) for item in raw_extras]
            plan = build_venv_install_plan(
                projects,
                constraints=list(cfg.get("pip_constraints") or ()),
                preinstalled_packages=list(cfg.get("pip_packages") or ()),
            )
        except (TypeError, ValueError) as exc:
            errors.append(f"venv_plan: {exc}")
        else:
            warnings.extend(plan.warnings)
            for conflict in plan.conflicts:
                msg = f"{conflict.package}: {conflict.reason}"
                if conflict.severity == "error":
                    errors.append(msg)
                else:
                    warnings.append(msg)
            plan_info = {
                "ok": plan.ok,
                "ordered": [p.name for p in plan.ordered_projects],
                "commands": list(plan.commands),
            }

    return {
        "path": str(cfg_path),
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "signals": signals_info,
        "venv_plan": plan_info,
    }


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("config", type=Path, help="path to YAML or JSON forge config file")
    ap.add_argument("--format", choices=("text", "json"), default="text")
    ap.add_argument(
        "--skip-repo-check",
        action="store_true",
        help="validate schema and venv plans without requiring repo_name on disk",
    )
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result = inspect_config(args.config, check_repo_exists=not args.skip_repo_check)

    if args.format == "json":
        print(json.dumps(result, indent=2))
    else:
        status = "OK" if result["ok"] else "FAIL"
        print(f"[{status}] {result['path']}")
        if result["signals"] is not None:
            sig = result["signals"]
            print(
                f"  SIGNALS: test_dirs={sig['test_dirs'] or 'none'} "
                f"gitlab_ci={sig['has_gitlab_ci']} suggested_cmd={sig['suggested_cmd'] or 'none'}"
            )
        if result["venv_plan"] is not None:
            vp = result["venv_plan"]
            print(f"  VENV_PLAN: ordered={vp['ordered']} ok={vp['ok']}")
        for w in result["warnings"]:
            print(f"  WARN: {w}")
        for e in result["errors"]:
            print(f"  ERROR: {e}")

    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
