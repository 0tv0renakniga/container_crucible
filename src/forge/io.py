from __future__ import annotations

import shlex
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Self, TextIO


@dataclass
class SessionIO:
    """Injectable output and subprocess streaming bound to explicit paths.

    No module-global log handle is used. Relative ``log_path`` values are
    resolved under ``work_dir`` so callers never write unexpectedly to CWD.
    """

    work_dir: Path = field(default_factory=Path.cwd)
    log_path: Path | None = None
    echo: bool = True
    _log_fh: TextIO | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        self.work_dir = Path(self.work_dir)
        if self.log_path is not None:
            lp = Path(self.log_path)
            self.log_path = lp if lp.is_absolute() else self.work_dir / lp

    def __enter__(self) -> Self:
        if self.log_path is not None:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self._log_fh = self.log_path.open("w", encoding="utf-8", errors="replace")
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def close(self) -> None:
        """Close the open log stream, if managed via context manager."""
        if self._log_fh is not None:
            self._log_fh.close()
            self._log_fh = None

    def _write_log(self, text: str) -> None:
        if self._log_fh is not None:
            self._log_fh.write(text)
            self._log_fh.flush()
            return
        if self.log_path is not None:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8", errors="replace") as fh:
                fh.write(text)

    def say(self, msg: str, echo: bool | None = None) -> None:
        """Emit a section banner to stdout (when echoing) and the log file."""
        line = f"\n>>> {msg}"
        should_echo = self.echo if echo is None else echo
        if should_echo:
            print(line, flush=True)
        self._write_log(line + "\n")

    def stream(
        self,
        cmd: Sequence[str],
        echo: bool | None = None,
        cwd: Path | None = None,
    ) -> tuple[int, str]:
        """Run ``cmd``, stream output live, return ``(returncode, full_output)``."""
        if not cmd:
            return 127, "empty command"
        cmd_list = list(cmd)
        header = (
            "$ "
            + " ".join(shlex.quote(c) for c in cmd_list[:6])
            + (" ..." if len(cmd_list) > 6 else "")
        )
        should_echo = self.echo if echo is None else echo
        if should_echo:
            print(header, flush=True)
        self._write_log(header + "\n")

        try:
            proc = subprocess.Popen(
                cmd_list,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                errors="replace",
                cwd=cwd,
            )
        except OSError as exc:
            return 127, str(exc)

        buf: list[str] = []
        with proc:
            if proc.stdout is not None:
                for line in proc.stdout:
                    if should_echo:
                        sys.stdout.write(line)
                        sys.stdout.flush()
                    self._write_log(line)
                    buf.append(line)
            rc = proc.wait()
        return rc, "".join(buf)
