#!/usr/bin/env python3
"""Generate a starter forge config.yaml (or JSON) for a target repository."""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml

from forge.config.loader import load_base_images, load_packages_data
from forge.inspect.ci_runner import detect_test_signals
from forge.inspect.detect import detect_project

_DATA_DIR = (Path(__file__).resolve().parent.parent / "src" / "forge" / "data").resolve()


def _slug_image_name(repo_name: str) -> str:
    slug = re.sub(r"[^a-z0-9._-]+", "-", repo_name.lower()).strip("._-")
    return f"forge-{slug or 'app'}"


def build_starter_config(
    repo: Path,
    *,
    with_hardening: bool = False,
    base_image: str | None = None,
    image_name: str | None = None,
    max_loops: int = 5,
) -> tuple[dict[str, Any], list[str]]:
    """Inspect ``repo`` read-only and return ``(config_dict, yaml_hint_lines)``."""
    repo_path = Path(repo).resolve()
    if not repo_path.is_dir():
        raise FileNotFoundError(f"Repository directory not found: {repo}")

    proj = detect_project(repo_path)
    signals = detect_test_signals(repo_path)
    pkg_data = load_packages_data()
    default_base = base_image or str(load_base_images()["default_base"])

    cfg: dict[str, Any] = {
        "base_image": default_base,
        "image_name": image_name or _slug_image_name(repo_path.name),
        "repo_name": str(repo_path),
        "max_loops": max_loops,
        "enable_ubi_crb": True,
        "build_cmd": proj["build"],
        "packages": list(dict.fromkeys([*pkg_data["baseline"], *proj["pkgs"]])),
    }
    if proj["python"]:
        cfg["python"] = True
        cfg["python_version"] = "3.11"
    if proj["pips"]:
        cfg["pip_packages"] = list(proj["pips"])
    if signals.suggested_cmd:
        cfg["test_cmd"] = signals.suggested_cmd
    if with_hardening:
        cfg["runtime_user"] = {"name": "forgeuser", "uid": 10001, "gid": 10001}
        cfg["permissions"] = [
            {"path": "/app/repo", "mode": "0755", "owner": "10001:10001", "recursive": True}
        ]
        cfg["verify_read_only"] = True

    hints: list[str] = []
    if (repo_path / "Config.pl").is_file():
        hints += [
            "# Hint: Config.pl detected — add a submodule_builds stage before the main build:",
            "# submodule_builds:",
            "#   - name: configure-repo",
            "#     cwd: /app/repo",
            "#     script: ./Config.pl -install -compiler=gfortran",
        ]
    elif proj["label"] == "make":
        hints += [
            "# Hint: non-Autotools Makefile detected — customize build_cmd or add submodule_builds if needed:",
            "# submodule_builds:",
            "#   - name: prep-submodules",
            "#     cwd: /app/repo",
            "#     script: echo 'replace with pre-build generator command'",
        ]
    return cfg, hints


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", required=True, type=Path, help="path to target repository")
    ap.add_argument("--output", type=Path, default=None, help="write config to PATH (default stdout)")
    ap.add_argument("--format", choices=("yaml", "json"), default=None)
    ap.add_argument(
        "--with-hardening",
        action="store_true",
        help="include runtime_user, permissions, and verify_read_only: true",
    )
    ap.add_argument("--base-image", default=None, help="override default base image")
    ap.add_argument("--image-name", default=None, help="override generated image name")
    ap.add_argument("--max-loops", type=int, default=5)
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.max_loops < 1:
        print("--max-loops must be >= 1", file=sys.stderr)
        return 1

    fmt = args.format
    if fmt is None:
        fmt = "json" if (args.output is not None and args.output.suffix.lower() == ".json") else "yaml"

    try:
        cfg, hints = build_starter_config(
            args.repo,
            with_hardening=args.with_hardening,
            base_image=args.base_image,
            image_name=args.image_name,
            max_loops=args.max_loops,
        )
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if fmt == "json":
        rendered = json.dumps(cfg, indent=2) + "\n"
    else:
        body = yaml.safe_dump(cfg, sort_keys=False, width=1000)
        rendered = (body + "\n" + "\n".join(hints) + "\n") if hints else body

    if args.output is not None:
        out = args.output.resolve()
        if out == _DATA_DIR or _DATA_DIR in out.parents:
            print(f"Refusing to write inside bundled data directory: {out}", file=sys.stderr)
            return 1
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
