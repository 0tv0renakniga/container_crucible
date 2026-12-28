#!/usr/bin/env python3
"""Run forge across a directory of cloned repos using isolated per-repo work directories.

Orchestrates four stages without adding a ``--batch`` flag to ``forge``:
1. Static matrix export (reusing ``scripts/collect_matrix.py``).
2. Per-repo starter config staging under ``<work-root>/<repo>/config.yaml``.
3. Preflight validation (reusing ``scripts/check_fleet.py``).
4. Bounded sequential or low-concurrency ``forge`` runs (or ``--dry-run``) with
   a TSV or JSON summary written to disk.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import importlib.util
import json
import logging
import shlex
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import yaml

logger = logging.getLogger("forge.scripts.run_fleet")

_SCRIPTS_DIR = Path(__file__).resolve().parent
_DATA_DIR = (_SCRIPTS_DIR.parent / "src" / "forge" / "data").resolve()


def _configure_stderr_logging() -> None:
    forge_logger = logging.getLogger("forge")
    if not forge_logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
        forge_logger.addHandler(handler)
        forge_logger.setLevel(logging.WARNING)
    if not logger.handlers:
        logger.setLevel(logging.INFO)


def _load_sibling(name: str):
    path = _SCRIPTS_DIR / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"forge_script_{name}", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load sibling script: {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _guard_not_data_dir(path: Path) -> Path:
    resolved = path.resolve()
    if resolved == _DATA_DIR or _DATA_DIR in resolved.parents:
        logger.error(
            "boundary=run_fleet event=data_dir_guardrail path=%s "
            'hint="Choose --work-root/--output/--summary outside src/forge/data/"',
            resolved,
        )
        raise ValueError(f"Refusing to write inside bundled data directory: {resolved}")
    return resolved


def _default_runner(cmd: list[str], cwd: Path) -> tuple[int, str]:
    try:
        proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=False)
    except OSError as exc:
        return 127, str(exc)
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def _format_tsv(rows: Sequence[dict[str, Any]]) -> str:
    cols = ("repo", "sha", "detect_label", "preflight", "run_status", "returncode", "work_dir", "notes")
    lines = ["\t".join(cols)]
    for r in rows:
        vals = [str(r.get(c, "")).replace("\t", " ").replace("\n", " ") for c in cols]
        lines.append("\t".join(vals))
    return "\n".join(lines) + "\n"


def run_fleet(
    *,
    repo_root: Path,
    work_root: Path,
    repos: Sequence[str] | None = None,
    matrix_output: Path | None = None,
    summary_output: Path | None = None,
    summary_format: str = "tsv",
    with_hardening: bool = False,
    base_image: str | None = None,
    max_loops: int = 3,
    verify: bool = False,
    keep: bool = False,
    mode: str | None = None,
    jobs: int = 1,
    dry_run: bool = False,
    runner: Callable[[list[str], Path], tuple[int, str]] | None = None,
) -> tuple[int, list[dict[str, Any]]]:
    """Execute the 4-stage fleet workflow and return ``(exit_code, summary_rows)``."""
    repo_root = Path(repo_root).resolve()
    work_root = _guard_not_data_dir(work_root)
    matrix_path = (
        _guard_not_data_dir(matrix_output)
        if matrix_output is not None
        else _guard_not_data_dir(work_root / "matrix.md")
    )
    out_path = (
        _guard_not_data_dir(summary_output)
        if summary_output is not None
        else _guard_not_data_dir(
            work_root / ("fleet_summary.json" if summary_format == "json" else "fleet_summary.tsv")
        )
    )
    logger.info(
        "boundary=run_fleet event=paths_resolved repo_root=%s work_root=%s matrix_path=%s "
        "summary_path=%s dry_run=%s jobs=%d",
        repo_root,
        work_root,
        matrix_path,
        out_path,
        dry_run,
        max(1, jobs),
    )

    collect_mod = _load_sibling("collect_matrix")
    gen_mod = _load_sibling("gen_config")
    fleet_mod = _load_sibling("check_fleet")

    discovered = collect_mod.discover_repos(repo_root)
    if repo_root.is_dir():
        non_git = sorted(
            entry.name
            for entry in repo_root.iterdir()
            if entry.is_dir() and not (entry / ".git").exists()
        )
        if non_git:
            logger.warning(
                "boundary=run_fleet event=repos_skipped_no_git count=%d skipped=%s "
                'hint="Ensure each repo contains a .git directory or pass --repos explicitly"',
                len(non_git),
                ",".join(non_git),
            )

    if repos:
        names = list(repos)
        filtered_out = sorted(set(discovered) - set(names))
        if filtered_out:
            logger.info(
                "boundary=run_fleet event=repos_filtered requested=%d skipped=%s",
                len(names),
                ",".join(filtered_out),
            )
    else:
        names = discovered

    logger.info(
        "boundary=run_fleet event=repos_selected count=%d repos=%s",
        len(names),
        ",".join(names) if names else "none",
    )
    if not names:
        logger.error(
            "boundary=run_fleet event=no_repos_found repo_root=%s "
            'hint="Pass --repo-root pointing to a directory of git clones or specify --repos"',
            repo_root,
        )
        return 1, []

    work_root.mkdir(parents=True, exist_ok=True)
    exec_fn = runner if runner is not None else _default_runner

    # Stage 1: Static matrix export
    matrix_rows = [collect_mod.collect_repo_row(repo_root / name) for name in names]
    matrix_path.parent.mkdir(parents=True, exist_ok=True)
    if matrix_path.suffix.lower() == ".json":
        matrix_path.write_text(json.dumps(matrix_rows, indent=2) + "\n", encoding="utf-8")
    else:
        matrix_path.write_text(collect_mod.render_markdown(matrix_rows), encoding="utf-8")
    if not matrix_path.is_file():
        logger.error(
            "boundary=run_fleet event=missing_artifact artifact=%s "
            'hint="Verify filesystem permissions under work_root"',
            matrix_path,
        )
    else:
        logger.info(
            "boundary=run_fleet event=matrix_written path=%s rows=%d",
            matrix_path,
            len(matrix_rows),
        )

    # Stage 2 & 3: Per-repo config staging + preflight validation
    staged: list[tuple[dict[str, Any], Path, Path, dict[str, Any]]] = []
    for mrow in matrix_rows:
        name = mrow["repo"]
        repo_path = repo_root / name
        r_work = work_root / name
        r_work.mkdir(parents=True, exist_ok=True)
        cfg_path = r_work / "config.yaml"

        if not repo_path.is_dir():
            logger.warning(
                "boundary=run_fleet event=repo_missing repo=%s path=%s "
                'hint="Check --repos spelling and --repo-root path"',
                name,
                repo_path,
            )
            staged.append(
                (mrow, r_work, cfg_path, {"ok": False, "errors": [f"Missing repo dir: {repo_path}"], "warnings": []})
            )
            continue

        cfg, hints = gen_mod.build_starter_config(
            repo_path,
            with_hardening=with_hardening,
            base_image=base_image,
            max_loops=max_loops,
        )
        expected_repo = str(repo_path.resolve())
        actual_repo = str(cfg.get("repo_name", ""))
        if not Path(actual_repo).is_absolute() or str(Path(actual_repo).resolve()) != expected_repo:
            logger.warning(
                "boundary=run_fleet event=canonical_repo_name_mismatch repo=%s configured=%s expected=%s "
                'hint="Regenerate config with scripts/gen_config.py so repo_name is canonical and absolute"',
                name,
                actual_repo,
                expected_repo,
            )
        body = yaml.safe_dump(cfg, sort_keys=False, width=1000)
        cfg_text = (body + "\n" + "\n".join(hints) + "\n") if hints else body
        cfg_path.write_text(cfg_text, encoding="utf-8")

        check_res = fleet_mod.check_config_path(cfg_path, check_repo_exists=True)
        for warn in check_res.get("warnings", ()):
            logger.warning(
                "boundary=run_fleet event=preflight_warning repo=%s config=%s warning=%s",
                name,
                cfg_path,
                warn,
            )
        if not check_res["ok"]:
            logger.warning(
                "boundary=run_fleet event=preflight_failed repo=%s config=%s errors=%s "
                'hint="Run scripts/check_config.py on the staged config to inspect failures"',
                name,
                cfg_path,
                "; ".join(check_res["errors"]),
            )
        staged.append((mrow, r_work, cfg_path, check_res))

    # Stage 4: Bounded sequential or low-concurrency forge execution
    def _execute_one(item: tuple[dict[str, Any], Path, Path, dict[str, Any]]) -> dict[str, Any]:
        mrow, r_work, cfg_path, check_res = item
        det = mrow.get("detect") or {}
        row: dict[str, Any] = {
            "repo": mrow["repo"],
            "sha": mrow.get("sha", "unknown"),
            "detect_label": det.get("label", "-"),
            "preflight": "pass" if check_res["ok"] else "fail",
            "run_status": "skipped",
            "returncode": "",
            "work_dir": str(r_work),
            "notes": "",
        }
        if not check_res["ok"]:
            row["notes"] = "; ".join(check_res["errors"])
            return row

        cmd = [sys.executable, "-m", "forge", "-c", str(cfg_path), "-n", str(max_loops)]
        if verify:
            cmd.append("--verify")
        if keep:
            cmd.append("--keep")
        if mode:
            cmd.extend(["--mode", mode])
        cmd_str = " ".join(shlex.quote(part) for part in cmd)

        if dry_run:
            row["run_status"] = "dry-run"
            logger.info(
                "boundary=run_fleet event=dry_run_command repo=%s cwd=%s cmd=%s",
                mrow["repo"],
                r_work,
                cmd_str,
            )
            return row

        rc, out = exec_fn(cmd, r_work)
        row["returncode"] = rc
        row["run_status"] = "pass" if rc == 0 else "fail"
        if rc != 0:
            last_line = out.splitlines()[-1][:200] if out else ""
            if out:
                row["notes"] = last_line
            logger.error(
                "boundary=run_fleet event=forge_exit_nonzero repo=%s rc=%d work_dir=%s last_line=%r "
                'hint="Inspect forge.log inside work_dir and re-run with --keep to debug"',
                mrow["repo"],
                rc,
                r_work,
                last_line,
            )
        elif not (r_work / "Containerfile").is_file():
            logger.warning(
                "boundary=run_fleet event=missing_artifact repo=%s artifact=%s work_dir=%s "
                'hint="Expected forge to emit Containerfile in work_dir; check forge.log for skipped writes"',
                mrow["repo"],
                r_work / "Containerfile",
                r_work,
            )
        return row

    max_workers = max(1, jobs)
    if max_workers == 1 or len(staged) <= 1:
        summary_rows = [_execute_one(item) for item in staged]
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
            summary_rows = list(pool.map(_execute_one, staged))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    if summary_format == "json":
        out_path.write_text(json.dumps(summary_rows, indent=2) + "\n", encoding="utf-8")
    else:
        out_path.write_text(_format_tsv(summary_rows), encoding="utf-8")

    ok = all(r["preflight"] == "pass" and r["run_status"] in ("pass", "dry-run") for r in summary_rows)
    logger.info(
        "boundary=run_fleet event=summary_written path=%s format=%s total=%d passed=%d "
        "failed=%d dry_run=%d skipped=%d",
        out_path,
        summary_format,
        len(summary_rows),
        sum(1 for r in summary_rows if r["run_status"] == "pass"),
        sum(1 for r in summary_rows if r["run_status"] == "fail"),
        sum(1 for r in summary_rows if r["run_status"] == "dry-run"),
        sum(1 for r in summary_rows if r["run_status"] == "skipped"),
    )
    return (0 if ok else 1), summary_rows


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo-root", type=Path, default=Path("test_repo_clones"))
    ap.add_argument("--work-root", type=Path, required=True, help="root dir for isolated per-repo workdirs")
    ap.add_argument("--repos", nargs="*", default=None, help="subset of repo directory names")
    ap.add_argument("--output", type=Path, default=None, help="optional matrix output path (default <work-root>/matrix.md)")
    ap.add_argument("--summary", type=Path, default=None, help="optional summary output path")
    ap.add_argument("--summary-format", choices=("tsv", "json"), default="tsv")
    ap.add_argument("--with-hardening", action="store_true")
    ap.add_argument("--base-image", default=None)
    ap.add_argument("--max-loops", type=int, default=3)
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--mode", choices=("ci", "airflow"), default=None)
    ap.add_argument("--jobs", type=int, default=1, help="max concurrent forge runs (default: 1)")
    ap.add_argument("--dry-run", action="store_true", help="stage configs and validate without running forge")
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    _configure_stderr_logging()
    args = build_parser().parse_args(argv)
    if args.max_loops < 1:
        logger.error(
            "boundary=run_fleet event=invalid_arg arg=--max-loops value=%s "
            'hint="Pass an integer >= 1"',
            args.max_loops,
        )
        print("--max-loops must be >= 1", file=sys.stderr)
        return 1
    if args.jobs < 1:
        logger.error(
            "boundary=run_fleet event=invalid_arg arg=--jobs value=%s "
            'hint="Pass an integer >= 1"',
            args.jobs,
        )
        print("--jobs must be >= 1", file=sys.stderr)
        return 1

    try:
        rc, rows = run_fleet(
            repo_root=args.repo_root,
            work_root=args.work_root,
            repos=args.repos,
            matrix_output=args.output,
            summary_output=args.summary,
            summary_format=args.summary_format,
            with_hardening=args.with_hardening,
            base_image=args.base_image,
            max_loops=args.max_loops,
            verify=args.verify,
            keep=args.keep,
            mode=args.mode,
            jobs=args.jobs,
            dry_run=args.dry_run,
        )
    except (OSError, ValueError) as exc:
        logger.error("boundary=run_fleet event=fatal_error error=%s", exc)
        print(str(exc), file=sys.stderr)
        return 1

    if not rows:
        print(f"No git repositories found under {args.repo_root}", file=sys.stderr)
        return 1
    print(_format_tsv(rows), end="")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
