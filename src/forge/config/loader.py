from __future__ import annotations

import copy
import json
from collections.abc import Mapping
from importlib.resources import files
from pathlib import Path
from typing import Any

import yaml

_DATA_PKG = "forge.data"


def _read_text(filename: str) -> str:
    return files(_DATA_PKG).joinpath(filename).read_text(encoding="utf-8")


def load_packages_data() -> dict[str, Any]:
    """Load bundled package lookup tables as a fresh dictionary."""
    data = json.loads(_read_text("packages.json"))
    if not isinstance(data, dict):
        raise TypeError("Bundled packages.json must contain a JSON object.")
    return copy.deepcopy(data)


def load_source_recipes() -> dict[str, dict[str, str]]:
    """Load bundled source-build fallback recipes as a fresh dictionary."""
    data = json.loads(_read_text("source_recipes.json"))
    if not isinstance(data, dict):
        raise TypeError("Bundled source_recipes.json must contain a JSON object.")
    return copy.deepcopy(data)


def load_env_template() -> str:
    """Load the bundled shell environment template."""
    return _read_text("env_template.sh")


def load_base_images() -> dict[str, Any]:
    """Load bundled base-image metadata as a fresh dictionary."""
    data = json.loads(_read_text("base_quay_imgs.json"))
    if not isinstance(data, dict):
        raise TypeError("Bundled base_quay_imgs.json must contain a JSON object.")
    return copy.deepcopy(data)


def default_enable_crb() -> str:
    """Return the default CRB-enable shell snippet from bundled metadata."""
    base_data = load_base_images()
    default_base = base_data.get("default_base", "")
    for entry in base_data.get("images", []):
        if isinstance(entry, dict) and entry.get("image") == default_base:
            snippet = entry.get("enable_crb")
            if isinstance(snippet, str) and snippet:
                return snippet
    return ""


def default_config() -> dict[str, Any]:
    """Construct fresh default configuration values from bundled package data."""
    pkgs = load_packages_data()
    base_data = load_base_images()
    return {
        "base_image": base_data["default_base"],
        "image_name": "rhel8-auto-probe",
        "max_loops": 10,
        "enable_ubi_crb": True,
        "probe_commands": [],
        "packages": list(pkgs["baseline"]),
        "pip_packages": [],
        "python_path": [],
        "source_builds": [],
        "env": {},
    }


def load_config_file(config_path: Path) -> dict[str, Any]:
    """Load a user YAML or JSON config file without mutating bundled data."""
    path = Path(config_path)
    if not path.is_file():
        raise FileNotFoundError(f"Config file not found: {path}")
    raw = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        parsed = json.loads(raw) if raw.strip() else {}
    else:
        parsed = yaml.safe_load(raw)
    if parsed is None:
        return {}
    if not isinstance(parsed, dict):
        raise TypeError(f"Config root must be a mapping in {path}, got {type(parsed).__name__}.")
    return copy.deepcopy(parsed)


def _merge_mapping(base: dict[str, Any], incoming: Mapping[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, value in incoming.items():
        if key == "env" and isinstance(value, Mapping) and isinstance(merged.get("env"), dict):
            merged["env"].update(copy.deepcopy(dict(value)))
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def load_config(
    config_path: Path | None = None,
    overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Load bundled defaults, merge optional user YAML/JSON, and apply overrides."""
    cfg = default_config()
    if config_path is not None:
        cfg = _merge_mapping(cfg, load_config_file(config_path))
    if overrides:
        filtered = {k: v for k, v in overrides.items() if v is not None}
        cfg = _merge_mapping(cfg, filtered)
    return cfg
