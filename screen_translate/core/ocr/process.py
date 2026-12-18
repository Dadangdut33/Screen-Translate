"""Cancellable child processes with bounded waits and no visible Windows console."""

from __future__ import annotations

import logging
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

logger = logging.getLogger(__name__)

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_UV_PY_JUNCTION_RE = re.compile(r"^(cpython-\d+\.\d+)-(.+)$", re.IGNORECASE)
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


def _safe_resolve(path: Path) -> Path:
    try:
        return path.resolve()
    except OSError:
        return path


def _parse_patch_key(patch_text: str) -> tuple[int, ...] | None:
    if not patch_text:
        return None
    parts = patch_text.split(".")
    nums: list[int] = []
    for part in parts:
        if not part.isdigit():
            return None
        nums.append(int(part))
    return tuple(nums)


def _resolve_python_in_home(home_dir: str) -> Path | None:
    if not home_dir:
        return None
    home_path = Path(home_dir)
    # 1. Resolved path inside home_dir
    try:
        resolved_py = (home_path / "python.exe").resolve()
        if resolved_py.is_file():
            return resolved_py
    except OSError:
        pass
    # 2. Unresolved path inside home_dir
    try:
        direct_py = home_path / "python.exe"
        if direct_py.is_file():
            return direct_py
    except OSError:
        pass
    # 3. Direct junction/symlink readlink fallback
    try:
        link_target = os.readlink(home_dir)
        if link_target.startswith("\\\\?\\"):
            link_target = link_target[4:]
        target_py = Path(link_target) / "python.exe"
        if target_py.is_file():
            return _safe_resolve(target_py)
    except OSError:
        pass
    # 4. Scan sibling concrete uv python directories (bypassing directory junction)
    match = _UV_PY_JUNCTION_RE.match(home_path.name)
    if match:
        prefix, suffix = match.group(1), match.group(2)
        head_prefix = f"{prefix}."
        tail_suffix = f"-{suffix}"
        candidates: list[tuple[tuple[int, ...], Path]] = []
        try:
            for entry in home_path.parent.iterdir():
                name = entry.name
                if not (name.lower().startswith(head_prefix.lower()) and name.lower().endswith(tail_suffix.lower())):
                    continue
                patch_part = name[len(head_prefix) : len(name) - len(tail_suffix)]
                patch_key = _parse_patch_key(patch_part)
                if patch_key is None:
                    continue
                try:
                    py_candidate = entry / "python.exe"
                    if py_candidate.is_file():
                        candidates.append((patch_key, py_candidate))
                except OSError:
                    continue
        except OSError:
            return None
        if candidates:
            candidates.sort(key=lambda item: item[0], reverse=True)
            return _safe_resolve(candidates[0][1])
    return None


def _resolve_windows_venv_base(venv_python: Path) -> tuple[Path, Path, Path] | None:
    """Resolve ``(base_python, venv_dir, site_packages)`` for a Windows uv/venv interpreter.

    Bypassing ``<venv>/Scripts/python.exe`` avoids ``uv trampoline`` spawn failures
    (``os error 2``) when launched from restricted installer/UAC tokens.
    """
    if os.name != "nt":
        return None
    venv_dir = venv_python.parent.parent
    cfg_path = venv_dir / "pyvenv.cfg"
    site_pkg_raw = venv_dir / "Lib" / "site-packages"
    site_pkg = _safe_resolve(site_pkg_raw)
    try:
        has_cfg = cfg_path.is_file()
    except OSError:
        has_cfg = False
    if not has_cfg:
        logger.debug("Cannot bypass uv trampoline: missing pyvenv.cfg at %s", cfg_path)
        return None
    try:
        has_site = site_pkg.is_dir()
    except OSError:
        has_site = False
    if not has_site:
        try:
            has_site = site_pkg_raw.is_dir()
        except OSError:
            has_site = False
        if has_site:
            site_pkg = site_pkg_raw
        else:
            logger.debug("Cannot bypass uv trampoline: missing site-packages at %s", site_pkg)
            return None
    try:
        home_dir = ""
        base_executable = ""
        for raw_line in cfg_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if "=" not in raw_line:
                continue
            k, v = raw_line.split("=", 1)
            key = k.strip().lower()
            val = v.strip()
            if key == "home" and not home_dir:
                home_dir = val
            elif key == "base-executable" and not base_executable:
                base_executable = val
        if not home_dir and not base_executable:
            logger.debug("Cannot bypass uv trampoline: pyvenv.cfg missing home and base-executable (%s)", cfg_path)
            return None
        real_py = _resolve_python_in_home(home_dir)
        if real_py is None and base_executable:
            base_exe_path = Path(base_executable)
            for candidate in (_safe_resolve(base_exe_path), base_exe_path):
                try:
                    if candidate.is_file():
                        real_py = candidate
                        break
                except OSError:
                    continue
            if real_py is None:
                real_py = _resolve_python_in_home(str(base_exe_path.parent))
        if real_py is not None:
            return real_py, _safe_resolve(venv_dir), site_pkg
        logger.debug(
            "Cannot bypass uv trampoline: python.exe not resolved (home=%r, base_executable=%r)",
            home_dir,
            base_executable,
        )
    except OSError as exc:
        logger.debug("Cannot bypass uv trampoline: error reading %s (%s)", cfg_path, exc)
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
        logger.debug("Using venv python directly: %s", venv_python)
        return [str(venv_python), "-u", str(script), *script_args], clean_worker_env(base_env)
    real_py, venv_dir, site_pkg = resolved
    logger.debug("Resolved Windows venv worker: base=%s venv=%s", real_py, venv_dir)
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
        logger.debug("Using venv python directly: %s", venv_python)
        return [str(venv_python), "-c", code, *script_args], clean_worker_env(base_env)
    real_py, venv_dir, site_pkg = resolved
    logger.debug("Resolved Windows venv worker: base=%s venv=%s", real_py, venv_dir)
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
        self.started_at: float = time.monotonic()
        self.last_used_at: float = self.started_at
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
        self.last_used_at = time.monotonic()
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
