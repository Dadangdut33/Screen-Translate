"""Cancellable child processes with bounded waits and no visible Windows console."""

from __future__ import annotations

import os
import queue
import re
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from .base import OCRError

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_PARENT_PYTHON_ENV_VARS = (
    "PYTHONHOME",
    "PYTHONPATH",
    "PYTHONSTARTUP",
    "PYTHONNOUSERSITE",
    "_MEIPASS2",
    "__COMPAT_LAYER",
)


def clean_worker_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Return a copy of *base_env* stripped of parent/frozen Python env overrides."""
    env = dict(base_env) if base_env is not None else dict(os.environ)
    for var in _PARENT_PYTHON_ENV_VARS:
        env.pop(var, None)
    return env


def _resolve_windows_venv_base(venv_python: Path) -> tuple[Path, Path, Path] | None:
    """Resolve ``(base_python, venv_dir, site_packages)`` for a Windows uv/venv interpreter.

    Bypassing ``<venv>/Scripts/python.exe`` avoids ``uv trampoline`` spawn failures
    (``os error 2``) when launched from restricted installer/UAC tokens.
    """
    if os.name != "nt":
        return None
    venv_dir = venv_python.parent.parent
    cfg_path = venv_dir / "pyvenv.cfg"
    site_pkg = (venv_dir / "Lib" / "site-packages").resolve()
    if not cfg_path.is_file() or not site_pkg.is_dir():
        return None
    try:
        home_dir = ""
        for raw_line in cfg_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if "=" not in raw_line:
                continue
            k, v = raw_line.split("=", 1)
            if k.strip().lower() == "home":
                home_dir = v.strip()
                break
        if not home_dir:
            return None
        real_py = (Path(home_dir) / "python.exe").resolve()
        if real_py.is_file():
            return real_py, venv_dir.resolve(), site_pkg
    except OSError:
        return None
    return None


def _venv_runtime_env(
    venv_dir: Path,
    real_py: Path,
    base_env: dict[str, str] | None = None,
) -> dict[str, str]:
    env = clean_worker_env(base_env)
    env["VIRTUAL_ENV"] = str(venv_dir)
    extra_bins = f"{venv_dir / 'Scripts'}{os.pathsep}{real_py.parent}"
    existing_path = env.get("PATH", "")
    env["PATH"] = f"{extra_bins}{os.pathsep}{existing_path}" if existing_path else extra_bins
    return env


def venv_worker_command(
    venv_python: Path,
    script: Path,
    *script_args: str,
    base_env: dict[str, str] | None = None,
) -> tuple[list[str], dict[str, str]]:
    """Build ``(cmd, env)`` to execute *script* in an isolated runtime without uv trampoline issues."""
    resolved = _resolve_windows_venv_base(venv_python)
    if resolved is None:
        return [str(venv_python), "-u", str(script), *script_args], clean_worker_env(base_env)
    real_py, venv_dir, site_pkg = resolved
    bootstrap = (
        "import runpy, site, sys; "
        f"venv = {str(venv_dir)!r}; "
        "sys.prefix = sys.exec_prefix = venv; "
        f"site.addsitedir({str(site_pkg)!r}); "
        f"sys.argv = [{str(script)!r}, *sys.argv[1:]]; "
        f"runpy.run_path({str(script)!r}, run_name='__main__')"
    )
    return (
        [str(real_py), "-u", "-c", bootstrap, *script_args],
        _venv_runtime_env(venv_dir, real_py, base_env),
    )


def venv_inline_command(
    venv_python: Path,
    code: str,
    *script_args: str,
    base_env: dict[str, str] | None = None,
) -> tuple[list[str], dict[str, str]]:
    """Build ``(cmd, env)`` to execute inline Python *code* in an isolated runtime."""
    resolved = _resolve_windows_venv_base(venv_python)
    if resolved is None:
        return [str(venv_python), "-c", code, *script_args], clean_worker_env(base_env)
    real_py, venv_dir, site_pkg = resolved
    prefix_setup = (
        "import site, sys\n"
        f"sys.prefix = sys.exec_prefix = {str(venv_dir)!r}\n"
        f"site.addsitedir({str(site_pkg)!r})\n"
    )
    return (
        [str(real_py), "-c", prefix_setup + code, *script_args],
        _venv_runtime_env(venv_dir, real_py, base_env),
    )


def _directory_size_bytes(path: Path) -> int:
    """Best-effort total size in bytes of files under *path* (non-blocking, skips errors)."""
    total = 0
    try:
        stack = [path]
        while stack:
            current = stack.pop()
            try:
                with os.scandir(current) as it:
                    for entry in it:
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                stack.append(Path(entry.path))
                            elif entry.is_file(follow_symlinks=False):
                                total += entry.stat(follow_symlinks=False).st_size
                        except OSError:
                            continue
            except OSError:
                continue
    except OSError:
        return total
    return total


def _format_elapsed(seconds: float) -> str:
    mins, secs = divmod(max(0, int(seconds)), 60)
    return f"{mins:02d}:{secs:02d}"


class ManagedProcess:
    def __init__(
        self,
        command: list[str],
        *,
        env: dict[str, str] | None = None,
        label: str = "OCR",
    ) -> None:
        self.label = label
        self.process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
            creationflags=int(getattr(subprocess, "CREATE_NO_WINDOW", 0)) if os.name == "nt" else 0,
            start_new_session=os.name != "nt",
        )
        self.lines: queue.Queue[str | None] = queue.Queue()
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()

    def _read(self) -> None:
        assert self.process.stdout is not None
        try:
            buf: list[str] = []
            while True:
                ch = self.process.stdout.read(1)
                if not ch:
                    if buf:
                        self.lines.put("".join(buf).rstrip())
                    break
                if ch in ("\n", "\r"):
                    if buf:
                        self.lines.put("".join(buf).rstrip())
                        buf.clear()
                else:
                    buf.append(ch)
        except (OSError, ValueError):
            # The owner can close the pipe during cancellation/teardown.
            pass
        finally:
            self.lines.put(None)

    def drain_output(self, max_lines: int = 8, wait_seconds: float = 0.5) -> list[str]:
        """Drain buffered stdout/stderr lines from the reader thread."""
        if wait_seconds > 0:
            self.thread.join(timeout=wait_seconds)
        collected: list[str] = []
        while True:
            try:
                item = self.lines.get_nowait()
            except queue.Empty:
                break
            if item is None:
                break
            cleaned = item.strip()
            if cleaned:
                collected.append(cleaned)
        if max_lines > 0 and len(collected) > max_lines:
            return collected[-max_lines:]
        return collected

    def send(self, line: str) -> None:
        if self.process.poll() is not None or self.process.stdin is None:
            raise OCRError(f"{self.label} worker stopped. Retry the operation to restart it.")
        try:
            self.process.stdin.write(line + "\n")
            self.process.stdin.flush()
        except OSError as exc:
            try:
                self.process.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                pass
            tail = self.drain_output(max_lines=5, wait_seconds=0.5)
            code = self.process.poll()
            exit_info = f" (exit code {code})" if code is not None else f" ({exc})"
            detail = f" Last output: {' | '.join(tail[-3:])}" if tail else ""
            raise OCRError(
                f"{self.label} worker exited before accepting the request{exit_info}.{detail}"
            ) from exc

    def receive(self, cancel: threading.Event, timeout: float) -> Iterator[str]:
        deadline = time.monotonic() + timeout
        while True:
            if cancel.is_set():
                self.stop()
                raise OCRError(f"{self.label} operation cancelled.")
            if time.monotonic() > deadline:
                self.stop()
                raise OCRError(
                    f"{self.label} operation timed out. Check the connection or increase the {self.label} timeout."
                )
            try:
                line = self.lines.get(timeout=0.1)
            except queue.Empty:
                continue
            if line is None:
                return
            yield line

    def stop(self) -> None:
        if self.process.poll() is None:
            if os.name == "nt":
                try:
                    subprocess.run(
                        ["taskkill", "/PID", str(self.process.pid), "/T", "/F"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=int(getattr(subprocess, "CREATE_NO_WINDOW", 0)),
                        timeout=10,
                        check=False,
                    )
                except (OSError, subprocess.TimeoutExpired):
                    self.process.kill()
            else:
                try:
                    os.killpg(self.process.pid, signal.SIGTERM)  # type: ignore[attr-defined, unused-ignore]
                except ProcessLookupError:
                    pass
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
        self.thread.join(timeout=1)
        for stream in (self.process.stdin, self.process.stdout):
            if stream is not None:
                try:
                    stream.close()
                except (OSError, ValueError):
                    pass


def run_command(
    command: list[str],
    cancel: threading.Event,
    progress: Callable[[str], None],
    *,
    env: dict[str, str] | None = None,
    watch_dir: Path | str | None = None,
    label: str = "OCR",
) -> None:
    """Run installation/check commands off-thread with live output and download heartbeats."""
    child_env = {**(env if env is not None else os.environ), "NO_COLOR": "1"}
    monitored: Path | None = None
    if watch_dir is not None:
        monitored = Path(watch_dir)
    elif child_env.get("HF_HOME"):
        monitored = Path(child_env["HF_HOME"])
    elif child_env.get("UV_CACHE_DIR"):
        monitored = Path(child_env["UV_CACHE_DIR"])

    initial_bytes = _directory_size_bytes(monitored) if monitored is not None and monitored.exists() else 0
    prev_bytes = initial_bytes
    started_at = time.monotonic()
    last_heartbeat = started_at
    last_output = started_at
    last_update = 0.0
    last_lines: list[str] = []

    child = ManagedProcess(command, env=child_env, label=label)
    deadline = started_at + 1800.0
    try:
        while True:
            if cancel.is_set():
                child.stop()
                raise OCRError(f"{label} operation cancelled.")
            now = time.monotonic()
            if now > deadline:
                child.stop()
                raise OCRError(
                    f"{label} operation timed out. Check the connection or increase the {label} timeout."
                )
            try:
                raw_line = child.lines.get(timeout=0.25)
            except queue.Empty:
                # Emit a live heartbeat every 3s while a large download is silent on stdout.
                if now - last_output >= 3.0 and now - last_heartbeat >= 3.0:
                    elapsed_str = _format_elapsed(now - started_at)
                    status = f"Downloading / installing… ({elapsed_str} elapsed)"
                    if monitored is not None and monitored.exists():
                        cur_bytes = _directory_size_bytes(monitored)
                        delta_total = max(0, cur_bytes - initial_bytes)
                        delta_step = max(0, cur_bytes - prev_bytes)
                        dt = max(0.1, now - last_heartbeat)
                        prev_bytes = cur_bytes
                        if delta_total > 0:
                            mb_total = delta_total / (1024 * 1024)
                            mb_rate = (delta_step / (1024 * 1024)) / dt
                            if mb_rate >= 0.05:
                                status = (
                                    f"Downloading / installing… ({elapsed_str} elapsed · "
                                    f"+{mb_total:.1f} MB, {mb_rate:.1f} MB/s)"
                                )
                            else:
                                status = (
                                    f"Downloading / installing… ({elapsed_str} elapsed · "
                                    f"+{mb_total:.1f} MB downloaded)"
                                )
                    progress(status)
                    last_heartbeat = now
                continue

            if raw_line is None:
                break
            line = _ANSI_RE.sub("", raw_line).strip()
            if not line:
                continue
            last_output = now
            last_heartbeat = now
            last_lines = [*last_lines[-9:], line]
            if now - last_update > 0.25:
                progress(line[-300:])
                last_update = now

        code = child.process.wait(timeout=5)
        if code:
            raise OCRError(f"{label} runtime setup failed:\n" + "\n".join(last_lines))
    finally:
        child.stop()
