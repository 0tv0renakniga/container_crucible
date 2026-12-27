from __future__ import annotations

from forge.inspect.detect import detect_project, scan_python
from forge.inspect.diagnose import command_action, diagnose

__all__ = [
    "command_action",
    "detect_project",
    "diagnose",
    "scan_python",
]
