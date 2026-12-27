#!/usr/bin/env python3
"""Collect static detect_project / scan_python summaries for cloned stress-test repos.

Optionally runs isolated Podman probes when ``--with-podman`` is passed, placing
each repository's logs and generated artifacts in its own subdirectory under
``--work-root`` (never polluting the repository root).
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from forge.config.loader import default_config
from forge.inspect.detect import PY2_ONLY, detect_project, scan_python
from forge.inspect.prober import Prober
from forge.io import SessionIO

DEFAULT_REPOS = (
    "LANLGeoMag",
    "IRBEM",
    "aacgmv2",
    "spacepy",
    "RAM-SCB",
    "SHIELDS-PTM",
    "netcdf4-python",
    "cmake_example",
)
_MARKER_NAMES = (
    "configure.ac",
    "configure.in",
    "configure",
    "CMakeLists.txt",
    "meson.build",
    "Makefile",
    "pyproject.toml",
    "requirements.txt",
    "setup.cfg",
    "setup.py",
    "Dockerfile",
    "Dockerfile.RoR",
    "noxfile.py",
    "test",
    "tests",
)


def _git_short_sha(repo: Path) -> str:
    try:
        out = subprocess.check_output(
            ["git", "-C", str(repo), "rev-parse", "--short", "HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
        )
        return out.strip() or "unknown"
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _podman_health() -> tuple[bool, str]:
    if not shutil.which("podman"):
        return False, "podman not found in PATH"
    proc = subprocess.run(
        ["podman", "info", "--format", "{{.Version.Version}}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        reason = (proc.stderr or proc.stdout).strip().splitlines()
        return False, reason[0] if reason else f"podman info exited {proc.returncode}"
    return True, f"podman {proc.stdout.strip()}"


def _run_isolated_probe(repo: Path, work_root: Path, max_loops: int) -> tuple[str, str]:
    work_dir = work_root / repo.name
    work_dir.mkdir(parents=True, exist_ok=True)
    cfg = default_config()
    cfg["repo_name"] = str(repo.resolve())
    cfg["image_name"] = f"forge-matrix-{repo.name.lower()}"
    cfg["max_loops"] = max_loops
    cfg_path = work_dir / "config.yaml"
    log_path = work_dir / "forge.log"
    args = argparse.Namespace(
        config=str(cfg_path),
        max_loops=max_loops,
        verify=False,
        keep=False,
        mode=None,
    )
    with SessionIO(work_dir=work_dir, log_path=log_path, echo=False) as io:
        rc = Prober(cfg, cfg_path, args, work_dir=work_dir, io=io).run()
    return ("pass" if rc == 0 else f"fail (rc={rc})"), str(log_path)


def collect_repo_row(
    repo: Path,
    *,
    with_podman: bool = False,
    podman_status: tuple[bool, str] | None = None,
    work_root: Path | None = None,
    max_loops: int = 3,
) -> dict[str, Any]:
    """Gather static inspection (and optional isolated probe) data for one repo."""
    if not repo.is_dir():
        return {
            "repo": repo.name,
            "sha": "missing",
            "readmes": [],
            "markers": [],
            "detect": None,
            "scan": None,
            "py2_only_hits": [],
            "probe_status": "missing",
            "probe_log": None,
        }

    top_names = sorted(p.name for p in repo.iterdir())
    readmes = [n for n in top_names if n.upper().startswith("README")]
    markers = [n for n in _MARKER_NAMES if n in top_names]
    detect = detect_project(repo)
    scan = scan_python(repo)
    py2_hits = sorted(m for m in scan["third_party"] if m in PY2_ONLY)

    probe_status = "not-run"
    probe_log: str | None = None
    if with_podman:
        ok, detail = podman_status if podman_status is not None else _podman_health()
        if not ok:
            probe_status = f"blocked ({detail})"
        elif work_root is None:
            raise ValueError("work_root is required when running Podman probes.")
        else:
            probe_status, probe_log = _run_isolated_probe(repo, work_root, max_loops)

    return {
        "repo": repo.name,
        "sha": _git_short_sha(repo),
        "readmes": readmes,
        "markers": markers,
        "detect": detect,
        "scan": {
            "files": scan["files"],
            "py2_files": scan["py2_files"],
            "python_path": scan["python_path"],
            "third_party_count": len(scan["third_party"]),
        },
        "py2_only_hits": py2_hits,
        "probe_status": probe_status,
        "probe_log": probe_log,
    }


def render_markdown(rows: Sequence[dict[str, Any]]) -> str:
    lines = [
        "| Repo | SHA | Markers | Detect Label | `python` | Files | Py2 Files | `python_path` | `third_party` | `PY2_ONLY` Hits | Probe Status |",
        "| :--- | :--- | :--- | :--- | :--- | ---: | ---: | :--- | ---: | :--- | :--- |",
    ]
    for r in rows:
        det = r["detect"]
        sc = r["scan"]
        if det is None or sc is None:
            lines.append(
                f"| `{r['repo']}` | `{r['sha']}` | - | - | - | - | - | - | - | - | {r['probe_status']} |"
            )
            continue
        markers = ", ".join(f"`{m}`" for m in r["markers"]) or "-"
        pypath = ", ".join(f"`{p}`" for p in sc["python_path"]) or "-"
        py2_hits = ", ".join(f"`{m}`" for m in r["py2_only_hits"]) or "-"
        lines.append(
            f"| `{r['repo']}` | `{r['sha']}` | {markers} | `{det['label']}` | "
            f"`{det['python']}` | {sc['files']} | {sc['py2_files']} | {pypath} | "
            f"{sc['third_party_count']} | {py2_hits} | {r['probe_status']} |"
        )
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo-root", type=Path, default=Path("test_repo_clones"))
    ap.add_argument("--repos", nargs="*", default=None, help="subset of repo directory names")
    ap.add_argument("--format", choices=("markdown", "json"), default="markdown")
    ap.add_argument("--with-podman", action="store_true", help="run isolated Podman probes")
    ap.add_argument(
        "--work-root",
        type=Path,
        default=None,
        help="directory for isolated per-repo probe artifacts (defaults to tempdir)",
    )
    ap.add_argument("--max-loops", type=int, default=3)
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    names = args.repos if args.repos else list(DEFAULT_REPOS)
    podman_status = _podman_health() if args.with_podman else None

    if args.with_podman and podman_status and podman_status[0] and args.work_root is None:
        with tempfile.TemporaryDirectory(prefix="forge-matrix-") as tmp:
            rows = [
                collect_repo_row(
                    args.repo_root / name,
                    with_podman=True,
                    podman_status=podman_status,
                    work_root=Path(tmp),
                    max_loops=args.max_loops,
                )
                for name in names
            ]
    else:
        rows = [
            collect_repo_row(
                args.repo_root / name,
                with_podman=args.with_podman,
                podman_status=podman_status,
                work_root=args.work_root,
                max_loops=args.max_loops,
            )
            for name in names
        ]

    if args.format == "json":
        print(json.dumps(rows, indent=2))
    else:
        print(render_markdown(rows), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
