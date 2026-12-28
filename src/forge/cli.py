"""
forge - discover the dependencies a git project needs to build on a
RHEL 8 (UBI 8) image, then emit a reproducible Containerfile.

How it works
------------
1. Starts ONE long-lived container from the base image (no image rebuild per loop).
2. Copies the repo in, runs probe commands + build command, STREAMING output live.
3. On failure, parses the log, maps the error to a package (static tables first,
   then `dnf provides` for headers / libs / commands / pkg-config / cmake modules,
   then pip for Python modules), installs it inside the SAME container, retries.
4. When the build passes, writes Containerfile + updates config.yaml.
   Optional --verify does a clean `podman build` + `podman run` of the result.

Works for: autotools, CMake, Meson, plain Makefile, and Python projects
(pyproject / setup.py / requirements.txt, built in a venv at /opt/venv).
"""
from __future__ import annotations

import argparse
import logging
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path

from forge.config.loader import load_config_file
from forge.config.validator import validate_config
from forge.inspect.prober import LOG_FILE, Prober
from forge.io import SessionIO

logger = logging.getLogger(__name__)


def _configure_stderr_logging() -> None:
    forge_logger = logging.getLogger("forge")
    if not forge_logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
        forge_logger.addHandler(handler)
        forge_logger.setLevel(logging.WARNING)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawTextHelpFormatter,
    )
    ap.add_argument("-c", "--config", default="config.yaml")
    ap.add_argument("-n", "--max-loops", type=int, default=0, help="override max_loops")
    ap.add_argument("--verify", action="store_true", help="clean podman build+run at the end")
    ap.add_argument("--keep", action="store_true", help="keep probe container after success")
    ap.add_argument(
        "--mode",
        choices=("ci", "airflow"),
        default=None,
        help="optional target profile for rendered Containerfile",
    )
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    _configure_stderr_logging()
    args = build_parser().parse_args(argv)

    if not shutil.which("podman"):
        logger.error(
            "boundary=cli event=podman_missing "
            'hint="Install podman or add it to PATH before running forge"'
        )
        print("podman not found in PATH", file=sys.stderr)
        return 1

    cfg_path = Path(args.config).resolve()
    if not cfg_path.exists():
        logger.error(
            "boundary=cli event=config_missing path=%s "
            'hint="Pass -c/--config pointing to an existing config or run scripts/gen_config.py"',
            cfg_path,
        )
        print(f"Missing {cfg_path}", file=sys.stderr)
        return 1

    try:
        cfg = load_config_file(cfg_path)
    except (OSError, TypeError, ValueError) as exc:
        logger.error(
            "boundary=cli event=config_load_failed path=%s error=%s "
            'hint="Verify YAML/JSON syntax and mapping root"',
            cfg_path,
            exc,
        )
        print(str(exc), file=sys.stderr)
        return 1

    validation = validate_config(cfg, base_dir=cfg_path.parent)
    if not validation.ok:
        logger.error(
            "boundary=cli event=config_validation_failed path=%s error_count=%d "
            'hint="Run scripts/check_config.py on the config to inspect all failures"',
            cfg_path,
            len(validation.errors),
        )
        for err in validation.errors:
            print(err, file=sys.stderr)
        return 1

    repo_name = Path(cfg["repo_name"])
    if not repo_name.is_absolute():
        resolved_repo = (cfg_path.parent / repo_name).resolve()
        logger.warning(
            "boundary=cli event=relative_repo_name_resolved raw=%s resolved=%s base_dir=%s "
            'hint="Prefer canonical absolute repo_name from scripts/gen_config.py"',
            repo_name,
            resolved_repo,
            cfg_path.parent,
        )
        cfg = {**cfg, "repo_name": str(resolved_repo)}

    work_dir = Path.cwd()
    with SessionIO(work_dir=work_dir, log_path=LOG_FILE) as io:
        try:
            rc = Prober(cfg, cfg_path, args, work_dir=work_dir, io=io).run()
        except KeyboardInterrupt:
            logger.warning(
                "boundary=cli event=interrupted config=%s work_dir=%s "
                'hint="Probe container left running; inspect with podman ps or remove manually"',
                cfg_path,
                work_dir,
            )
            print("\nInterrupted. Probe container left running for inspection.", file=sys.stderr)
            return 130
        if rc != 0:
            logger.error(
                "boundary=cli event=prober_exit_nonzero rc=%d config=%s work_dir=%s log_path=%s "
                'hint="Inspect forge.log for the failing command and remediation details"',
                rc,
                cfg_path,
                work_dir,
                work_dir / LOG_FILE,
            )
        return rc
