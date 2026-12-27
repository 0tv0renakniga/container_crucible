from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from forge.config.loader import load_packages_data

_KNOWN_KEYS = frozenset(
    {
        "base_image",
        "image_name",
        "repo_name",
        "max_loops",
        "enable_ubi_crb",
        "probe_commands",
        "build_cmd",
        "install_cmd",
        "test_cmd",
        "packages",
        "pip_packages",
        "python",
        "python_version",
        "python_path",
        "source_builds",
        "env",
        "extra_python_projects",
        "pip_constraints",
        "editable",
        "no_build_isolation",
        "run_regression_tests",
        "ci_runner",
    }
)
_VALID_CI_RUNNERS = frozenset({"auto", "gitlab-runner", "gitlab-ci-local"})
_PYVER_RX = re.compile(r"^\d+\.\d+$")


@dataclass
class ValidationResult:
    """Structured result returned by :func:`validate_config`."""

    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_str_list(cfg: dict[str, Any], key: str, result: ValidationResult) -> list[str] | None:
    if key not in cfg or cfg[key] is None:
        return None
    val = cfg[key]
    if not isinstance(val, list):
        result.errors.append(f"'{key}' must be a list of strings, got {type(val).__name__}.")
        return None
    bad = [i for i, item in enumerate(val) if not isinstance(item, str) or not item.strip()]
    if bad:
        result.errors.append(f"'{key}' must contain only non-empty strings (bad indices: {bad}).")
        return None
    return val


def validate_config(
    cfg: Any,
    *,
    base_dir: Path | None = None,
    check_repo_exists: bool = True,
) -> ValidationResult:
    """Validate config schema types, required keys, ``repo_name``, and ``source_builds``."""
    result = ValidationResult()
    if not isinstance(cfg, dict):
        result.errors.append(f"Config must be a mapping, got {type(cfg).__name__}.")
        return result

    for key in cfg:
        if key not in _KNOWN_KEYS:
            result.warnings.append(f"Unknown config key: '{key}'.")

    # Required: repo_name
    repo_name = cfg.get("repo_name")
    if not isinstance(repo_name, str) or not repo_name.strip():
        result.errors.append("'repo_name' is required and must be a non-empty string.")
    elif check_repo_exists:
        repo_path = Path(repo_name)
        if not repo_path.is_absolute() and base_dir is not None:
            repo_path = Path(base_dir) / repo_path
        if not repo_path.is_dir():
            result.errors.append(f"'repo_name' directory not found: {repo_path}")

    # Optional non-empty strings
    for key in ("base_image", "image_name"):
        if key in cfg and cfg[key] is not None:
            val = cfg[key]
            if not isinstance(val, str) or not val.strip():
                result.errors.append(f"'{key}' must be a non-empty string.")
    base_image = cfg.get("base_image")
    if isinstance(base_image, str) and base_image.strip().endswith(":latest"):
        result.warnings.append(
            f"'base_image' uses floating ':latest' tag ('{base_image}'); consider pinning."
        )

    # Optional nullable command strings
    for key in ("build_cmd", "install_cmd", "test_cmd"):
        if key in cfg and cfg[key] is not None and not isinstance(cfg[key], str):
            result.errors.append(f"'{key}' must be a string or null.")

    # Optional strict int
    if "max_loops" in cfg and cfg["max_loops"] is not None:
        ml = cfg["max_loops"]
        if not _is_strict_int(ml) or ml < 1:
            result.errors.append("'max_loops' must be an integer >= 1.")

    # Optional booleans
    for key in ("enable_ubi_crb", "python", "editable", "no_build_isolation", "run_regression_tests"):
        if key in cfg and cfg[key] is not None and not isinstance(cfg[key], bool):
            result.errors.append(f"'{key}' must be a boolean.")

    # Optional python_version
    if "python_version" in cfg and cfg["python_version"] is not None:
        pv = cfg["python_version"]
        if not isinstance(pv, str) or not pv.strip():
            result.errors.append("'python_version' must be a non-empty string (e.g. '3.11').")
        elif not _PYVER_RX.match(pv.strip()):
            result.warnings.append(
                f"'python_version' '{pv}' does not match expected 'MAJOR.MINOR' format."
            )

    # Optional string lists
    pkgs = _check_str_list(cfg, "packages", result)
    _check_str_list(cfg, "pip_packages", result)
    _check_str_list(cfg, "probe_commands", result)
    _check_str_list(cfg, "python_path", result)
    _check_str_list(cfg, "pip_constraints", result)

    # Optional ci_runner selector
    if "ci_runner" in cfg and cfg["ci_runner"] is not None:
        cr = cfg["ci_runner"]
        if not isinstance(cr, str) or cr not in _VALID_CI_RUNNERS:
            result.errors.append(
                f"'ci_runner' must be one of {sorted(_VALID_CI_RUNNERS)}, got {cr!r}."
            )

    # Optional extra_python_projects list of {name, path, ...}
    if "extra_python_projects" in cfg and cfg["extra_python_projects"] is not None:
        extras = cfg["extra_python_projects"]
        if not isinstance(extras, list):
            result.errors.append(
                f"'extra_python_projects' must be a list, got {type(extras).__name__}."
            )
        else:
            for idx, entry in enumerate(extras):
                if not isinstance(entry, dict):
                    result.errors.append(
                        f"'extra_python_projects[{idx}]' must be a mapping with 'name' and 'path'."
                    )
                    continue
                for req_field in ("name", "path"):
                    val = entry.get(req_field)
                    if not isinstance(val, str) or not val.strip():
                        result.errors.append(
                            f"'extra_python_projects[{idx}].{req_field}' must be a non-empty string."
                        )

    if pkgs is not None:
        blocked = set(load_packages_data().get("blocked", ()))
        flagged = [p for p in pkgs if p in blocked]
        if flagged:
            result.warnings.append(
                f"'packages' contains blocked package(s) that forge skips: {', '.join(flagged)}."
            )

    # Optional env mapping
    if "env" in cfg and cfg["env"] is not None:
        env = cfg["env"]
        if not isinstance(env, dict):
            result.errors.append(f"'env' must be a mapping, got {type(env).__name__}.")
        else:
            for k, v in env.items():
                if not isinstance(k, str) or not k.strip():
                    result.errors.append(f"'env' keys must be non-empty strings (got {k!r}).")
                elif not isinstance(v, (str, int, float, bool)):
                    result.errors.append(
                        f"'env.{k}' must be a scalar value, got {type(v).__name__}."
                    )

    # Optional source_builds list of {name, script}
    if "source_builds" in cfg and cfg["source_builds"] is not None:
        sbs = cfg["source_builds"]
        if not isinstance(sbs, list):
            result.errors.append(f"'source_builds' must be a list, got {type(sbs).__name__}.")
        else:
            seen_names: set[str] = set()
            for idx, entry in enumerate(sbs):
                if not isinstance(entry, dict):
                    result.errors.append(
                        f"'source_builds[{idx}]' must be a mapping with 'name' and 'script'."
                    )
                    continue
                name = entry.get("name")
                script = entry.get("script")
                if not isinstance(name, str) or not name.strip():
                    result.errors.append(
                        f"'source_builds[{idx}].name' must be a non-empty string."
                    )
                elif name in seen_names:
                    result.warnings.append(f"Duplicate 'source_builds' entry name: '{name}'.")
                else:
                    seen_names.add(name)
                if not isinstance(script, str) or not script.strip():
                    result.errors.append(
                        f"'source_builds[{idx}].script' must be a non-empty string."
                    )

    return result
