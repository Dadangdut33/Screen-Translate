"""Windows UAC launch and foreground elevation checks."""

import ctypes
import json
import os
import subprocess
import sys
from ctypes import wintypes
from pathlib import Path

from screen_translate.core.os_integration import resolve_launch_command

_STARTUP_TASK_SCRIPT = """
$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [Text.UTF8Encoding]::new($false)
$request = ConvertFrom-Json -InputObject ([Console]::In.ReadToEnd())
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$taskName = 'Screen Translate elevated startup ' + $sid
if ($request.enabled) {
    $command = @{ Execute = $request.executable; WorkingDirectory = $request.directory }
    if ($request.arguments) { $command.Argument = $request.arguments }
    $action = New-ScheduledTaskAction @command
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $sid
    $principal = New-ScheduledTaskPrincipal -UserId $sid -LogonType Interactive -RunLevel Highest
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName $taskName -TaskPath '\\' -Action $action -Trigger $trigger `
        -Principal $principal -Settings $settings -Force | Out-Null
} else {
    $task = Get-ScheduledTask -TaskPath '\\' | Where-Object TaskName -eq $taskName
    if ($task) { $task | Unregister-ScheduledTask -Confirm:$false }
}
"""


def is_running_as_admin() -> bool:
    return sys.platform == "win32" and bool(ctypes.windll.shell32.IsUserAnAdmin())


def set_elevated_startup_task(enabled: bool, *, start_in_background: bool = False) -> None:
    """Register the app for the current user's interactive Windows logon."""
    if not is_running_as_admin():
        raise PermissionError("Restart Screen Translate as administrator to change elevated startup.")
    executable, args = resolve_launch_command(silent=start_in_background)
    request = json.dumps({
        "enabled": enabled,
        "executable": executable,
        "directory": str(Path(executable).parent),
        "arguments": subprocess.list2cmdline(args),
    })
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run(
        [str(powershell), "-NoProfile", "-NonInteractive", "-Command", _STARTUP_TASK_SCRIPT],
        input=request.encode("utf-8"), capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=20,
        check=False,
    )
    if result.returncode:
        detail = result.stderr.decode(errors="replace").strip()
        raise OSError(detail or "Windows Task Scheduler could not update Screen Translate's startup task.")


def launch_as_admin(*, silent: bool = False, wait_for_pid: int = 0) -> bool:
    """Request elevation using Windows' normal consent prompt."""
    if sys.platform != "win32":
        return False
    executable, args = resolve_launch_command(silent=silent)
    if wait_for_pid:
        args.extend(("--wait-for-exit", str(wait_for_pid)))
    launch = ctypes.windll.shell32.ShellExecuteW
    launch.argtypes = (wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_int)
    launch.restype = ctypes.c_ssize_t
    return launch(None, "runas", executable, subprocess.list2cmdline(args), None, 1) > 32


def wait_for_exit(pid: int) -> bool:
    if sys.platform != "win32" or not pid:
        return True
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    process = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not process:
        return ctypes.get_last_error() == 87  # The previous process has already exited.
    try:
        return kernel.WaitForSingleObject(process, 20_000) == 0
    finally:
        kernel.CloseHandle(process)


def elevated_foreground_pid() -> int:
    if sys.platform != "win32":
        return 0
    user, kernel, security = ctypes.windll.user32, ctypes.windll.kernel32, ctypes.windll.advapi32
    user.GetForegroundWindow.restype = wintypes.HWND
    user.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    security.OpenProcessToken.argtypes = (wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE))
    security.GetTokenInformation.argtypes = (
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)
    )
    pid = wintypes.DWORD()
    if window := user.GetForegroundWindow():
        user.GetWindowThreadProcessId(window, ctypes.byref(pid))
    if not pid.value:
        return 0
    process = kernel.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not process:
        return 0
    token = wintypes.HANDLE()
    try:
        if not security.OpenProcessToken(process, 0x0008, ctypes.byref(token)):  # TOKEN_QUERY
            return 0
        elevated = wintypes.DWORD()
        returned = wintypes.DWORD()
        ok = security.GetTokenInformation(token, 20, ctypes.byref(elevated), ctypes.sizeof(elevated), ctypes.byref(returned))
        return pid.value if ok and elevated.value else 0
    finally:
        if token:
            kernel.CloseHandle(token)
        kernel.CloseHandle(process)
