#!/usr/bin/env python3
"""Consolidate local Podman images and generated Containerfiles into a golden-layer report."""
from __future__ import annotations

import argparse
import glob
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from forge.registry import (
    LocalImage,
    consolidate_manifests,
    inventory_local_images,
    load_manifest_from_containerfile,
    parse_podman_images,
    write_consolidation_report,
)


def _expand_containerfiles(patterns: Sequence[str]) -> list[Path]:
    resolved: list[Path] = []
    seen: set[Path] = set()
    for pat in patterns:
        matches = sorted(glob.glob(pat, recursive=True))
        if matches:
            candidates = [Path(m) for m in matches]
        else:
            candidates = [Path(pat)]
        for cand in candidates:
            if cand.is_file():
                key = cand.resolve()
                if key not in seen:
                    seen.add(key)
                    resolved.append(cand)
    return resolved


def _load_images(images_json: Path | None) -> list[LocalImage]:
    if images_json is None:
        return inventory_local_images(localhost_only=True)
    raw = images_json.read_text(encoding="utf-8")
    return parse_podman_images(raw, localhost_only=True)


def _images_section_md(images: Sequence[LocalImage]) -> str:
    if not images:
        return ""
    lines = [
        "",
        "## Local Images (`localhost/`)",
        "",
        "| Reference | Image ID | Size |",
        "| :--- | :--- | :--- |",
    ]
    for img in images:
        lines.append(f"| `{img.full_ref}` | `{img.image_id or '-'}` | `{img.size or '-'}` |")
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--images-json",
        type=Path,
        default=None,
        help="optional podman images output fixture (JSON or table); queries podman when omitted",
    )
    ap.add_argument(
        "--containerfiles",
        nargs="*",
        default=(),
        help="Containerfile paths or glob patterns to consolidate",
    )
    ap.add_argument("--format", choices=("markdown", "json"), default="markdown")
    ap.add_argument(
        "--output",
        type=Path,
        default=None,
        help="write report to PATH (refuses paths inside src/forge/data/)",
    )
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        images = _load_images(args.images_json)
    except (OSError, TypeError, ValueError) as exc:
        print(f"Failed to load images inventory: {exc}", file=sys.stderr)
        return 1

    cf_paths = _expand_containerfiles(args.containerfiles)
    manifests = []
    for cf_path in cf_paths:
        try:
            manifests.append(load_manifest_from_containerfile(cf_path))
        except OSError as exc:
            print(f"Failed to read Containerfile {cf_path}: {exc}", file=sys.stderr)
            return 1

    report = consolidate_manifests(manifests)

    if args.output is not None:
        try:
            write_consolidation_report(report, args.output, fmt=args.format)
        except (OSError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        return 0

    if args.format == "json":
        payload = report.to_dict()
        payload["local_images"] = [
            {
                "repository": img.repository,
                "tag": img.tag,
                "full_ref": img.full_ref,
                "image_id": img.image_id,
                "size": img.size,
                "created": img.created,
            }
            for img in images
        ]
        print(json.dumps(payload, indent=2))
    else:
        print(report.render_markdown() + _images_section_md(images), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
