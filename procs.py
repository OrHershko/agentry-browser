"""Cross-platform process helpers (Linux, macOS, Windows). No shell is ever used."""
from __future__ import annotations

import os
import signal
import socket
import subprocess
import time
from pathlib import Path
from typing import Dict, List, Optional

IS_WINDOWS = os.name == "nt"
_CREATE_NO_WINDOW = 0x08000000
_CREATE_NEW_PROCESS_GROUP = 0x00000200


def spawn(cmd: List[str], cwd: Optional[Path], env: Dict[str, str], log_path: Path, keep_stdin: bool = True) -> subprocess.Popen:
    """Start a background process in its own process group, output appended to log_path.

    keep_stdin=True gives the child a pipe this process never writes to: when this process exits (even when killed), the pipe closes
    and a child started with EXIT_WITH_PARENT=1 shuts itself down. That is the only portable "die with the parent" signal."""
    kw: Dict[str, object] = {}
    if IS_WINDOWS:
        kw["creationflags"] = _CREATE_NO_WINDOW | _CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    with open(log_path, "ab") as log:
        return subprocess.Popen(cmd, cwd=str(cwd) if cwd else None, env=env, stdin=subprocess.PIPE if keep_stdin else subprocess.DEVNULL,
                                stdout=log, stderr=log, close_fds=True, **kw)


def kill_tree(proc: subprocess.Popen, grace: float = 3.0) -> None:
    """Stop a process started by spawn() and everything it started."""
    if proc.poll() is not None:
        return
    try:
        if IS_WINDOWS:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=20, check=False)
        else:
            os.killpg(proc.pid, signal.SIGTERM)
            deadline = time.monotonic() + grace
            while proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.1)
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def port_in_use(port: int) -> bool:
    """True when something already listens on 127.0.0.1:port. TIME_WAIT leftovers are not "in use" for a listener."""
    if IS_WINDOWS:
        # bind() is no usable probe on Windows: without SO_REUSEADDR it fails on our own TIME_WAIT leftovers,
        # with SO_REUSEADDR it succeeds even over another program's listener. Only a listener accepts
        # connections, so ask the port instead.
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.settimeout(1.0)
            return s.connect_ex(("127.0.0.1", port)) == 0
        finally:
            s.close()
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)   # TIME_WAIT leftovers are not "in use" for a listener
        s.bind(("127.0.0.1", port))
        return False
    except OSError:
        return True
    finally:
        s.close()


def write_private(path: Path, text: str) -> None:
    """Write a small secret file readable by this OS user only (POSIX mode 0600; Windows: the user's profile ACL)."""
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
