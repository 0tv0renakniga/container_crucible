from __future__ import annotations

import logging
import re
import shlex
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

logger = logging.getLogger(__name__)
_STAGE_KINDS = frozenset({"submodule", "executable"})
_STAGE_NAME_RX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_SAFE_ABS_PATH_RX = re.compile(r"^/[A-Za-z0-9._/\-]+$")
DEFAULT_MARKER_DIR = "/var/lib/forge/markers"


def _validate_abs_prefix(path: str, label: str) -> str:
    p = path.strip().rstrip("/")
    if not p or not _SAFE_ABS_PATH_RX.match(p) or ".." in p.split("/"):
        logger.error(
            "boundary=inspect.stages event=unsafe_prefix label=%s path=%r "
            'hint="Use an absolute POSIX path without .. traversal"',
            label,
            path,
        )
        raise ValueError(f"Unsafe {label}: {path!r}")
    return p


def _validate_cwd(cwd: str) -> str:
    raw = cwd.strip()
    if not raw:
        logger.error("boundary=inspect.stages event=empty_cwd")
        raise ValueError("BuildStage.cwd must not be empty.")
    posix = PurePosixPath(raw.replace("\\", "/"))
    if ".." in posix.parts:
        logger.error(
            "boundary=inspect.stages event=unsafe_cwd cwd=%r "
            'hint="Remove .. segments from stage cwd"',
            cwd,
        )
        raise ValueError(f"BuildStage.cwd must not contain '..': {cwd!r}")
    return posix.as_posix()


def _dedupe(items: Sequence[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for raw in items:
        item = raw.strip()
        if item and item not in seen:
            seen.add(item)
            result.append(item)
    return result


@dataclass
class BuildEnv:
    """Canonical build-environment propagation across probing and Containerfiles.

    Manages ``PATH``, ``LD_LIBRARY_PATH``, ``PKG_CONFIG_PATH``,
    ``CMAKE_PREFIX_PATH``, ``CPPFLAGS``, and ``LDFLAGS`` only — never touches
    ``PYTHONPATH`` (owned by ``forge.inspect.venv_plan.safe_python_paths``).
    """

    prefixes: list[str] = field(default_factory=lambda: ["/usr/local"])
    python_venv_bin: str | None = None
    extra_path: list[str] = field(default_factory=list)
    extra_cppflags: list[str] = field(default_factory=list)
    extra_ldflags: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.prefixes = [_validate_abs_prefix(p, "BuildEnv prefix") for p in _dedupe(self.prefixes)]
        if not self.prefixes:
            logger.warning(
                "boundary=inspect.stages event=build_env_default_prefix fallback=/usr/local "
                'hint="Set explicit build_env.prefixes if installing to a custom prefix"'
            )
            self.prefixes = ["/usr/local"]
        self.extra_path = _dedupe(self.extra_path)
        self.extra_cppflags = _dedupe(self.extra_cppflags)
        self.extra_ldflags = _dedupe(self.extra_ldflags)

    def with_prefix(self, prefix: str) -> BuildEnv:
        """Return a copy of this environment including ``prefix``."""
        cleaned = _validate_abs_prefix(prefix, "BuildEnv prefix")
        return BuildEnv(
            prefixes=_dedupe([*self.prefixes, cleaned]),
            python_venv_bin=self.python_venv_bin,
            extra_path=list(self.extra_path),
            extra_cppflags=list(self.extra_cppflags),
            extra_ldflags=list(self.extra_ldflags),
        )

    @classmethod
    def from_mapping(
        cls,
        data: Mapping[str, Any] | None,
        *,
        python_venv_bin: str | None = None,
    ) -> BuildEnv:
        if not data:
            return cls(python_venv_bin=python_venv_bin)
        return cls(
            prefixes=list(data.get("prefixes") or ["/usr/local"]),
            python_venv_bin=python_venv_bin,
            extra_path=list(data.get("extra_path") or ()),
            extra_cppflags=list(data.get("extra_cppflags") or ()),
            extra_ldflags=list(data.get("extra_ldflags") or ()),
        )

    def to_env_dict(self) -> dict[str, str]:
        """Render the 6 propagated build environment variables (no ``PYTHONPATH``)."""
        path_parts = _dedupe(
            [
                *([self.python_venv_bin] if self.python_venv_bin else []),
                *(f"{p}/bin" for p in self.prefixes),
                *self.extra_path,
                "$PATH",
            ]
        )
        ld_parts = _dedupe(
            [*(f"{p}/lib" for p in self.prefixes), *(f"{p}/lib64" for p in self.prefixes)]
        )
        pkg_parts = _dedupe(
            [
                *(f"{p}/lib/pkgconfig" for p in self.prefixes),
                *(f"{p}/lib64/pkgconfig" for p in self.prefixes),
                "/usr/lib64/pkgconfig",
            ]
        )
        cmake_parts = _dedupe([*self.prefixes, "/usr"])
        cpp_parts = _dedupe([*(f"-I{p}/include" for p in self.prefixes), *self.extra_cppflags])
        ld_flag_parts = _dedupe(
            [
                *(f"-L{p}/lib" for p in self.prefixes),
                *(f"-L{p}/lib64" for p in self.prefixes),
                *self.extra_ldflags,
            ]
        )
        return {
            "PATH": ":".join(path_parts),
            "LD_LIBRARY_PATH": ":".join(ld_parts),
            "PKG_CONFIG_PATH": ":".join(pkg_parts),
            "CMAKE_PREFIX_PATH": ":".join(cmake_parts),
            "CPPFLAGS": " ".join(cpp_parts),
            "LDFLAGS": " ".join(ld_flag_parts),
        }

    def to_shell_exports(self) -> str:
        """Render shell ``export`` statements matching :meth:`to_env_dict`."""
        env = self.to_env_dict()
        return "\n".join(
            [
                f'export PATH="{env["PATH"]}"',
                f'export LD_LIBRARY_PATH="{env["LD_LIBRARY_PATH"]}${{LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}}"',
                f'export PKG_CONFIG_PATH="{env["PKG_CONFIG_PATH"]}${{PKG_CONFIG_PATH:+:$PKG_CONFIG_PATH}}"',
                f'export CMAKE_PREFIX_PATH="{env["CMAKE_PREFIX_PATH"]}"',
                f'export CPPFLAGS="{env["CPPFLAGS"]} ${{CPPFLAGS:-}}"',
                f'export LDFLAGS="{env["LDFLAGS"]} ${{LDFLAGS:-}}"',
            ]
        ) + "\n"


@dataclass
class BuildStage:
    """Idempotent submodule or executable build stage with marker files."""

    kind: str  # "submodule" | "executable"
    name: str
    script: str
    cwd: str | None = None
    depends_on: list[str] = field(default_factory=list)
    skip_if: str | None = None
    prefix: str | None = None
    marker_dir: str = DEFAULT_MARKER_DIR

    def __post_init__(self) -> None:
        if self.kind not in _STAGE_KINDS:
            logger.error(
                "boundary=inspect.stages event=invalid_stage_kind kind=%r allowed=%s",
                self.kind,
                sorted(_STAGE_KINDS),
            )
            raise ValueError(f"Invalid BuildStage.kind: {self.kind!r} (expected {sorted(_STAGE_KINDS)})")
        if not isinstance(self.name, str) or not _STAGE_NAME_RX.match(self.name.strip()):
            logger.error("boundary=inspect.stages event=invalid_stage_name name=%r", self.name)
            raise ValueError(f"Invalid BuildStage.name: {self.name!r}")
        if not isinstance(self.script, str) or not self.script.strip():
            logger.error("boundary=inspect.stages event=empty_stage_script name=%r", self.name)
            raise ValueError("BuildStage.script must be a non-empty string.")
        self.name = self.name.strip()
        self.script = self.script.strip()
        self.cwd = _validate_cwd(self.cwd) if self.cwd is not None else None
        self.depends_on = _dedupe(self.depends_on)
        self.skip_if = self.skip_if.strip() if isinstance(self.skip_if, str) and self.skip_if.strip() else None
        self.prefix = _validate_abs_prefix(self.prefix, "BuildStage.prefix") if self.prefix is not None else None
        self.marker_dir = _validate_abs_prefix(self.marker_dir, "BuildStage.marker_dir")

    @property
    def done_marker(self) -> str:
        return f"{self.marker_dir}/{self.kind}/{self.name}.done"

    @property
    def skipped_marker(self) -> str:
        return f"{self.marker_dir}/{self.kind}/{self.name}.skipped"

    @classmethod
    def from_mapping(
        cls,
        data: Mapping[str, Any],
        *,
        kind: str,
        default_marker_dir: str = DEFAULT_MARKER_DIR,
    ) -> BuildStage:
        return cls(
            kind=kind,
            name=str(data.get("name", "")),
            script=str(data.get("script", "")),
            cwd=data.get("cwd"),
            depends_on=list(data.get("depends_on") or ()),
            skip_if=data.get("skip_if"),
            prefix=data.get("prefix"),
            marker_dir=str(data.get("marker_dir") or default_marker_dir),
        )


def order_stages(stages: Sequence[BuildStage]) -> list[BuildStage]:
    """Return stages in stable topological order; fail fast on duplicates, missing deps, or cycles."""
    if not stages:
        return []
    by_name: dict[str, int] = {}
    for idx, st in enumerate(stages):
        if st.name in by_name:
            logger.error(
                "boundary=inspect.stages event=duplicate_stage_name name=%r "
                'hint="Give each build stage a unique name"',
                st.name,
            )
            raise ValueError(f"Duplicate stage name: {st.name!r}")
        by_name[st.name] = idx

    prereqs: dict[int, set[int]] = {}
    for idx, st in enumerate(stages):
        deps: set[int] = set()
        for dep_name in st.depends_on:
            if dep_name not in by_name:
                logger.error(
                    "boundary=inspect.stages event=unknown_stage_dependency stage=%r dep=%r "
                    'hint="Declare the dependency stage or fix depends_on spelling"',
                    st.name,
                    dep_name,
                )
                raise ValueError(f"Stage {st.name!r} depends on unknown stage {dep_name!r}.")
            if dep_name == st.name:
                logger.error(
                    "boundary=inspect.stages event=self_dependency stage=%r "
                    'hint="Remove the stage name from its own depends_on list"',
                    st.name,
                )
                raise ValueError(f"Stage {st.name!r} cannot depend on itself.")
            deps.add(by_name[dep_name])
        prereqs[idx] = deps

    ordered: list[BuildStage] = []
    remaining = list(range(len(stages)))
    while remaining:
        rem_set = set(remaining)
        ready = [i for i in remaining if not (prereqs[i] & rem_set)]
        if not ready:
            cyc = ", ".join(stages[i].name for i in remaining)
            logger.error(
                "boundary=inspect.stages event=cyclic_stage_dependency stages=%s "
                'hint="Break the depends_on cycle between build stages"',
                cyc,
            )
            raise ValueError(f"Cyclic stage dependency detected among: {cyc}")
        pick = ready[0]
        ordered.append(stages[pick])
        remaining.remove(pick)
    return ordered


def wrap_stage_script(stage: BuildStage, env: BuildEnv | None = None) -> str:
    """Wrap a stage script with ``.done`` / ``.skipped`` idempotency markers and ``BuildEnv``."""
    stage_env = env
    if stage.prefix is not None:
        stage_env = (env or BuildEnv()).with_prefix(stage.prefix)

    m_dir = shlex.quote(f"{stage.marker_dir}/{stage.kind}")
    done = shlex.quote(stage.done_marker)
    skipped = shlex.quote(stage.skipped_marker)
    lines = [
        "set -euo pipefail",
        f"mkdir -p {m_dir}",
        f'if [ -f {done} ] || [ -f {skipped} ]; then echo "[forge] stage {stage.kind}:{stage.name} already complete"; exit 0; fi',
    ]
    if stage.skip_if:
        lines.append(
            f'if {stage.skip_if}; then echo "[forge] stage {stage.kind}:{stage.name} skipped"; touch {skipped}; exit 0; fi'
        )
    if stage_env is not None:
        lines.append(stage_env.to_shell_exports().rstrip("\n"))

    body = f"cd {shlex.quote(stage.cwd)}\n{stage.script}" if stage.cwd else stage.script
    lines += [
        "(",
        body,
        ")",
        f"touch {done}",
    ]
    return "\n".join(lines)
