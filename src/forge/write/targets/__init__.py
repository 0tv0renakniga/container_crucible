from __future__ import annotations

from forge.write.targets.airflow import airflow_target
from forge.write.targets.base import TargetSpec
from forge.write.targets.ci import ci_target

__all__ = [
    "TargetSpec",
    "airflow_target",
    "ci_target",
]
