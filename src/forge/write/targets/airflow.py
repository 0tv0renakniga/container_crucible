from __future__ import annotations

from collections.abc import Mapping, Sequence

from forge.write.targets.base import TargetSpec

_DEFAULT_AIRFLOW_PACKAGES = ("ca-certificates",)
_DEFAULT_AIRFLOW_ENV = {
    "AIRFLOW__CORE__LOAD_EXAMPLES": "False",
    "PIP_NO_CACHE_DIR": "1",
}


def airflow_target(
    *,
    airflow_home: str = "/opt/airflow",
    extra_packages: Sequence[str] = (),
    pip_constraints: Sequence[str] = (),
    env: Mapping[str, str] | None = None,
    entrypoint: Sequence[str] | None = None,
) -> TargetSpec:
    """Build a :class:`TargetSpec` tuned for Apache Airflow processing images."""
    merged_env = {
        "AIRFLOW_HOME": airflow_home,
        **_DEFAULT_AIRFLOW_ENV,
    }
    if env:
        merged_env.update(env)
    return TargetSpec(
        name="airflow",
        extra_packages=[*_DEFAULT_AIRFLOW_PACKAGES, *extra_packages],
        pip_constraints=list(pip_constraints),
        env=merged_env,
        entrypoint=list(entrypoint) if entrypoint is not None else None,
    )
