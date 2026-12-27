from __future__ import annotations

import re
from dataclasses import dataclass

_USERNAME_RX = re.compile(r"^[a-z_][a-z0-9_-]*$")


@dataclass
class HardeningOptions:
    """Optional container hardening settings for rendered Containerfiles."""

    non_root_user: str | None = None
    uid: int = 10001
    gid: int = 10001
    drop_caps: bool = False
    read_only_rootfs: bool = False
    clean_caches: bool = True

    def __post_init__(self) -> None:
        if self.non_root_user is not None:
            if not isinstance(self.non_root_user, str) or not _USERNAME_RX.match(
                self.non_root_user
            ):
                raise ValueError(f"Invalid non_root_user: {self.non_root_user!r}")
            for field_name, val in (("uid", self.uid), ("gid", self.gid)):
                if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
                    raise ValueError(f"HardeningOptions.{field_name} must be a positive int.")


def cache_cleanup_suffix(opts: HardeningOptions | None) -> str:
    """Return shell suffix to purge package manager caches when enabled."""
    if opts is None or opts.clean_caches:
        return " && dnf clean all"
    return ""


def user_directives(opts: HardeningOptions | None, *, chown_paths: tuple[str, ...] = ("/app",)) -> list[str]:
    """Emit group/user creation and ``USER`` directives for non-root execution."""
    if opts is None or opts.non_root_user is None:
        return []
    user = opts.non_root_user
    targets = " ".join(chown_paths)
    return [
        (
            f"RUN groupadd --gid {opts.gid} {user} "
            f"&& useradd --uid {opts.uid} --gid {opts.gid} --create-home --shell /bin/bash {user} "
            f"&& chown -R {opts.uid}:{opts.gid} {targets}"
        ),
        f"USER {opts.uid}:{opts.gid}",
    ]


def runtime_guidance(opts: HardeningOptions | None) -> list[str]:
    """Emit runtime security guidance comments for dropped caps / read-only rootfs."""
    if opts is None:
        return []
    notes: list[str] = []
    if opts.drop_caps:
        notes.append("# Hardening: run with --cap-drop=ALL --security-opt=no-new-privileges")
    if opts.read_only_rootfs:
        notes.append("# Hardening: run with --read-only --tmpfs /tmp:rw,nosuid,nodev")
    return notes
