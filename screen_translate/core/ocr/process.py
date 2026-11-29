"""Cancellable child processes with bounded waits and no visible Windows console."""

from __future__ import annotations

import os
import queue
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Iterator

from .base import OCRError


class ManagedProcess:
    def __init__(self, command: list[str], *, env: dict[str, str] | None = None) -> None:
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
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            start_new_session=os.name != "nt",
        )
        self.lines: queue.Queue[str | None] = queue.Queue()
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()

    def _read(self) -> None:
        assert self.process.stdout is not None
        try:
            for line in self.process.stdout:
                self.lines.put(line.rstrip())
        except (OSError, ValueError):
            # The owner can close the pipe during cancellation/teardown.
            pass
        finally:
            self.lines.put(None)

    def send(self, line: str) -> None:
        if self.process.poll() is not None or self.process.stdin is None:
            raise OCRError("OCR worker stopped. Retry the operation to restart it.")
        self.process.stdin.write(line + "\n")
        self.process.stdin.flush()

    def receive(self, cancel: threading.Event, timeout: float) -> Iterator[str]:
        deadline = time.monotonic() + timeout
        while True:
            if cancel.is_set():
                self.stop()
                raise OCRError("OCR operation cancelled.")
            if time.monotonic() > deadline:
                self.stop()
                raise OCRError("OCR operation timed out. Check the connection or increase the OCR timeout.")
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
                        creationflags=subprocess.CREATE_NO_WINDOW,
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
                stream.close()


def run_command(
    command: list[str], cancel: threading.Event, progress: Callable[[str], None],
    *, env: dict[str, str] | None = None,
) -> None:
    """Run installation/check commands off-thread; show bounded diagnostic output."""
    child = ManagedProcess(command, env=env)
    last_lines: list[str] = []
    last_update = 0.0
    try:
        for line in child.receive(cancel, 1800):
            last_lines = [*last_lines[-9:], line]
            if time.monotonic() - last_update > 0.3:
                progress(line[-300:])
                last_update = time.monotonic()
        code = child.process.wait(timeout=5)
        if code:
            raise OCRError("OCR runtime setup failed:\n" + "\n".join(last_lines))
    finally:
        child.stop()
