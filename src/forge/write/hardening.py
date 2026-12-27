from __future__ import annotations

import re
import shlex
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

_USERNAME_RX = re.compile(r"^[a-z_][a-z0-9_-]*$")
_SAFE_PATH_RX = re.compile(r"^/[A-Za-z0-9._/\-]+$")
_MODE_RX = re.compile(r"^[0-7]{3,4}$")
_OWNER_RX = re.compile(r"^[a-z0-9_][a-z0-9_-]*(?::[a-z0-9_][a-z0-9_-]*)?$")


@dataclass
class PermissionRule:
    """Validated ``chown``/``chmod`` directive applied inside the final Containerfile."""

    path: str
    mode: str | None = None
    owner: str | None = None
    recursive: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.path, str) or not self.path.strip():
            raise ValueError("PermissionRule.path must be a non-empty absolute path.")
        p = self.path.strip()
        if p == "/" or not _SAFE_PATH_RX.match(p) or ".." in p.split("/"):
            raise ValueError(f"Unsafe PermissionRule.path: {self.path!r}")
        if not isinstance(self.recursive, bool):
            raise TypeError("PermissionRule.recursive must be a boolean.")
        if self.mode is None and self.owner is None:
            raise ValueError("PermissionRule requires at least one of 'mode' or 'owner'.")
        if self.mode is not None:
            if not isinstance(self.mode, str) or not _MODE_RX.match(self.mode.strip()):
                raise ValueError(f"Invalid octal PermissionRule.mode: {self.mode!r}")
            self.mode = self.mode.strip()
        if self.owner is not None:
            if not isinstance(self.owner, str) or not _OWNER_RX.match(self.owner.strip()):
                raise ValueError(f"Invalid PermissionRule.owner: {self.owner!r}")
            self.owner = self.owner.strip()
        self.path = p

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> PermissionRule:
        return cls(
            path=str(data.get("path", "")),
            mode=data.get("mode"),
            owner=data.get("owner"),
            recursive=data.get("recursive", True),
        )


@dataclass
class HardeningOptions:
    """Optional container hardening settings for rendered Containerfiles."""

    non_root_user: str | None = None
    uid: int = 10001
    gid: int = 10001
    drop_caps: bool = False
    read_only_rootfs: bool = False
    clean_caches: bool = True
    permissions: list[PermissionRule] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.non_root_user is not None:
            if not isinstance(self.non_root_user, str) or not _USERNAME_RX.match(
                self.non_root_user
            ):
                raise ValueError(f"Invalid non_root_user: {self.non_root_user!r}")
            for field_name, val in (("uid", self.uid), ("gid", self.gid)):
                if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
                    raise ValueError(f"HardeningOptions.{field_name} must be a positive int.")
        self.permissions = list(self.permissions)

    @classmethod
    def from_config(cls, cfg: Mapping[str, Any]) -> HardeningOptions | None:
        """Build hardening options from config mapping, or ``None`` if unconfigured."""
        has_any = any(
            cfg.get(k) is not None
            for k in ("runtime_user", "permissions", "drop_caps", "read_only_rootfs", "clean_caches")
        )
        if not has_any:
            return None

        raw_user = cfg.get("runtime_user")
        non_root_user: str | None = None
        uid = 10001
        gid = 10001
        if isinstance(raw_user, str):
            non_root_user = raw_user.strip() or None
        elif isinstance(raw_user, Mapping):
            name = raw_user.get("name")
            if name is not None:
                non_root_user = str(name).strip() or None
            if raw_user.get("uid") is not None:
                uid = raw_user["uid"]
            if raw_user.get("gid") is not None:
                gid = raw_user["gid"]
        elif raw_user is not None:
            raise TypeError("'runtime_user' must be a username string or mapping.")

        raw_perms = cfg.get("permissions") or ()
        if not isinstance(raw_perms, Sequence) or isinstance(raw_perms, (str, bytes)):
            raise TypeError("'permissions' must be a list of rule mappings.")
        perms = [
            item if isinstance(item, PermissionRule) else PermissionRule.from_mapping(item)
            for item in raw_perms
        ]

        return cls(
            non_root_user=non_root_user,
            uid=uid,
            gid=gid,
            drop_caps=bool(cfg.get("drop_caps", False)),
            read_only_rootfs=bool(cfg.get("read_only_rootfs", False)),
            clean_caches=bool(cfg.get("clean_caches", True)),
            permissions=perms,
        )


def cache_cleanup_suffix(opts: HardeningOptions | None) -> str:
    """Return shell suffix to purge package manager caches when enabled."""
    if opts is None or opts.clean_caches:
        return " && dnf clean all"
    return ""


def create_user_directive(
    opts: HardeningOptions | None,
    *,
    chown_paths: tuple[str, ...] = ("/app",),
) -> str | None:
    """Emit ``groupadd``/``useradd`` + default ``chown`` instruction when non-root is set."""
    if opts is None or opts.non_root_user is None:
        return None
    user = opts.non_root_user
    targets = " ".join(chown_paths)
    return (
        f"RUN groupadd --gid {opts.gid} {user} "
        f"&& useradd --uid {opts.uid} --gid {opts.gid} --create-home --shell /bin/bash {user} "
        f"&& chown -R {opts.uid}:{opts.gid} {targets}"
    )


def switch_user_directive(opts: HardeningOptions | None) -> str | None:
    """Emit ``USER <uid>:<gid>`` instruction when non-root is set."""
    if opts is None or opts.non_root_user is None:
        return None
    return f"USER {opts.uid}:{opts.gid}"


def user_directives(
    opts: HardeningOptions | None,
    *,
    chown_paths: tuple[str, ...] = ("/app",),
) -> list[str]:
    """Emit group/user creation and ``USER`` directives for non-root execution."""
    create = create_user_directive(opts, chown_paths=chown_paths)
    switch = switch_user_directive(opts)
    if create is None or switch is None:
        return []
    return [create, switch]


def permission_directives(rules: Sequence[PermissionRule]) -> list[str]:
    """Emit a single chained ``RUN`` directive for explicit ``chown``/``chmod`` rules."""
    cmds: list[str] = []
    for rule in rules:
        flag = "-R " if rule.recursive else ""
        qpath = shlex.quote(rule.path)
        if rule.owner is not None:
            cmds.append(f"chown {flag}{shlex.quote(rule.owner)} {qpath}")
        if rule.mode is not None:
            cmds.append(f"chmod {flag}{shlex.quote(rule.mode)} {qpath}")
    if not cmds:
        return []
    return ["RUN " + " && ".join(cmds)]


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
