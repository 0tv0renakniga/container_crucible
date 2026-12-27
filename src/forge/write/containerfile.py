from __future__ import annotations

import json
import shlex
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from forge.config.loader import default_enable_crb
from forge.inspect.stages import BuildEnv, BuildStage, wrap_stage_script
from forge.write.hardening import (
    HardeningOptions,
    cache_cleanup_suffix,
    create_user_directive,
    permission_directives,
    runtime_guidance,
    switch_user_directive,
)
from forge.write.targets.base import TargetSpec
from forge.write.versioning import (
    apply_numpy_compat_pin,
    format_constraints_file,
    merge_constraints,
    pip_install_cmd,
)

_CONSTRAINTS_PATH = "/tmp/forge-constraints.txt"


def _run_json(script: str) -> str:
    return "RUN " + json.dumps(["/bin/bash", "-lc", script])


def validate_copy_source(src: str | Path, *, context_dir: Path | None = None) -> str:
    """Validate and normalize a ``COPY`` source to a build-context-relative POSIX path.

    Raises ``ValueError`` for empty paths, absolute paths outside ``context_dir``,
    or paths containing ``..`` segments that escape the build context.
    """
    raw = str(src).strip()
    if not raw:
        raise ValueError("COPY source path must be a non-empty string.")

    if context_dir is not None:
        ctx = Path(context_dir).resolve()
        cand_path = Path(raw)
        resolved = cand_path.resolve() if cand_path.is_absolute() else (ctx / cand_path).resolve()
        if resolved == ctx or ctx not in resolved.parents:
            raise ValueError(
                f"COPY source {raw!r} escapes build context {ctx}."
            )
        return resolved.relative_to(ctx).as_posix()

    posix = PurePosixPath(raw.replace("\\", "/"))
    if posix.is_absolute():
        raise ValueError(f"COPY source must be context-relative, got absolute path: {raw!r}")
    if ".." in posix.parts:
        raise ValueError(f"COPY source must not contain '..' segments: {raw!r}")
    if not posix.parts or posix.as_posix() == ".":
        raise ValueError(f"COPY source path must name a file or directory inside context: {raw!r}")
    return posix.as_posix()


def python_setup_script(pyver: str) -> str:
    """Return shell script that installs Python ``pyver`` and creates ``/opt/venv``."""
    return (
        f"set -eux; rm -rf /opt/venv; dnf install -y python{pyver} python{pyver}-devel python{pyver}-pip "
        f"&& dnf clean all && python{pyver} -m venv /opt/venv "
        "&& /opt/venv/bin/pip install -U pip setuptools wheel"
    )


def render_containerfile(
    *,
    base_image: str,
    repo: str,
    packages: Sequence[str],
    build_cmd: str,
    probes: Sequence[str] = (),
    install_cmd: str = "",
    test_cmd: str | None = None,
    python: bool = False,
    python_version: str = "3.11",
    pip_packages: Sequence[str] = (),
    python_path: Sequence[str] = (),
    source_builds: Sequence[Mapping[str, str]] = (),
    submodule_builds: Sequence[BuildStage] = (),
    executable_builds: Sequence[BuildStage] = (),
    build_env: BuildEnv | None = None,
    enable_crb: bool = True,
    enable_crb_script: str | None = None,
    target: TargetSpec | None = None,
    hardening: HardeningOptions | None = None,
    constraints: Sequence[str] = (),
    numpy_compat_failed: bool = False,
    env_file_name: str = "forge-env.sh",
) -> str:
    """Render a reproducible Containerfile matching baseline forge output.

    Optional ``target``, ``hardening``, and version-pinning arguments layer
    deployment-specific settings cleanly without altering baseline output when
    omitted.
    """
    merged_pkgs = list(
        dict.fromkeys([*packages, *(target.extra_packages if target else ())])
    )
    repo_src = validate_copy_source(repo)
    env_src = validate_copy_source(env_file_name)
    merged_constraints = merge_constraints(
        constraints,
        target.pip_constraints if target else (),
    )
    effective_constraints = apply_numpy_compat_pin(
        merged_constraints,
        numpy_compat_failed=numpy_compat_failed,
    )

    lines = [
        f"FROM {base_image}",
        "WORKDIR /app",
        "",
        "ENV LD_LIBRARY_PATH=/usr/local/lib:/usr/local/lib64",
        "ENV MPLBACKEND=Agg",
    ]
    if python:
        lines += [
            "ENV VIRTUAL_ENV=/opt/venv",
            "ENV PATH=/opt/venv/bin:/usr/local/bin:$PATH",
        ]
    if build_env is not None:
        effective_env = build_env
        for st in (*submodule_builds, *executable_builds):
            if st.prefix is not None:
                effective_env = effective_env.with_prefix(st.prefix)
        for key, value in effective_env.to_env_dict().items():
            lines.append(f"ENV {key}={value}")
    if python_path:
        lines.append(f"ENV PYTHONPATH={':'.join(python_path)}")
    if target and target.env:
        for key, value in target.env.items():
            lines.append(f"ENV {key}={value}")

    lines.append(f"COPY {env_src} /etc/profile.d/forge.sh")
    if enable_crb:
        crb = default_enable_crb() if enable_crb_script is None else enable_crb_script
        if crb:
            lines.append(_run_json(crb))

    if merged_pkgs:
        cleanup = cache_cleanup_suffix(hardening)
        lines.append(_run_json(f"dnf install -y {' '.join(merged_pkgs)}{cleanup}"))

    if python:
        lines.append(_run_json(python_setup_script(python_version)))
        if pip_packages:
            if effective_constraints:
                body = format_constraints_file(effective_constraints)
                write_cmd = f"printf %s {shlex.quote(body)} > {_CONSTRAINTS_PATH}"
                install_pips = pip_install_cmd(pip_packages, constraints_path=_CONSTRAINTS_PATH)
                lines.append(_run_json(f"{write_cmd} && {install_pips}"))
            else:
                lines.append(_run_json(pip_install_cmd(pip_packages)))

    for src in source_builds:
        lines.append(_run_json(src["script"]))

    build_cmds = [*probes, build_cmd] + ([install_cmd] if install_cmd else [])
    build_script = "set -eo pipefail\n" + "\n".join(build_cmds)
    lines += ["", f"COPY {repo_src} /app/repo"]
    for st in submodule_builds:
        lines.append(_run_json(wrap_stage_script(st, build_env)))
    lines.append(_run_json(build_script))
    for st in executable_builds:
        lines.append(_run_json(wrap_stage_script(st, build_env)))

    chown_paths = ("/app", "/opt/venv") if python else ("/app",)
    create_user = create_user_directive(hardening, chown_paths=chown_paths)
    if create_user is not None:
        lines.append(create_user)
    if hardening is not None and hardening.permissions:
        lines.extend(permission_directives(hardening.permissions))
    switch_user = switch_user_directive(hardening)
    if switch_user is not None:
        lines.append(switch_user)
    lines.extend(runtime_guidance(hardening))

    if target and target.entrypoint:
        lines.append("ENTRYPOINT " + json.dumps(target.entrypoint))
    if test_cmd:
        lines.append("CMD " + json.dumps(["/bin/bash", "-lc", test_cmd]))
    else:
        lines.append('CMD ["/bin/bash", "-l"]')
    lines.append("")
    return "\n".join(lines)


def write_containerfile(output_path: Path, **kwargs: Any) -> Path:
    """Render and write a Containerfile to ``output_path``, creating parent dirs."""
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_containerfile(**kwargs), encoding="utf-8")
    return path
