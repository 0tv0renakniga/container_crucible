from __future__ import annotations

import argparse
import logging
import re
import shlex
import shutil
import sys
from pathlib import Path
from typing import Any

import yaml

logger = logging.getLogger(__name__)

from forge.config.loader import (
    default_enable_crb,
    load_base_images,
    load_env_template,
    load_packages_data,
    load_source_recipes,
)
from forge.inspect.ci_runner import build_verify_run_cmd
from forge.inspect.detect import PY2_ONLY, detect_project, scan_python
from forge.inspect.diagnose import MODULE_TO_PIP, NEVRA, diagnose
from forge.inspect.stages import (
    DEFAULT_MARKER_DIR,
    BuildEnv,
    BuildStage,
    order_stages,
    wrap_stage_script,
)
from forge.inspect.venv_plan import (
    LocalPythonProject,
    VenvInstallPlan,
    build_venv_install_plan,
    safe_python_paths,
)
from forge.io import SessionIO
from forge.write.containerfile import python_setup_script, write_containerfile
from forge.write.hardening import HardeningOptions
from forge.write.targets import TargetSpec, airflow_target, ci_target
from forge.write.versioning import pip_install_cmd

_PKG_DATA = load_packages_data()
DEFAULT_BASE: str = load_base_images()["default_base"]
CONTAINERFILE = Path("Containerfile")
ENV_FILE = Path("forge-env.sh")
LOG_FILE = Path("forge.log")
BASELINE: list[str] = list(_PKG_DATA["baseline"])
BLOCKED: set[str] = set(_PKG_DATA["blocked"])
ENABLE_CRB: str = default_enable_crb()
ENV_SCRIPT: str = load_env_template()
SOURCE_RECIPES: dict[str, dict[str, str]] = load_source_recipes()


def _resolve_target(mode: str | None) -> TargetSpec | None:
    if mode == "ci":
        return ci_target()
    if mode == "airflow":
        return airflow_target()
    return None


class Prober:
    def __init__(
        self,
        cfg: dict[str, Any],
        cfg_path: Path,
        args: argparse.Namespace,
        work_dir: Path | None = None,
        io: SessionIO | None = None,
        target: TargetSpec | None = None,
    ) -> None:
        self.cfg, self.cfg_path, self.args = cfg, cfg_path, args
        self.work_dir = (
            Path(work_dir)
            if work_dir is not None
            else (io.work_dir if io is not None else Path.cwd())
        )
        self.io = (
            io
            if io is not None
            else SessionIO(
                work_dir=self.work_dir,
                log_path=self.work_dir / LOG_FILE.name,
            )
        )
        self.env_file = self.work_dir / ENV_FILE.name
        self.containerfile = self.work_dir / CONTAINERFILE.name
        self.log_file = self.io.log_path or (self.work_dir / LOG_FILE.name)
        self.target = target if target is not None else _resolve_target(getattr(args, "mode", None))
        self.hardening = HardeningOptions.from_config(cfg)
        self.verify_read_only = bool(
            cfg.get("verify_read_only", False)
            or (self.hardening is not None and self.hardening.read_only_rootfs)
        )

        self.base = cfg.get("base_image", DEFAULT_BASE)
        self.image = cfg.get("image_name", "rhel8-auto-probe")
        self.repo = cfg["repo_name"]
        self.cname = f"{self.image}-probe"
        self.max_loops = args.max_loops or int(cfg.get("max_loops", 10))
        self.enable_crb = bool(cfg.get("enable_ubi_crb", True))
        self.probes = list(cfg.get("probe_commands") or [])
        self.test_cmd = cfg.get("test_cmd")
        self.user_env = cfg.get("env") or {}

        proj = detect_project(Path(self.repo))
        self.project = proj
        if not cfg.get("build_cmd"):
            logger.info(
                "boundary=inspect.prober event=build_cmd_fallback repo=%s label=%s build_cmd=%r",
                self.repo,
                proj["label"],
                proj["build"],
            )
        self.build_cmd = cfg.get("build_cmd") or proj["build"]
        self.pyscan = scan_python(Path(self.repo))
        self.python = bool(cfg.get("python", proj["python"] or self.pyscan["files"] > 0))
        self._explicit_python_path = bool(cfg.get("python_path"))
        self.pypath = list(cfg.get("python_path") or self.pyscan["python_path"])
        self._editable = bool(cfg.get("editable", False))
        self._no_build_isolation = bool(cfg.get("no_build_isolation", False))
        self._uses_pip_install = proj["label"] == "python" or (
            "pip install" in self.build_cmd
        )
        self.last_out = ""
        native = proj["label"] not in ("python", "unknown", "meson")
        default_install = ""
        if self.pyscan["files"] and native:
            default_install = (
                "cd /app/repo && cmake --install build && ldconfig"
                if proj["label"] == "cmake"
                else "cd /app/repo && make install && ldconfig"
            )
        self.install_cmd = cfg.get("install_cmd", default_install) or ""
        self.pyver = str(cfg.get("python_version", "3.11"))

        pk = BASELINE + proj["pkgs"] + list(cfg.get("packages") or [])
        self.pkgs: list[str] = []
        for p in pk:
            if p not in BLOCKED and p not in self.pkgs:
                self.pkgs.append(p)
        self.pips: list[str] = list(
            dict.fromkeys(proj["pips"] + list(cfg.get("pip_packages") or []))
        )
        self.sources: list[dict[str, str]] = list(cfg.get("source_builds") or [])
        self.tried: set[tuple[str, str]] = set()
        self.unresolved: list[str] = []
        self.marker_dir = str(cfg.get("marker_dir") or DEFAULT_MARKER_DIR)
        self.submodule_builds: list[BuildStage] = []
        self.executable_builds: list[BuildStage] = []
        self.build_env: BuildEnv | None = None
        self.stage_error: str | None = None
        has_stage_cfg = any(
            cfg.get(k) for k in ("submodule_builds", "executable_builds", "build_env")
        )
        if has_stage_cfg:
            try:
                sub_raw = [
                    BuildStage.from_mapping(item, kind="submodule", default_marker_dir=self.marker_dir)
                    for item in (cfg.get("submodule_builds") or ())
                ]
                exe_raw = [
                    BuildStage.from_mapping(item, kind="executable", default_marker_dir=self.marker_dir)
                    for item in (cfg.get("executable_builds") or ())
                ]
                self.submodule_builds = order_stages(sub_raw)
                self.executable_builds = order_stages(exe_raw)
                b_env = BuildEnv.from_mapping(
                    cfg.get("build_env"),
                    python_venv_bin="/opt/venv/bin" if self.python else None,
                )
                for st in (*self.submodule_builds, *self.executable_builds):
                    if st.prefix is not None:
                        b_env = b_env.with_prefix(st.prefix)
                self.build_env = b_env
            except (TypeError, ValueError) as exc:
                self.stage_error = str(exc)
                logger.error(
                    "boundary=inspect.prober event=stage_config_error error=%s "
                    'hint="Fix submodule_builds, executable_builds, or build_env in config.yaml"',
                    exc,
                )
        raw_extras = cfg.get("extra_python_projects") or ()
        self.venv_plan: VenvInstallPlan | None = None
        if raw_extras:
            extra_projects = [LocalPythonProject.from_mapping(item) for item in raw_extras]
            self.venv_plan = build_venv_install_plan(
                extra_projects,
                constraints=list(cfg.get("pip_constraints") or ()),
                preinstalled_packages=self.pips,
            )

    # ---- container plumbing -------------------------------------------------
    def sh(self, script: str, echo: bool = True) -> tuple[int, str]:
        return self.io.stream(["podman", "exec", self.cname, "bash", "-lc", script], echo=echo)

    def env_text(self) -> str:
        extra = ""
        if self.build_env is not None:
            extra += self.build_env.to_shell_exports()
        extra += "".join(f"export {k}={shlex.quote(str(v))}\n" for k, v in self.user_env.items())
        if self.py_paths():
            extra = (
                f"export PYTHONPATH={':'.join(self.py_paths())}${{PYTHONPATH:+:$PYTHONPATH}}\n"
                + extra
            )
        return ENV_SCRIPT + extra

    def write_support_files(self) -> None:
        self.env_file.parent.mkdir(parents=True, exist_ok=True)
        self.env_file.write_text(self.env_text(), encoding="utf-8")

    def script_python(self) -> str:
        return python_setup_script(self.pyver)

    @staticmethod
    def pip_cmd(pkgs: list[str]) -> str:
        return pip_install_cmd(pkgs)

    def script_build(self) -> str:
        sub_cmds = [wrap_stage_script(st, self.build_env) for st in self.submodule_builds]
        exe_cmds = [wrap_stage_script(st, self.build_env) for st in self.executable_builds]
        extra_cmds = list(self.venv_plan.commands) if self.venv_plan else []
        cmds = (
            [*self.probes, *sub_cmds, self.build_cmd]
            + ([self.install_cmd] if self.install_cmd else [])
            + exe_cmds
            + extra_cmds
        )
        return "set -eo pipefail\n" + "\n".join(cmds)

    def py_paths(self) -> list[str]:
        """Installed copy first; omit repo dirs when pip/editable owns imports."""
        return safe_python_paths(
            python=self.python,
            python_version=self.pyver,
            install_cmd=self.install_cmd,
            repo_python_paths=self.pypath,
            pip_installed=self._uses_pip_install,
            editable=self._editable,
            explicit_python_path=self._explicit_python_path,
        )

    def script_run(self) -> str:
        sub_cmds = [wrap_stage_script(st, self.build_env) for st in self.submodule_builds]
        exe_cmds = [wrap_stage_script(st, self.build_env) for st in self.executable_builds]
        extra_cmds = list(self.venv_plan.commands) if self.venv_plan else []
        cmds = (
            [*self.probes, *sub_cmds, self.build_cmd]
            + ([self.install_cmd] if self.install_cmd else [])
            + exe_cmds
            + extra_cmds
            + ([self.test_cmd] if self.test_cmd else [])
        )
        return "set -eo pipefail\n" + "\n".join(cmds)

    def start(self) -> bool:
        self.io.stream(["podman", "rm", "-f", self.cname], echo=False)
        self.io.say(f"Starting probe container from {self.base}")
        rc, _ = self.io.stream(
            ["podman", "run", "-d", "--name", self.cname, self.base, "sleep", "infinity"]
        )
        if rc:
            logger.error(
                "boundary=inspect.prober event=container_start_failed image=%s cname=%s rc=%d "
                'hint="Verify podman works locally and base_image is accessible"',
                self.base,
                self.cname,
                rc,
            )
            return False
        self.write_support_files()
        self.io.stream(["podman", "exec", self.cname, "mkdir", "-p", "/app/repo"], echo=False)
        self.io.say("Copying repository into the container")
        self.io.stream(["podman", "cp", f"{self.repo}/.", f"{self.cname}:/app/repo"], echo=False)
        self.io.stream(
            ["podman", "cp", str(self.env_file), f"{self.cname}:/etc/profile.d/forge.sh"],
            echo=False,
        )
        if self.enable_crb:
            self.sh(ENABLE_CRB, echo=False)

        self.io.say(f"Installing {len(self.pkgs)} baseline/saved packages")
        self.dnf_bulk(self.pkgs)
        if self.python:
            self.io.say(f"Setting up Python {self.pyver} venv")
            if self.sh(self.script_python())[0]:
                logger.warning(
                    "boundary=inspect.prober event=python_setup_failed pyver=%s "
                    'hint="Continuing without venv; inspect forge.log for dnf/venv errors"',
                    self.pyver,
                )
                print("!! python setup failed; continuing without it", file=sys.stderr)
            else:
                if self.pips:
                    self.sh(self.pip_cmd(self.pips))
                self.python_prepare()
        for s in self.sources:
            self.io.say(f"Re-running saved source build: {s['name']}")
            self.sh(s["script"])
        return True

    def dnf_bulk(self, pkgs: list[str]) -> None:
        self.sh("dnf install -y --setopt=strict=0 " + " ".join(pkgs))
        _, out = self.sh("rpm -q " + " ".join(pkgs), echo=False)
        for m in re.finditer(r"package (\S+) is not installed", out):
            logger.warning(
                "boundary=inspect.prober event=dnf_pkg_unavailable pkg=%s "
                'hint="Enable CRB/EPEL or add a source_builds recipe"',
                m.group(1),
            )
            print(f"!! '{m.group(1)}' unavailable in enabled repos; dropping it", file=sys.stderr)
            self.pkgs.remove(m.group(1))

    # ---- fixes --------------------------------------------------------------
    def resolve(self, pattern: str) -> str | None:
        _, out = self.sh(f"dnf -q provides {shlex.quote(pattern)}", echo=False)
        names = list(
            dict.fromkeys(m.group("n") for line in out.splitlines() if (m := NEVRA.match(line)))
        )
        pref = [
            n
            for n in names
            if n.endswith("-devel") and not re.search(r"mpich|openmpi|static|doc", n)
        ]
        pool = pref or names
        if not pool:
            logger.warning(
                "boundary=inspect.prober event=dnf_provides_miss pattern=%s "
                'hint="Specify the package manually or configure a source_builds recipe"',
                pattern,
            )
        return min(pool, key=len) if pool else None

    def add_dnf(self, name: str) -> bool:
        if name in BLOCKED or name in self.pkgs:
            return False
        rc, _ = self.sh(f"dnf install -y {shlex.quote(name)}")
        if rc == 0:
            self.pkgs.append(name)
            return True
        recipe = SOURCE_RECIPES.get(name)
        if recipe and not any(s["name"] == recipe["name"] for s in self.sources):
            logger.warning(
                "boundary=inspect.prober event=source_build_fallback pkg=%s recipe=%s",
                name,
                recipe["name"],
            )
            self.io.say(f"'{name}' not in any repo -> building {recipe['name']} from source")
            if self.sh(recipe["script"])[0] == 0:
                self.sources.append(dict(recipe))
                return True
        logger.warning(
            "boundary=inspect.prober event=dnf_install_failed pkg=%s rc=%d "
            'hint="Package unavailable via dnf and no source recipe succeeded"',
            name,
            rc,
        )
        return False

    def add_pip(self, name: str) -> bool:
        if name in self.pips:
            return False
        if not self.python:
            self.python = True
            if self.sh(self.script_python())[0]:
                return False
        rc, self.last_out = self.sh(f"pip install {shlex.quote(name)}")
        if rc == 0:
            self.pips.append(name)
            return True
        return False

    def python_prepare(self) -> None:
        """Install third-party modules found by the static import scan."""
        sc = self.pyscan
        self.io.say(
            f"Python scan: {sc['files']} files, candidate third-party imports: "
            f"{', '.join(sc['third_party']) or 'none'}"
        )
        if sc["py2_files"]:
            logger.warning(
                "boundary=inspect.prober event=py2_files_detected count=%d "
                'hint="Port Python 2 syntax or exclude legacy files"',
                sc["py2_files"],
            )
            print(
                f"!! {sc['py2_files']} file(s) don't parse as Python 3 (Python 2 code?)",
                file=sys.stderr,
            )
        if not sc["third_party"]:
            return
        code = (
            "import importlib.util, sys\n"
            "for m in sys.argv[1:]:\n"
            "    try:\n"
            "        ok = importlib.util.find_spec(m) is not None\n"
            "    except Exception:\n"
            "        ok = False\n"
            "    if not ok: print('MISSING', m)\n"
        )
        _, out = self.sh(
            "python -c " + shlex.quote(code) + " " + " ".join(map(shlex.quote, sc["third_party"])),
            echo=False,
        )
        missing = [line.split()[1] for line in out.splitlines() if line.startswith("MISSING ")]
        self.unresolved = []
        for m in missing:
            if m in PY2_ONLY:
                logger.warning(
                    "boundary=inspect.prober event=py2_only_module module=%s "
                    'hint="Python 2 stdlib module cannot be pip-installed; code needs porting"',
                    m,
                )
                print(
                    f"!! '{m}' is a Python 2 stdlib module (code needs porting)",
                    file=sys.stderr,
                )
                self.unresolved.append(m)
                continue
            name = MODULE_TO_PIP.get(m, m)
            if name in self.pips:
                self.io.say(f"Python module '{m}' already satisfied by pip '{name}'")
                continue
            self.io.say(f"Python module '{m}' -> pip '{name}'")
            self.last_out = ""
            if self.add_pip(name):
                continue
            for kind, arg in diagnose(self.last_out, self.pyver):
                if (kind, arg) not in self.tried:
                    self.tried.add((kind, arg))
                    self.io.say(f"Fix -> {kind}: {arg}")
                    self.apply(kind, arg)
            if name not in self.pips and not self.add_pip(name):
                self.unresolved.append(m)
        if self.unresolved:
            logger.warning(
                "boundary=inspect.prober event=unresolved_python_modules modules=%s "
                'hint="Check PyPI name mapping, local-only imports, or Python 2 code"',
                ",".join(self.unresolved),
            )
            print(
                "!! could not resolve modules (local-only, py2-only or wrong PyPI name?): "
                + ", ".join(self.unresolved),
                file=sys.stderr,
            )

    def apply(self, kind: str, arg: str) -> bool:
        if kind == "dnf":
            return self.add_dnf(arg)
        if kind == "provides":
            pkg = self.resolve(arg)
            if not pkg:
                print(f"   (no package provides {arg})")
                return False
            return self.add_dnf(pkg)
        if kind == "pip":
            return self.add_pip(arg)
        if kind == "python":
            if self.python:
                return False
            self.python = True
            return self.sh(self.script_python())[0] == 0
        if kind == "pyver":
            self.pyver = arg
            if self.sh(self.script_python())[0]:
                return False
            if self.pips:
                self.sh(self.pip_cmd(self.pips))
            return True
        return False

    # ---- outputs ------------------------------------------------------------
    def save_config(self) -> None:
        c = self.cfg
        c.pop("extra_repos", None)
        c.update(packages=self.pkgs, build_cmd=self.build_cmd)
        if self.python:
            c.update(python=True, python_version=self.pyver, pip_packages=self.pips)
            if self.pypath:
                c["python_path"] = self.pypath
        c["install_cmd"] = self.install_cmd
        if self.sources:
            c["source_builds"] = self.sources
        self.cfg_path.write_text(
            yaml.safe_dump(c, sort_keys=False, width=1000),
            encoding="utf-8",
        )

    def stage_context(self) -> str:
        """Ensure the repo source is available as a relative path under ``work_dir``.

        Preserves ``.git`` by default (e.g. for Makefile ``git describe`` calls)
        and never mutates ``self.repo``.
        """
        repo_path = Path(self.repo).resolve()
        work_path = self.work_dir.resolve()
        if repo_path == work_path or repo_path in work_path.parents:
            logger.error(
                "boundary=inspect.prober event=invalid_work_dir work_dir=%s repo=%s "
                'hint="Choose a work_dir outside the target repository"',
                work_path,
                repo_path,
            )
            raise ValueError(
                f"work_dir ({work_path}) cannot be identical to or inside repo ({repo_path})."
            )
        if work_path in repo_path.parents:
            return repo_path.relative_to(work_path).as_posix()

        work_path.mkdir(parents=True, exist_ok=True)
        dest = work_path / "repo"
        if dest.is_symlink() or dest.is_file():
            dest.unlink()
        elif dest.is_dir():
            shutil.rmtree(dest)
        shutil.copytree(repo_path, dest, symlinks=True)
        return "repo"

    def write_containerfile(self) -> None:
        repo_rel = self.stage_context()
        write_containerfile(
            self.containerfile,
            base_image=self.base,
            repo=repo_rel,
            packages=self.pkgs,
            build_cmd=self.build_cmd,
            probes=self.probes,
            install_cmd=self.install_cmd,
            test_cmd=self.test_cmd,
            python=self.python,
            python_version=self.pyver,
            pip_packages=self.pips,
            python_path=self.py_paths(),
            source_builds=self.sources,
            submodule_builds=self.submodule_builds,
            executable_builds=self.executable_builds,
            build_env=self.build_env,
            enable_crb=self.enable_crb,
            enable_crb_script=ENABLE_CRB,
            target=self.target,
            hardening=self.hardening,
            env_file_name=self.env_file.name,
        )
        self.io.say(f"Wrote {self.containerfile}")

    # ---- main loop ----------------------------------------------------------
    def run(self) -> int:
        self.io.say(f"Detected project type: {self.project['label']}")
        self.io.say(f"Build command: {self.build_cmd}")
        if self.stage_error is not None:
            self.io.say(f"ERROR (stages): {self.stage_error}")
            print(f"Invalid build stage configuration: {self.stage_error}", file=sys.stderr)
            return 1
        if self.venv_plan is not None:
            for warn in self.venv_plan.warnings:
                self.io.say(f"WARN (venv plan): {warn}")
            for conflict in self.venv_plan.conflicts:
                self.io.say(f"{conflict.severity.upper()} ({conflict.package}): {conflict.reason}")
            if not self.venv_plan.ok:
                logger.error(
                    "boundary=inspect.prober event=venv_plan_conflict "
                    'hint="Align conflicting constraints in pip_constraints and extra_python_projects"'
                )
                print(
                    "Multi-project venv plan has conflicting constraints; aborting.",
                    file=sys.stderr,
                )
                return 1
        if not self.start():
            print("Could not start container (is podman working?)", file=sys.stderr)
            return 1

        ok = False
        for attempt in range(1, self.max_loops + 1):
            self.io.say(f"Build attempt {attempt}/{self.max_loops}")
            rc, out = self.sh(self.script_run())
            if rc == 0:
                ok = True
                break
            fixes = [f for f in diagnose(out, self.pyver) if f not in self.tried]
            if not fixes:
                logger.warning(
                    "boundary=inspect.prober event=no_fix_inferred attempt=%d "
                    'hint="Inspect forge.log and add missing dependencies/build_cmd manually"',
                    attempt,
                )
                self.io.say("Build failed and no new fix could be inferred.")
                break
            progress = False
            for kind, arg in fixes:
                self.tried.add((kind, arg))
                self.io.say(f"Fix -> {kind}: {arg}")
                progress |= self.apply(kind, arg)
            self.save_config()
            if not progress:
                logger.warning(
                    "boundary=inspect.prober event=no_fix_progress attempt=%d "
                    'hint="Proposed fixes failed to install; inspect forge.log"',
                    attempt,
                )
                self.io.say("None of the proposed fixes could be applied.")
                break
        else:
            logger.error(
                "boundary=inspect.prober event=max_loops_exhausted max_loops=%d "
                'hint="Increase max_loops or pin failing dependencies in config.yaml"',
                self.max_loops,
            )
            self.io.say(f"Reached max_loops ({self.max_loops}).")

        self.save_config()
        if not ok:
            logger.error(
                "boundary=inspect.prober event=build_failed cname=%s log_file=%s "
                'hint="Inspect container and forge.log, then update config.yaml and re-run"',
                self.cname,
                self.log_file,
            )
            print(
                f"\nFAILED. Full log: {self.log_file}\nInspect the container with:\n"
                f"  podman exec -it {self.cname} bash -l\n"
                "Add anything you find to config.yaml (packages / pip_packages / env / "
                "source_builds / build_cmd) and re-run.",
                file=sys.stderr,
            )
            return 1

        self.write_containerfile()
        if not self.args.keep:
            self.io.stream(["podman", "rm", "-f", self.cname], echo=False)
        if self.args.verify:
            self.io.say("Verifying with a clean podman build + run")
            build_rc, _ = self.io.stream(
                ["podman", "build", "-f", str(self.containerfile), "-t", self.image, str(self.work_dir)]
            )
            if build_rc:
                logger.error(
                    "boundary=inspect.prober event=verify_failed step=podman_build rc=%d image=%s "
                    'hint="Inspect forge.log for Containerfile build errors"',
                    build_rc,
                    self.image,
                )
                return 1
            run_cmd = build_verify_run_cmd(
                self.image,
                read_only=self.verify_read_only,
                drop_caps=bool(self.hardening and self.hardening.drop_caps),
            )
            run_rc, _ = self.io.stream(run_cmd)
            if run_rc:
                logger.error(
                    "boundary=inspect.prober event=verify_failed step=podman_run rc=%d image=%s "
                    'hint="Inspect forge.log and verify runtime_user/read_only permissions"',
                    run_rc,
                    self.image,
                )
                return 1
        else:
            print(
                f"\nSUCCESS. The build is baked into the image. Tinker with:\n"
                f"  podman build -t {self.image} . && podman run --rm -it {self.image}"
            )
        return 0
