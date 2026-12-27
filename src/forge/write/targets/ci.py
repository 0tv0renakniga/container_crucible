from __future__ import annotations

from collections.abc import Mapping, Sequence

from forge.write.targets.base import TargetSpec

_DEFAULT_CI_PACKAGES = ("git",)
_DEFAULT_CI_ENV = {
    "CI": "true",
    "PIP_NO_CACHE_DIR": "1",
    "PYTHONDONTWRITEBYTECODE": "1",
}


def ci_target(
    *,
    extra_packages: Sequence[str] = (),
    pip_constraints: Sequence[str] = (),
    env: Mapping[str, str] | None = None,
    entrypoint: Sequence[str] | None = None,
) -> TargetSpec:
    """Build a :class:`TargetSpec` tuned for GitHub Actions / CI runners."""
    merged_env = dict(_DEFAULT_CI_ENV)
    if env:
        merged_env.update(env)
    return TargetSpec(
        name="ci",
        extra_packages=[*_DEFAULT_CI_PACKAGES, *extra_packages],
        pip_constraints=list(pip_constraints),
        env=merged_env,
        entrypoint=list(entrypoint) if entrypoint is not None else None,
    )
