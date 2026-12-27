#!/usr/bin/env python3
"""Validate one or more forge configs and optional multi-project VenvInstallPlans."""
from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml

from forge.config.loader import load_config_file
from forge.config.validator import validate_config
from forge.inspect.venv_plan import LocalPythonProject, build_venv_install_plan

_CONFIG_SUFFIXES = frozenset({".yaml", ".yml", ".json"})


def _discover_configs(targets: Sequence[Path]) -> list[Path]:
    found: list[Path] = []
    seen: set[Path] = set()
    for target in targets:
        if target.is_dir():
            candidates = sorted(
                p
                for p in target.rglob("*")
                if p.is_file()
                and p.suffix.lower() in _CONFIG_SUFFIXES
                and not any(part.startswith(".") for part in p.relative_to(target).parts)
            )
        else:
            candidates = [target]
        for cand in candidates:
            key = cand.resolve()
            if key not in seen:
                seen.add(key)
                found.append(cand)
    return found


def check_config_path(cfg_path: Path, *, check_repo_exists: bool = True) -> dict[str, Any]:
    """Load, validate, and (when configured) plan multi-project venv installs for one file."""
    errors: list[str] = []
    warnings: list[str] = []
    plan_summary: dict[str, Any] | None = None

    try:
        cfg = load_config_file(cfg_path)
    except (OSError, TypeError, ValueError, yaml.YAMLError, json.JSONDecodeError) as exc:
        return {
            "path": str(cfg_path),
            "ok": False,
            "errors": [str(exc)],
            "warnings": [],
            "venv_plan": None,
        }

    val = validate_config(cfg, base_dir=cfg_path.parent, check_repo_exists=check_repo_exists)
    errors.extend(val.errors)
    warnings.extend(val.warnings)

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
            plan_summary = {
                "ok": plan.ok,
                "ordered": [p.name for p in plan.ordered_projects],
                "commands": list(plan.commands),
            }

    return {
        "path": str(cfg_path),
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "venv_plan": plan_summary,
    }


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("paths", nargs="+", type=Path, help="config file(s) or directories")
    ap.add_argument("--format", choices=("text", "json"), default="text")
    ap.add_argument(
        "--skip-repo-check",
        action="store_true",
        help="validate schema and venv plans without requiring repo_name directories on disk",
    )
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg_paths = _discover_configs(args.paths)
    if not cfg_paths:
        print("No config files found.", file=sys.stderr)
        return 1

    results = [
        check_config_path(p, check_repo_exists=not args.skip_repo_check)
        for p in cfg_paths
    ]
    all_ok = all(r["ok"] for r in results)

    if args.format == "json":
        print(json.dumps({"ok": all_ok, "results": results}, indent=2))
    else:
        for r in results:
            status = "OK" if r["ok"] else "FAIL"
            print(f"[{status}] {r['path']}")
            for w in r["warnings"]:
                print(f"  WARN: {w}")
            for e in r["errors"]:
                print(f"  ERROR: {e}")

    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
