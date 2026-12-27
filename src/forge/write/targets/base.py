from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class TargetSpec:
    """Deployment target specification layered onto a rendered Containerfile."""

    name: str
    extra_packages: list[str] = field(default_factory=list)
    pip_constraints: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    entrypoint: list[str] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("TargetSpec.name must be a non-empty string.")
        self.name = self.name.strip()
        self.extra_packages = list(dict.fromkeys(self.extra_packages))
        self.pip_constraints = [c.strip() for c in self.pip_constraints if c and c.strip()]
        self.env = dict(self.env)
        if self.entrypoint is not None:
            if not self.entrypoint or not all(isinstance(p, str) and p for p in self.entrypoint):
                raise ValueError("TargetSpec.entrypoint must be a non-empty list of strings.")
            self.entrypoint = list(self.entrypoint)
