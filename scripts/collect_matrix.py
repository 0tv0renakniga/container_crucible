#!/usr/bin/env python3
"""Collect static detect_project / scan_python summaries for repositories under --repo-root.

When ``--repos`` is omitted, immediate subdirectories containing ``.git`` are
auto-discovered in sorted order. Optionally runs isolated Podman probes when
``--with-podman`` is passed, placing each repository's logs and generated
artifacts in its own subdirectory under ``--work-root``.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import tempfile
import tomllib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from forge.config.loader import default_config
from forge.inspect.detect import PY2_ONLY, detect_project, scan_python
from forge.inspect.prober import Prober
from forge.io import SessionIO

_MARKER_NAMES = (
    "configure.ac",
    "configure.in",
    "configure",
    "CMakeLists.txt",
    "meson.build",
    "Makefile",
    "makefile",
    "GNUmakefile",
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
_MAKEFILE_NAMES = ("Makefile", "makefile", "GNUmakefile")
_MAKE_TARGET_RX = re.compile(r"^([^\s:#=]+(?:\s+[^\s:#=]+)*)\s*:(?![=])")
_MAKE_ASSIGN_RX = re.compile(r"^[A-Za-z_][\w.-]*\s*(?::=|\?=|\+=|=)")
_INLINE_COMMENT_RX = re.compile(r"\s+#.*$")


def discover_repos(repo_root: Path) -> list[str]:
    """Return sorted names of immediate subdirectories under ``repo_root`` containing ``.git``."""
    root = Path(repo_root)
    if not root.is_dir():
        return []
    return sorted(
        entry.name
        for entry in root.iterdir()
        if entry.is_dir() and (entry / ".git").exists()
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


def extract_makefile_targets(repo: Path) -> list[str]:
    """Extract top-level Makefile target names without executing ``make``."""
    mk_path = next((repo / name for name in _MAKEFILE_NAMES if (repo / name).is_file()), None)
    if mk_path is None:
        return []
    try:
        text = mk_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []

    targets: list[str] = []
    seen: set[str] = set()
    for raw in text.splitlines():
        if not raw or raw.startswith(("\t", " ", "#")):
            continue
        stripped = raw.strip()
        if not stripped or _MAKE_ASSIGN_RX.match(stripped):
            continue
        match = _MAKE_TARGET_RX.match(stripped)
        if not match:
            continue
        for tok in match.group(1).split():
            if tok.startswith((".", "(")) or "%" in tok or "$" in tok:
                continue
            if tok not in seen:
                seen.add(tok)
                targets.append(tok)
    return targets


def _parse_requirements_file(path: Path) -> list[str]:
    items: list[str] = []
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", "-")):
            continue
        cleaned = _INLINE_COMMENT_RX.sub("", line).strip()
        if cleaned:
            items.append(cleaned)
    return items


def extract_declared_python_deps(repo: Path) -> dict[str, Any]:
    """Read declared Python dependencies without executing ``setup.py``."""
    requirements_files: dict[str, list[str] | str] = {}
    errors: list[str] = []

    for req_path in sorted(p for p in repo.glob("requirements*.txt") if p.is_file()):
        try:
            requirements_files[req_path.name] = _parse_requirements_file(req_path)
        except OSError as exc:
            requirements_files[req_path.name] = "unavailable"
            errors.append(f"{req_path.name}: {exc}")

    pyproject_deps: list[str] | str | None = None
    pyproject_path = repo / "pyproject.toml"
    if pyproject_path.is_file():
        try:
            data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as exc:
            pyproject_deps = "unavailable"
            errors.append(f"pyproject.toml: {exc}")
        else:
            project = data.get("project")
            if isinstance(project, dict) and "dependencies" in project:
                raw_deps = project["dependencies"]
                if isinstance(raw_deps, list) and all(isinstance(d, str) for d in raw_deps):
                    pyproject_deps = list(raw_deps)
                else:
                    pyproject_deps = "unavailable"
                    errors.append("pyproject.toml: [project.dependencies] is not a list of strings")

    return {
        "requirements_files": requirements_files,
        "pyproject_dependencies": pyproject_deps,
        "errors": errors,
    }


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
            "makefile_targets": [],
            "declared_python_deps": {
                "requirements_files": {},
                "pyproject_dependencies": None,
                "errors": [],
            },
            "scan": None,
            "py2_only_hits": [],
            "probe_status": "missing",
            "probe_log": None,
        }

    top_names = sorted(p.name for p in repo.iterdir())
    readmes = [n for n in top_names if n.upper().startswith("README")]
    markers = [n for n in _MARKER_NAMES if n in top_names]
    detect = detect_project(repo)
    makefile_targets = extract_makefile_targets(repo)
    declared_deps = extract_declared_python_deps(repo)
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
        "makefile_targets": makefile_targets,
        "declared_python_deps": declared_deps,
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


def _md_cell(value: str) -> str:
    return value.replace("|", r"\|").replace("\n", " ")


def _format_declared_deps_cell(declared: dict[str, Any]) -> str:
    parts: list[str] = []
    for fname, vals in declared.get("requirements_files", {}).items():
        if vals == "unavailable":
            parts.append(f"`{fname}`: unavailable")
        elif vals:
            parts.append(f"`{fname}`: {', '.join(vals)}")
        else:
            parts.append(f"`{fname}`: []")
    pyproject = declared.get("pyproject_dependencies")
    if pyproject == "unavailable":
        parts.append("`pyproject.toml`: unavailable")
    elif isinstance(pyproject, list):
        parts.append(f"`pyproject.toml`: {', '.join(pyproject)}" if pyproject else "`pyproject.toml`: []")
    return _md_cell("; ".join(parts)) if parts else "-"


def render_markdown(rows: Sequence[dict[str, Any]]) -> str:
    lines = [
        "| Repo | SHA | Markers | Detect Label | `python` | `build` | `pkgs` | `pips` | Makefile Targets | Declared Python Deps | Files | Py2 Files | `python_path` | `third_party` | `PY2_ONLY` Hits | Probe Status |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | ---: | ---: | :--- | ---: | :--- | :--- |",
    ]
    for r in rows:
        det = r["detect"]
        sc = r["scan"]
        if det is None or sc is None:
            lines.append(
                f"| `{r['repo']}` | `{r['sha']}` | - | - | - | - | - | - | - | - | - | - | - | - | - | {_md_cell(r['probe_status'])} |"
            )
            continue
        markers = ", ".join(f"`{m}`" for m in r["markers"]) or "-"
        pkgs = ", ".join(f"`{p}`" for p in det["pkgs"]) or "-"
        pips = ", ".join(f"`{p}`" for p in det["pips"]) or "-"
        build = f"`{_md_cell(det['build'])}`"
        mk_targets = ", ".join(f"`{t}`" for t in r["makefile_targets"]) or "-"
        declared = _format_declared_deps_cell(r["declared_python_deps"])
        pypath = ", ".join(f"`{p}`" for p in sc["python_path"]) or "-"
        py2_hits = ", ".join(f"`{m}`" for m in r["py2_only_hits"]) or "-"
        lines.append(
            f"| `{r['repo']}` | `{r['sha']}` | {markers} | `{det['label']}` | "
            f"`{det['python']}` | {build} | {pkgs} | {pips} | {mk_targets} | {declared} | "
            f"{sc['files']} | {sc['py2_files']} | {pypath} | "
            f"{sc['third_party_count']} | {py2_hits} | {_md_cell(r['probe_status'])} |"
        )
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo-root", type=Path, default=Path("test_repo_clones"))
    ap.add_argument(
        "--repos",
        nargs="*",
        default=None,
        help="subset of repo directory names (auto-discovers .git subdirs when omitted)",
    )
    ap.add_argument("--format", choices=("markdown", "json"), default="markdown")
    ap.add_argument(
        "--output",
        type=Path,
        default=None,
        help="write rendered Markdown/JSON to PATH instead of stdout",
    )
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
    names = list(args.repos) if args.repos else discover_repos(args.repo_root)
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

    rendered = json.dumps(rows, indent=2) + "\n" if args.format == "json" else render_markdown(rows)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
