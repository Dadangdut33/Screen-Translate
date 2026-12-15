"""Cross-OS desktop entry (app shortcut) and system startup registration helpers."""

from __future__ import annotations

import importlib.resources
import os
import plistlib
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

_APP_NAME = "Screen Translate"
_APP_ID = "screen-translate"
_MAC_LAUNCH_LABEL = "com.dadangdut33.screen-translate"
_WIN_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_WIN_RUN_VALUE = "ScreenTranslate"


def is_cli_install() -> bool:
    """Return True when running from a CLI/Python install (pipx, uv tool, pip, source), not a frozen installer."""
    return not bool(getattr(sys, "frozen", False))


def resolve_launch_command(*, silent: bool = False) -> tuple[str, list[str]]:
    """Return ``(executable, args)`` to launch Screen Translate for the current install."""
    extra = ["-s"] if silent else []
    if getattr(sys, "frozen", False):
        return str(Path(sys.executable).resolve()), extra

    # Prefer installed console script (pipx, uv tool, venv) when it sits next to sys.executable
    py_dir = Path(sys.executable).resolve().parent
    script_names = ("screen-translate.exe", "screen-translate") if sys.platform == "win32" else ("screen-translate",)
    for name in script_names:
        candidate = py_dir / name
        if candidate.is_file():
            return str(candidate), extra

    # Fall back to pythonw on Windows (avoids console window) or sys.executable -m screen_translate
    exe = Path(sys.executable).resolve()
    if sys.platform == "win32":
        pythonw = exe.parent / "pythonw.exe"
        if pythonw.is_file():
            exe = pythonw
    return str(exe), ["-m", "screen_translate", *extra]


def _resolve_icon_path() -> Path | None:
    """Return a filesystem path to the packaged app icon (.ico on Windows, .png elsewhere)."""
    asset_name = "logo.ico" if sys.platform == "win32" else "logo.png"
    try:
        ref = importlib.resources.files("screen_translate.assets").joinpath(asset_name)
        candidate = Path(str(ref))
        if candidate.is_file():
            return candidate
    except Exception:
        pass
    local = Path(__file__).resolve().parents[1] / "assets" / asset_name
    return local if local.is_file() else None


# ------------------------------------------------------------------
# Desktop Entry / Application Shortcut
# ------------------------------------------------------------------

def desktop_entry_path() -> Path:
    """Return the primary OS application-menu shortcut / desktop entry path."""
    if sys.platform == "win32":
        appdata = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
        return appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / f"{_APP_NAME}.lnk"
    if sys.platform == "darwin":
        return Path.home() / "Applications" / f"{_APP_NAME}.app"
    xdg_data = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return xdg_data / "applications" / f"{_APP_ID}.desktop"


def is_desktop_entry_installed() -> bool:
    """Return True if the user-level application shortcut / desktop entry exists."""
    return desktop_entry_path().exists()


def desktop_shortcut_path() -> Path | None:
    """Return the user's Desktop icon path on Windows/Linux, or None on macOS."""
    if sys.platform == "win32":
        return Path.home() / "Desktop" / f"{_APP_NAME}.lnk"
    if sys.platform.startswith("linux"):
        return Path.home() / "Desktop" / f"{_APP_ID}.desktop"
    return None


def is_desktop_shortcut_installed() -> bool:
    """Return True if a Desktop shortcut icon exists for Screen Translate."""
    p = desktop_shortcut_path()
    return p is not None and p.is_file()


def _create_windows_lnk(lnk_path: Path, target: str, args: list[str], icon_path: Path | None) -> None:
    lnk_path.parent.mkdir(parents=True, exist_ok=True)
    ps = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
    if not ps:
        raise RuntimeError("PowerShell is required to create Windows shortcuts.")

    def _ps_quote(val: str) -> str:
        return "'" + val.replace("'", "''") + "'"

    arg_str = subprocess.list2cmdline(args) if args else ""
    lines = [
        "$ws = New-Object -ComObject WScript.Shell",
        f"$sc = $ws.CreateShortcut({_ps_quote(str(lnk_path))})",
        f"$sc.TargetPath = {_ps_quote(target)}",
        f"$sc.Arguments = {_ps_quote(arg_str)}",
        f"$sc.WorkingDirectory = {_ps_quote(str(Path(target).parent))}",
        f"$sc.Description = {_ps_quote('Desktop screen OCR and translation')}",
    ]
    if icon_path is not None:
        lines.append(f"$sc.IconLocation = {_ps_quote(str(icon_path))}")
    lines.append("$sc.Save()")

    res = subprocess.run(
        [ps, "-NoProfile", "-NonInteractive", "-Command", "; ".join(lines)],
        capture_output=True,
        text=True,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if res.returncode != 0 or not lnk_path.is_file():
        raise RuntimeError(res.stderr.strip() or f"Failed to create shortcut at {lnk_path}.")


def install_desktop_entry(*, also_create_desktop_icon: bool = False) -> Path:
    """Create a user-level Start Menu / desktop entry / macOS launcher for the current install."""
    target, args = resolve_launch_command(silent=False)
    icon_path = _resolve_icon_path()
    entry_path = desktop_entry_path()

    if sys.platform == "win32":
        _create_windows_lnk(entry_path, target, args, icon_path)
        if also_create_desktop_icon:
            desktop_lnk = Path.home() / "Desktop" / f"{_APP_NAME}.lnk"
            _create_windows_lnk(desktop_lnk, target, args, icon_path)
        return entry_path

    if sys.platform == "darwin":
        contents = entry_path / "Contents"
        macos_dir = contents / "MacOS"
        macos_dir.mkdir(parents=True, exist_ok=True)
        launcher = macos_dir / _APP_ID
        cmd_str = " ".join(shlex.quote(p) for p in [target, *args])
        launcher.write_text(f"#!/bin/sh\nexec {cmd_str} \"$@\"\n", encoding="utf-8")
        launcher.chmod(0o755)
        plist_data = {
            "CFBundleName": _APP_NAME,
            "CFBundleDisplayName": _APP_NAME,
            "CFBundleIdentifier": _MAC_LAUNCH_LABEL,
            "CFBundleExecutable": _APP_ID,
            "CFBundlePackageType": "APPL",
            "LSUIElement": False,
        }
        with (contents / "Info.plist").open("wb") as f:
            plistlib.dump(plist_data, f)
        return entry_path

    # Linux / FreeDesktop (.desktop)
    entry_path.parent.mkdir(parents=True, exist_ok=True)
    icon_name = _APP_ID
    if icon_path is not None and icon_path.is_file():
        xdg_data = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
        icon_dest = xdg_data / "icons" / "hicolor" / "256x256" / "apps" / f"{_APP_ID}.png"
        icon_dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(icon_path, icon_dest)
        icon_name = str(icon_dest)

    exec_str = " ".join(shlex.quote(p) for p in [target, *args])
    desktop_text = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={_APP_NAME}\n"
        "Comment=Desktop screen OCR and translation\n"
        f"Exec={exec_str}\n"
        f"Icon={icon_name}\n"
        "Terminal=false\n"
        "Categories=Utility;Office;Translation;\n"
        f"StartupWMClass={_APP_ID}\n"
    )
    entry_path.write_text(desktop_text, encoding="utf-8")
    entry_path.chmod(0o755)
    if also_create_desktop_icon:
        desktop_file = desktop_shortcut_path()
        if desktop_file is not None and desktop_file.parent.is_dir():
            desktop_file.write_text(desktop_text, encoding="utf-8")
            desktop_file.chmod(0o755)
    if updater := shutil.which("update-desktop-database"):
        subprocess.run([updater, str(entry_path.parent)], check=False, capture_output=True)
    return entry_path


def remove_desktop_entry() -> None:
    """Remove the user-level Start Menu / desktop entry / macOS launcher if present."""
    entry_path = desktop_entry_path()
    if entry_path.is_dir():
        shutil.rmtree(entry_path, ignore_errors=True)
    elif entry_path.is_file():
        entry_path.unlink(missing_ok=True)
    desktop_file = desktop_shortcut_path()
    if desktop_file is not None and desktop_file.is_file():
        desktop_file.unlink(missing_ok=True)


# ------------------------------------------------------------------
# Run at System Startup
# ------------------------------------------------------------------

def _linux_autostart_path() -> Path:
    xdg_cfg = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return xdg_cfg / "autostart" / f"{_APP_ID}.desktop"


def _macos_launch_agent_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{_MAC_LAUNCH_LABEL}.plist"


def is_run_at_startup_enabled() -> bool:
    """Return True if Screen Translate is currently registered to run at OS login."""
    if sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _WIN_RUN_KEY, 0, winreg.KEY_READ) as key:
                val, _kind = winreg.QueryValueEx(key, _WIN_RUN_VALUE)
                return bool(str(val).strip())
        except OSError:
            return False
    if sys.platform == "darwin":
        return _macos_launch_agent_path().is_file()
    return _linux_autostart_path().is_file()


def set_run_at_startup(
    enabled: bool, *, start_in_background: bool = False, elevated: bool = False, was_elevated: bool = False
) -> None:
    """Enable or disable launching Screen Translate automatically at OS login."""
    target, args = resolve_launch_command(silent=start_in_background)

    if sys.platform == "win32":
        import winreg

        from screen_translate.core.windows_admin import is_running_as_admin, set_elevated_startup_task

        update_task = elevated or was_elevated
        if update_task and not is_running_as_admin():
            raise PermissionError("Restart Screen Translate as administrator to change elevated startup.")
        use_task = enabled and elevated
        access = winreg.KEY_SET_VALUE | (winreg.KEY_QUERY_VALUE if update_task else 0)
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _WIN_RUN_KEY, 0, access) as key:
            previous = None
            if update_task:
                try:
                    previous = winreg.QueryValueEx(key, _WIN_RUN_VALUE)
                except FileNotFoundError:
                    pass
            if enabled and not use_task:
                cmd = subprocess.list2cmdline([target, *args])
                winreg.SetValueEx(key, _WIN_RUN_VALUE, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(key, _WIN_RUN_VALUE)
                except FileNotFoundError:
                    pass
            if update_task:
                try:
                    set_elevated_startup_task(use_task, start_in_background=start_in_background)
                except (OSError, subprocess.SubprocessError):
                    if previous is not None:
                        value, kind = previous
                        winreg.SetValueEx(key, _WIN_RUN_VALUE, 0, kind, value)
                    elif enabled and not use_task:
                        winreg.DeleteValue(key, _WIN_RUN_VALUE)
                    raise
        return

    if sys.platform == "darwin":
        plist_path = _macos_launch_agent_path()
        if not enabled:
            plist_path.unlink(missing_ok=True)
            return
        plist_path.parent.mkdir(parents=True, exist_ok=True)
        plist_data = {
            "Label": _MAC_LAUNCH_LABEL,
            "ProgramArguments": [target, *args],
            "RunAtLoad": True,
            "KeepAlive": False,
        }
        with plist_path.open("wb") as f:
            plistlib.dump(plist_data, f)
        return

    # Linux XDG Autostart
    autostart_path = _linux_autostart_path()
    if not enabled:
        autostart_path.unlink(missing_ok=True)
        return
    autostart_path.parent.mkdir(parents=True, exist_ok=True)
    exec_str = " ".join(shlex.quote(p) for p in [target, *args])
    autostart_text = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={_APP_NAME}\n"
        "Comment=Desktop screen OCR and translation\n"
        f"Exec={exec_str}\n"
        f"Icon={_APP_ID}\n"
        "Terminal=false\n"
        "X-GNOME-Autostart-enabled=true\n"
    )
    autostart_path.write_text(autostart_text, encoding="utf-8")
