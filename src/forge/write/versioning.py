from __future__ import annotations

import re
import shlex
from collections.abc import Sequence

NUMPY_COMPAT_PIN = "numpy<2"
_PKG_NAME_RX = re.compile(r"[<>=!~;\[\s]")


def _pkg_key(spec: str) -> str:
    """Normalize a requirement specifier to its lowercase distribution key."""
    return _PKG_NAME_RX.split(spec.strip(), maxsplit=1)[0].lower().replace("_", "-")


def normalize_constraints(constraints: Sequence[str] | None) -> list[str]:
    """Strip blanks and deduplicate pip constraint specifiers in order."""
    if not constraints:
        return []
    result: list[str] = []
    seen: set[str] = set()
    for raw in constraints:
        item = raw.strip()
        if item and item not in seen:
            seen.add(item)
            result.append(item)
    return result


def merge_constraints(base: Sequence[str], extra: Sequence[str]) -> list[str]:
    """Merge constraint lists, letting ``extra`` replace pins for matching packages."""
    ordered_keys: list[str] = []
    mapping: dict[str, str] = {}
    for item in [*normalize_constraints(base), *normalize_constraints(extra)]:
        key = _pkg_key(item)
        if not key:
            continue
        if key not in mapping:
            ordered_keys.append(key)
        mapping[key] = item
    return [mapping[k] for k in ordered_keys]


def apply_numpy_compat_pin(
    constraints: Sequence[str],
    *,
    numpy_compat_failed: bool = False,
) -> list[str]:
    """Add ``numpy<2`` when compatibility checks fail and no numpy pin is present."""
    normalized = normalize_constraints(constraints)
    if not numpy_compat_failed:
        return normalized
    if any(_pkg_key(c) == "numpy" for c in normalized):
        return normalized
    return [*normalized, NUMPY_COMPAT_PIN]


def format_constraints_file(constraints: Sequence[str]) -> str:
    """Render a newline-terminated pip constraints file body."""
    normalized = normalize_constraints(constraints)
    if not normalized:
        return ""
    return "\n".join(normalized) + "\n"


def pip_install_cmd(
    pkgs: Sequence[str],
    *,
    constraints_path: str | None = None,
) -> str:
    """Build a sequential ``pip install`` command (sdists may need earlier deps)."""
    if not pkgs:
        return ""
    suffix = f" -c {shlex.quote(constraints_path)}" if constraints_path else ""
    return " && ".join(f"pip install{suffix} {shlex.quote(p)}" for p in pkgs)
