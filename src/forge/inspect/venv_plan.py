from __future__ import annotations

import logging
import re
import shlex
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from forge.inspect.diagnose import MODULE_TO_PIP
from forge.write.versioning import normalize_constraints

logger = logging.getLogger(__name__)

_PKG_KEY_RX = re.compile(r"[<>=!~;\[\s]")
_CLAUSE_RX = re.compile(r"^(==|!=|<=|>=|<|>)\s*(\d+(?:\.\d+)*)$")
_MODULE_MISSING_RX = re.compile(r"No module named ['\"]([\w.]+)['\"]")


def normalize_pkg_key(spec: str) -> str:
    """Normalize a distribution or requirement specifier to lowercase hyphenated form."""
    return _PKG_KEY_RX.split(spec.strip(), maxsplit=1)[0].lower().replace("_", "-")


def _split_spec(spec: str) -> tuple[str, list[tuple[str, tuple[int, ...]]]]:
    """Parse simple numeric version clauses (skipping markers, URLs, ~=, wildcards)."""
    stripped = spec.strip()
    if not stripped or ";" in stripped or "://" in stripped or "@" in stripped:
        return normalize_pkg_key(stripped), []
    key = normalize_pkg_key(stripped)
    rest = stripped[len(_PKG_KEY_RX.split(stripped, maxsplit=1)[0]) :].strip()
    if not rest:
        return key, []
    clauses: list[tuple[str, tuple[int, ...]]] = []
    for part in rest.split(","):
        m = _CLAUSE_RX.match(part.strip())
        if not m:
            # Skip complex/wildcard clauses rather than raising false conflicts.
            continue
        ver = tuple(int(seg) for seg in m.group(2).split("."))
        clauses.append((m.group(1), ver))
    return key, clauses


def _cmp_ver(a: tuple[int, ...], b: tuple[int, ...]) -> int:
    width = max(len(a), len(b))
    pa = a + (0,) * (width - len(a))
    pb = b + (0,) * (width - len(b))
    return (pa > pb) - (pa < pb)


def _bound_conflict_reason(
    clauses: Sequence[tuple[str, tuple[int, ...]]],
) -> str | None:
    """Return a conflict explanation if simple numeric bounds contradict each other."""
    exacts = [v for op, v in clauses if op == "=="]
    not_equals = [v for op, v in clauses if op == "!="]
    lowers = [(op, v) for op, v in clauses if op in (">", ">=")]
    uppers = [(op, v) for op, v in clauses if op in ("<", "<=")]

    if len(exacts) > 1:
        first = exacts[0]
        for other in exacts[1:]:
            if _cmp_ver(first, other) != 0:
                return f"incompatible equality pins (=={'.'.join(map(str, first))} vs =={'.'.join(map(str, other))})"

    for eq in exacts:
        eq_s = ".".join(map(str, eq))
        for ne in not_equals:
            if _cmp_ver(eq, ne) == 0:
                return f"equality pin =={eq_s} conflicts with !={'.'.join(map(str, ne))}"
        for op, lv in lowers:
            cmp = _cmp_ver(eq, lv)
            if (op == ">=" and cmp < 0) or (op == ">" and cmp <= 0):
                return f"equality pin =={eq_s} violates {op}{'.'.join(map(str, lv))}"
        for op, uv in uppers:
            cmp = _cmp_ver(eq, uv)
            if (op == "<=" and cmp > 0) or (op == "<" and cmp >= 0):
                return f"equality pin =={eq_s} violates {op}{'.'.join(map(str, uv))}"

    for lop, lv in lowers:
        for uop, uv in uppers:
            cmp = _cmp_ver(lv, uv)
            if cmp > 0 or (cmp == 0 and (lop == ">" or uop == "<")):
                return (
                    f"unsatisfiable bounds ({lop}{'.'.join(map(str, lv))} "
                    f"and {uop}{'.'.join(map(str, uv))})"
                )
    return None


@dataclass
class LocalPythonProject:
    """Description of a local Python package to install into ``/opt/venv``."""

    name: str
    path: str
    editable: bool = False
    no_build_isolation: bool = False
    dependencies: list[str] = field(default_factory=list)
    build_requires: list[str] = field(default_factory=list)
    order: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            logger.error("boundary=inspect.venv_plan event=invalid_project_name name=%r", self.name)
            raise ValueError("LocalPythonProject.name must be a non-empty string.")
        if not isinstance(self.path, str) or not self.path.strip():
            logger.error("boundary=inspect.venv_plan event=invalid_project_path path=%r", self.path)
            raise ValueError("LocalPythonProject.path must be a non-empty string.")
        if self.order is not None and (isinstance(self.order, bool) or not isinstance(self.order, int)):
            logger.error(
                "boundary=inspect.venv_plan event=invalid_project_order name=%r order=%r",
                self.name,
                self.order,
            )
            raise ValueError("LocalPythonProject.order must be an integer or None.")
        self.name = self.name.strip()
        self.path = self.path.strip()
        self.dependencies = normalize_constraints(self.dependencies)
        self.build_requires = normalize_constraints(self.build_requires)

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> LocalPythonProject:
        return cls(
            name=str(data.get("name", "")),
            path=str(data.get("path", "")),
            editable=bool(data.get("editable", False)),
            no_build_isolation=bool(data.get("no_build_isolation", False)),
            dependencies=list(data.get("dependencies") or ()),
            build_requires=list(data.get("build_requires") or ()),
            order=data.get("order"),
        )


@dataclass
class DependencyConflict:
    """Structured conflict or warning found during multi-project planning."""

    package: str
    specs: list[tuple[str, str]]
    reason: str
    severity: str = "error"  # "error" | "warning"


@dataclass
class VenvInstallPlan:
    """Deterministic ordered install plan for one or more local Python projects."""

    ordered_projects: list[LocalPythonProject]
    constraints: list[str]
    conflicts: list[DependencyConflict]
    warnings: list[str]
    commands: list[str]

    @property
    def ok(self) -> bool:
        return not any(c.severity == "error" for c in self.conflicts)


def read_local_pyproject_meta(repo: Path) -> tuple[list[str], list[str]]:
    """Statically read ``(dependencies, build_requires)`` from ``pyproject.toml``."""
    path = Path(repo) / "pyproject.toml"
    if not path.is_file():
        return [], []
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        logger.warning(
            "boundary=inspect.venv_plan event=pyproject_read_failed path=%s error=%s "
            'hint="Fix pyproject.toml syntax so dependencies can be statically inspected"',
            path,
            exc,
        )
        return [], []
    deps: list[str] = []
    build_reqs: list[str] = []
    project = data.get("project")
    if isinstance(project, dict) and isinstance(project.get("dependencies"), list):
        deps = [d for d in project["dependencies"] if isinstance(d, str)]
    build_sys = data.get("build-system")
    if isinstance(build_sys, dict) and isinstance(build_sys.get("requires"), list):
        build_reqs = [r for r in build_sys["requires"] if isinstance(r, str)]
    return normalize_constraints(deps), normalize_constraints(build_reqs)


def project_install_cmd(
    project: LocalPythonProject,
    *,
    constraints_path: str | None = None,
) -> str:
    """Render a deterministic ``pip install`` command for a local project."""
    parts = ["pip", "install"]
    if project.no_build_isolation:
        parts.append("--no-build-isolation")
    if constraints_path:
        parts.extend(["-c", constraints_path])
    if project.editable:
        parts.extend(["-e", project.path])
    else:
        parts.append(project.path)
    return " ".join(shlex.quote(tok) for tok in parts)


def order_local_projects(
    projects: Sequence[LocalPythonProject],
) -> tuple[list[LocalPythonProject], list[str]]:
    """Sort projects by explicit ``order``, then internal dependency edges (stable)."""
    warnings: list[str] = []
    if len(projects) <= 1:
        return list(projects), warnings

    # First honor explicit order (items with order=None follow in input order).
    base = [
        p
        for _, p in sorted(
            enumerate(projects),
            key=lambda item: (
                0 if item[1].order is not None else 1,
                item[1].order if item[1].order is not None else 0,
                item[0],
            ),
        )
    ]

    key_to_idx = {normalize_pkg_key(p.name): idx for idx, p in enumerate(base)}
    # Build prerequisite map ONLY among unordered projects or explicit-respecting edges.
    prereqs: dict[int, set[int]] = {i: set() for i in range(len(base))}
    for i, proj in enumerate(base):
        for dep in proj.dependencies:
            dep_key = normalize_pkg_key(dep)
            j = key_to_idx.get(dep_key)
            if j is not None and j != i:
                # Never invert an explicit ordering supplied by the caller.
                if (
                    proj.order is not None
                    and base[j].order is not None
                    and base[j].order > proj.order
                ):
                    warnings.append(
                        f"Explicit order places '{proj.name}' before its dependency '{base[j].name}'."
                    )
                    logger.warning(
                        "boundary=inspect.venv_plan event=order_inversion project=%s dependency=%s "
                        'hint="Adjust explicit order fields so dependencies install first"',
                        proj.name,
                        base[j].name,
                    )
                    continue
                prereqs[i].add(j)

    ordered_idx: list[int] = []
    remaining = list(range(len(base)))
    while remaining:
        ready = [i for i in remaining if not (prereqs[i] & set(remaining))]
        if not ready:
            cycle_names = ", ".join(base[i].name for i in remaining)
            warnings.append(
                f"Cyclic local dependency detected among: {cycle_names}; falling back to input order."
            )
            logger.warning(
                "boundary=inspect.venv_plan event=dependency_cycle_fallback projects=%s "
                'hint="Break the circular dependency or specify explicit order values"',
                cycle_names,
            )
            ordered_idx.extend(remaining)
            break
        pick = ready[0]
        ordered_idx.append(pick)
        remaining.remove(pick)

    return [base[i] for i in ordered_idx], warnings


def detect_dependency_conflicts(
    ordered_projects: Sequence[LocalPythonProject],
    *,
    constraints: Sequence[str] = (),
    preinstalled_packages: Sequence[str] = (),
) -> list[DependencyConflict]:
    """Check overlapping/contradictory bounds and missing build-isolation deps."""
    conflicts: list[DependencyConflict] = []
    specs_by_pkg: dict[str, list[tuple[str, str]]] = {}
    clauses_by_pkg: dict[str, list[tuple[int, ...]] | list[tuple[str, tuple[int, ...]]]] = {}

    for c in normalize_constraints(constraints):
        key, clauses = _split_spec(c)
        if not key:
            continue
        specs_by_pkg.setdefault(key, []).append(("constraints", c))
        if clauses:
            clauses_by_pkg.setdefault(key, []).extend(clauses)

    for proj in ordered_projects:
        for dep in proj.dependencies:
            key, clauses = _split_spec(dep)
            if not key:
                continue
            specs_by_pkg.setdefault(key, []).append((proj.name, dep))
            if clauses:
                clauses_by_pkg.setdefault(key, []).extend(clauses)

    for pkg_key, clauses in clauses_by_pkg.items():
        if len(clauses) < 2:
            continue
        reason = _bound_conflict_reason(clauses)  # type: ignore[arg-type]
        if reason:
            logger.error(
                "boundary=inspect.venv_plan event=dependency_conflict package=%s reason=%s "
                'hint="Align conflicting bounds in pip_constraints and project dependencies"',
                pkg_key,
                reason,
            )
            conflicts.append(
                DependencyConflict(
                    package=pkg_key,
                    specs=specs_by_pkg.get(pkg_key, []),
                    reason=reason,
                    severity="error",
                )
            )

    available = {normalize_pkg_key(p) for p in preinstalled_packages}
    for proj in ordered_projects:
        if proj.no_build_isolation:
            for req in proj.build_requires:
                req_key = normalize_pkg_key(req)
                if req_key and req_key not in available:
                    logger.warning(
                        "boundary=inspect.venv_plan event=missing_build_isolation_dep "
                        "project=%s package=%s req=%s "
                        'hint="Add build dependency to pip_packages before --no-build-isolation"',
                        proj.name,
                        req_key,
                        req,
                    )
                    conflicts.append(
                        DependencyConflict(
                            package=req_key,
                            specs=[(proj.name, req)],
                            reason=(
                                f"missing build-isolation requirement '{req}' for "
                                f"'{proj.name}' (--no-build-isolation)"
                            ),
                            severity="warning",
                        )
                    )
        available.add(normalize_pkg_key(proj.name))
        for dep in proj.dependencies:
            dk = normalize_pkg_key(dep)
            if dk:
                available.add(dk)

    return conflicts


def build_venv_install_plan(
    projects: Sequence[LocalPythonProject],
    *,
    constraints: Sequence[str] = (),
    preinstalled_packages: Sequence[str] = (),
    constraints_path: str | None = None,
) -> VenvInstallPlan:
    """Create a validated, deterministically ordered local-project install plan."""
    ordered, warnings = order_local_projects(projects)
    norm_constraints = normalize_constraints(constraints)
    conflicts = detect_dependency_conflicts(
        ordered,
        constraints=norm_constraints,
        preinstalled_packages=preinstalled_packages,
    )
    commands = [
        project_install_cmd(proj, constraints_path=constraints_path)
        for proj in ordered
    ]
    return VenvInstallPlan(
        ordered_projects=ordered,
        constraints=norm_constraints,
        conflicts=conflicts,
        warnings=warnings,
        commands=commands,
    )


def diagnose_editable_failure(project: LocalPythonProject, output: str) -> list[str]:
    """Return actionable diagnostic hints for editable / ``--no-build-isolation`` failures."""
    hints: list[str] = []
    seen_mods: set[str] = set()
    for match in _MODULE_MISSING_RX.finditer(output):
        top = match.group(1).split(".")[0]
        if top not in seen_mods:
            seen_mods.add(top)
            pip_name = MODULE_TO_PIP.get(top, top)
            if project.no_build_isolation:
                hints.append(
                    f"Pre-install build dependency '{pip_name}' (for module '{top}') "
                    f"in /opt/venv before running --no-build-isolation on '{project.name}'."
                )
            else:
                hints.append(
                    f"Missing module '{top}' while installing '{project.name}' "
                    f"(pip candidate: '{pip_name}')."
                )
    if re.search(r"invalid command ['\"]?editable_wheel|PEP 660|not editable", output, re.IGNORECASE):
        hints.append(
            f"Upgrade setuptools/build backend in /opt/venv to support editable installs for '{project.name}'."
        )
    if re.search(r"ResolutionImpossible|conflicting dependencies|No matching distribution found", output, re.IGNORECASE):
        hints.append(
            f"Dependency conflict or missing wheel while installing '{project.name}'; "
            "review constraints and install order."
        )
    if re.search(r"Permission denied", output, re.IGNORECASE):
        hints.append(
            f"Permission denied while installing '{project.name}' into /opt/venv; verify venv/source ownership."
        )
    return hints


def safe_python_paths(
    *,
    python: bool,
    python_version: str,
    install_cmd: str,
    repo_python_paths: Sequence[str],
    pip_installed: bool,
    editable: bool = False,
    explicit_python_path: bool = False,
) -> list[str]:
    """Return ``PYTHONPATH`` entries without shadowing pip-installed wheels.

    When a project is installed into ``/opt/venv`` via ``pip install`` (standard
    or editable) and the user did not explicitly set ``python_path``, repo source
    directories are omitted so imports resolve to ``/opt/venv`` instead of raw
    source trees (preventing shadowing and pip "Not uninstalling ... at /app/repo"
    warnings).
    """
    paths: list[str] = []
    if python and install_cmd:
        paths += [
            f"/usr/local/lib/python{python_version}/site-packages",
            f"/usr/local/lib64/python{python_version}/site-packages",
        ]
    include_repo_paths = explicit_python_path or not (pip_installed or editable)
    if include_repo_paths:
        for p in repo_python_paths:
            if p not in paths:
                paths.append(p)
    return paths
