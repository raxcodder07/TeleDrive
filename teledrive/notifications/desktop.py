"""Optional non-blocking desktop notifications via notify-send."""

from __future__ import annotations

import shutil
import subprocess


class Notifier:
    def __init__(self, enabled: bool = True) -> None:
        self._bin = shutil.which("notify-send") if enabled else None

    def send(self, title: str, body: str, urgency: str = "normal") -> None:
        if not self._bin:
            return
        try:
            subprocess.Popen(
                [self._bin, "--app-name=TeleDrive", f"--urgency={urgency}", title, body],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            pass
