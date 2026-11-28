"""In-memory sudo / root session manager for PineIDE (never persists password to disk)."""

from __future__ import annotations

import os
import subprocess
import threading
from typing import Optional, Tuple


MAX_OUTPUT_CHARS = 16000


class SudoSession:
    """Validates and holds a user-supplied sudo password strictly in memory."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._password: Optional[str] = None

    @property
    def is_unlocked(self) -> bool:
        with self._lock:
            return bool(self._password)

    def unlock(self, password: str) -> Tuple[bool, str]:
        """Verify password with `sudo -S -k -v` and hold in memory only on success."""
        if not password:
            return False, "Root password cannot be empty."
        try:
            proc = subprocess.run(
                ["sudo", "-S", "-k", "-p", "", "-v"],
                input=password + "\n",
                capture_output=True,
                text=True,
                timeout=8.0,
            )
            if proc.returncode == 0:
                with self._lock:
                    self._password = password
                return True, "Root (sudo) session unlocked for this IDE session."
            err = (proc.stderr or "").replace(password, "***").strip()
            return False, err or "Incorrect root/sudo password."
        except Exception as exc:
            return False, f"Failed to verify sudo password: {exc}"

    def lock(self) -> None:
        """Clear in-memory password and invalidate sudo credential cache."""
        with self._lock:
            self._password = None
        try:
            subprocess.run(["sudo", "-k"], capture_output=True, timeout=3.0)
        except Exception:
            pass

    def run_command(
        self,
        command: str,
        cwd: str,
        use_sudo: bool = False,
        timeout: float = 45.0,
    ) -> Tuple[int, str]:
        """Execute a bash command inside workspace `cwd`, optionally via `sudo -S`."""
        work_dir = cwd if cwd and os.path.isdir(cwd) else os.path.expanduser("~")
        if not use_sudo:
            try:
                proc = subprocess.run(
                    ["bash", "-lc", command],
                    cwd=work_dir,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                )
                combined = ((proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")).strip()
                if len(combined) > MAX_OUTPUT_CHARS:
                    combined = combined[:MAX_OUTPUT_CHARS] + "\n... [output truncated]"
                return proc.returncode, combined
            except subprocess.TimeoutExpired:
                return 124, f"Command timed out after {timeout:.0f}s."
            except Exception as exc:
                return 1, str(exc)

        with self._lock:
            pw = self._password
        if not pw:
            return 1, "Root session is locked. Tap the Root button in the top bar to enter your sudo password."

        try:
            proc = subprocess.run(
                ["sudo", "-S", "-p", "", "bash", "-lc", command],
                cwd=work_dir,
                input=pw + "\n",
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            combined = ((proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")).strip()
            combined = combined.replace(pw, "***")
            if len(combined) > MAX_OUTPUT_CHARS:
                combined = combined[:MAX_OUTPUT_CHARS] + "\n... [output truncated]"
            return proc.returncode, combined
        except subprocess.TimeoutExpired:
            return 124, f"Root command timed out after {timeout:.0f}s."
        except Exception as exc:
            return 1, str(exc).replace(pw, "***")
