"""Application entry point - constructs QApplication and launches the app."""

from __future__ import annotations

import atexit
import json
import logging
import os
import signal
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

# Enable CPython's experimental JIT when running on a JIT-enabled build (and propagate to child workers).
os.environ.setdefault("PYTHON_JIT", "1")

from PyQt6.QtCore import (
    QCoreApplication,
    QEventLoop,
    QThreadPool,
    QTimer,
    QUrl,
)
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QApplication, QSystemTrayIcon
from qfluentwidgets import Theme, setTheme

from screen_translate import __version__
from screen_translate.config.settings import SettingsManager
from screen_translate.core.translation.translators_backend import (
    configure_translators_region,
)
from screen_translate.core.windows_admin import (
    elevated_foreground_pid,
    is_running_as_admin,
    launch_as_admin,
    wait_for_exit,
)
from screen_translate.ipc import (
    IPCServer,
    default_ipc_server_name,
    focus_existing_instance,
    handle_ipc_request,
    parse_cli_args,
    resolve_cli_text,
    send_ipc_command,
)
from screen_translate.logging_setup import (
    disable_crash_handler,
    install_exception_hooks,
    setup_logging,
)
from screen_translate.ui.controller import AppController
from screen_translate.ui.hotkeys import HotkeyManager
from screen_translate.ui.literal_ampersand import install_literal_ampersand_style
from screen_translate.ui.pages import (
    AboutPage,
    HistoryPage,
    LogPage,
    MainWindow,
    OCRImagesPage,
)
from screen_translate.ui.pages.main_window import _APP_NAME
from screen_translate.ui.theme.utils import install_table_cell_hover_fix
from screen_translate.ui.update_check import (
    ReleaseMetadata,
    UpdateCheckWorker,
    describe_upgrade_action,
    detect_install_method,
    is_update_available,
    prune_obsolete_update_cache,
    releases_url,
    select_release_asset,
)
from screen_translate.ui.wheel_focus import WheelFocusFilter
from screen_translate.ui.widgets import (
    ChangelogDialog,
    UpdateAvailableDialog,
    mark_changelog_seen,
    should_show_update_changelog,
)
from screen_translate.ui.widgets.smooth_scroll import install_refresh_aware_scrolling
from screen_translate.ui.windows import (
    CaptureWindow,
    FloatingTextWindow,
    MaskWindow,
    StartupSplashScreen,
)

logger = logging.getLogger(__name__)

_DEFAULT_THEME = "Dark"


def main() -> None:
    """Create QApplication, construct all windows, and start the event loop.

    This is the sole entry point declared in pyproject.toml.
    """
    args = parse_cli_args()
    if args.wait_for_exit and not wait_for_exit(args.wait_for_exit):
        sys.exit(1)
    # --- QApplication must be the first Qt object created ---
    app = QApplication(sys.argv)
    app.installEventFilter(WheelFocusFilter(app))
    install_literal_ampersand_style(app)
    app.setApplicationName("screen-translate")
    app.setApplicationDisplayName("Screen Translate")
    app.setApplicationVersion(__version__)
    app.setOrganizationName("Dadangdut33")

    server_name = default_ipc_server_name()
    pending_ipc_request: dict[str, Any] | None = None
    requested_action = str(args.action or "").strip()
    requested_task = str(getattr(args, "task", "") or "").strip()
    if requested_action or requested_task:
        resolved_text = resolve_cli_text(
            args.text,
            action=requested_action,
            task=requested_task,
        )
        payload: dict[str, Any] = {
            "action": requested_action or requested_task,
            "task": requested_task,
            "text": resolved_text,
            "source": args.source,
            "target": args.target,
            "engine": args.engine,
        }
        timeout_ms = max(500, int(float(args.timeout) * 1000))
        response = send_ipc_command(server_name, payload, timeout_ms=timeout_ms)
        if response is not None:
            if args.json:
                print(json.dumps(response))
            else:
                print(response.get("message") or response.get("error") or json.dumps(response))
            sys.exit(0 if response.get("ok") else 1)

        if requested_action == "status":
            out = {"ok": False, "running": False, "message": "Screen Translate is not running."}
            print(json.dumps(out) if args.json else out["message"])
            sys.exit(1)
        if requested_action == "quit":
            out = {"ok": True, "running": False, "message": "Screen Translate is not running."}
            print(json.dumps(out) if args.json else out["message"])
            sys.exit(0)
        pending_ipc_request = payload
    elif focus_existing_instance(server_name, silent=bool(args.silent)):
        sys.exit(0)

    # Keep running when the last window is hidden (tray mode)
    app.setQuitOnLastWindowClosed(False)
    # set size for main window
    # --- Settings (defer SQLite upgrade until theme/logging are ready) ---
    settings = SettingsManager(auto_upgrade=False)
    elevated = is_running_as_admin()
    if (
        sys.platform == "win32" and not elevated and pending_ipc_request is None
        and settings.get("windows_always_run_as_admin", False) and launch_as_admin(silent=bool(args.silent))
    ):
        sys.exit(0)
    configure_translators_region(str(settings.get("translators_region", "EN")))

    # --- Logging setup ---
    log_level: str = str(settings.get("log_level", "INFO"))
    keep_log: bool = bool(settings.get("keep_log", False))
    suppress_third_party_loggers: bool = bool(
        settings.get("suppress_third_party_loggers", True)
    )
    max_log_rotation_days: int = int(settings.get("max_log_rotation_days", 5))
    log_directory: str | None = str(settings.get("log_directory", "") or "").strip() or None
    setup_logging(
        level=log_level,
        keep_log=keep_log,
        suppress_third_party=suppress_third_party_loggers,
        max_log_rotation=max_log_rotation_days,
        log_directory=log_directory,
        enable_faulthandler=keep_log,
    )
    install_exception_hooks()
    atexit.register(disable_crash_handler)
    _apply_theme(app, settings)

    logger.info("Screen Translate v%s starting", __version__)

    silent_start = bool(args.silent) or pending_ipc_request is not None
    if settings.needs_storage_upgrade() and not silent_start:
        from screen_translate.ui.widgets.storage_upgrade_dialog import StorageUpgradeDialog

        upgrade_dlg = StorageUpgradeDialog(settings)
        upgrade_dlg.exec()
        if settings.storage_mode != "sqlite" and settings.storage_upgrade_report is None:
            settings.activate_legacy_fallback("Storage upgrade skipped by user")
    else:
        settings.ensure_storage_ready()
    if settings.storage_mode == "legacy_fallback":
        logger.warning(
            "Running in legacy INI/JSON safe mode (report=%s)",
            settings.storage_upgrade_report,
        )
    splash: StartupSplashScreen | None = None
    if not silent_start:
        splash = _show_startup_splash(app, settings)

    def _bootstrap() -> None:
        """Construct the heavy app objects after the event loop has started."""
        def _pump_ui(message: str | None = None, progress: int | None = None) -> None:
            """Let Qt repaint the splash and advance startup animations."""
            if splash is not None:
                if message or progress is not None:
                    splash.set_status(message or "", progress)
                splash.repaint()
            QCoreApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)

        try:
            # --- Controller ---
            _pump_ui("Loading controller…", 10)
            controller = AppController(settings)
            app.aboutToQuit.connect(controller.shutdown)
            app._controller = controller  # type: ignore[attr-defined]

            # --- Create all windows (none shown yet) ---
            _pump_ui("Building main window…", 25)
            main_win = MainWindow(controller)
            controller.main_window = main_win

            _pump_ui("Preparing capture tools…", 42)
            capture_win = CaptureWindow(controller)
            controller.capture_window = capture_win
            controller.sync_screen_overlays()
            app.screenAdded.connect(controller.sync_screen_overlays)
            app.screenRemoved.connect(controller.sync_screen_overlays)
            app.primaryScreenChanged.connect(controller.sync_screen_overlays)

            _pump_ui("Preparing floating windows…", 56)
            query_win = FloatingTextWindow(controller, role="q")
            result_win = FloatingTextWindow(controller, role="res")
            controller.query_window = query_win
            controller.result_window = result_win

            mask_win = MaskWindow(controller)
            controller.mask_window = mask_win

            _pump_ui("Building pages…", 70)
            history_win = HistoryPage(controller)
            controller.history_window = history_win

            log_win = LogPage(controller)
            controller.log_window = log_win

            ocr_images_page = OCRImagesPage()
            controller.ocr_images_page = ocr_images_page

            about_page = AboutPage()
            controller.about_page = about_page

            _pump_ui("Registering pages…", 82)
            main_win.register_internal_pages(
                history_win,
                log_win,
                ocr_images_page,
                about_page,
                None,
            )

            _pump_ui("Registering hotkeys…", 90)
            hotkey_manager = HotkeyManager(controller, settings, controller)
            controller.hotkey_manager = hotkey_manager  # type: ignore[attr-defined]
            hotkey_manager.start()

            _pump_ui("Starting IPC server…", 95)
            ipc_server = IPCServer(controller, server_name, controller, allow_actions=not elevated)
            ipc_server.start()
            controller.ipc_server = ipc_server  # type: ignore[attr-defined]
            app.aboutToQuit.connect(ipc_server.stop)
            if sys.platform == "win32" and not elevated:
                _watch_elevated_windows(main_win, settings)

            def _load_settings_page() -> None:
                """Build settings when requested, including after a tray-only startup."""
                if controller.settings_page is not None:
                    return
                from screen_translate.ui.pages.settings_page import SettingsPage

                settings_page = SettingsPage(controller)
                controller.settings_page = settings_page
                main_win.register_settings_page(settings_page)

            controller.create_settings_page = _load_settings_page  # type: ignore[attr-defined]

            if not silent_start:
                _pump_ui("Opening main window…", 100)
                main_win.show()
                if splash is not None:
                    splash.finish(main_win)
                logger.info("Main window shown")

                controller.start_async_translation_backends_load()
            else:
                if splash is not None:
                    splash.close()
                logger.info("Silent start (-s flag or IPC cold-start): running in tray")
                controller.start_async_translation_backends_load()
            QTimer.singleShot(350, controller.warmup_dictionary)

            if pending_ipc_request is not None:
                _schedule_cold_start_ipc(controller, pending_ipc_request, use_json=bool(args.json))

            if not silent_start:
                QTimer.singleShot(
                    450,
                    lambda: _maybe_show_update_changelog(settings, main_win),
                )
                if settings.storage_mode == "legacy_fallback":
                    from qfluentwidgets import InfoBar, InfoBarPosition

                    QTimer.singleShot(
                        700,
                        lambda: InfoBar.warning(
                            "Running in Legacy Storage Safe Mode",
                            "Your original settings.ini and history.json are active. Visit Settings → Backup & Import to retry SQLite upgrade.",
                            parent=main_win,
                            position=InfoBarPosition.TOP_RIGHT,
                            duration=7000,
                        ),
                    )

            if bool(settings.get("checkUpdateOnStart", True)) and not silent_start:
                QTimer.singleShot(
                    1200,
                    lambda: _check_for_updates_on_startup(app, main_win),
                )
            # Startup pumps Qt events while creating windows. Only allow a pending
            # terminal quit to run once all shutdown hooks are connected.
            app._main_window = main_win  # type: ignore[attr-defined]
        except Exception:
            if splash is not None:
                splash.close()
            logger.exception("Failed during application bootstrap")
            app.exit(1)

    with _terminal_signals(app):
        QTimer.singleShot(50, _bootstrap)
        sys.exit(app.exec())


def _watch_elevated_windows(window: MainWindow, settings: SettingsManager) -> None:
    notified_pid = 0

    def check() -> None:
        nonlocal notified_pid
        if not settings.get("windows_warn_elevated_apps", True):
            notified_pid = 0
            return
        pid = elevated_foreground_pid()
        if pid and pid != notified_pid and window._tray.isVisible():
            notified_pid = pid
            window._tray.showMessage(
                "Shortcuts may be limited",
                "An elevated app is active. To use shortcuts there, open Settings → General → Administrator mode.",
                QSystemTrayIcon.MessageIcon.Warning,
                5500,
            )

    timer = QTimer(window)
    timer.timeout.connect(check)
    timer.start(2000)


def _apply_default_combobox_max_visible_items(limit: int = 10) -> None:
    """Cap unbounded qfluentwidgets ComboBox dropdown menus to a scrollable height."""
    from qfluentwidgets.components.widgets.combo_box import ComboBoxBase

    def _capped_max_visible_items(self: object) -> int:
        val = int(getattr(self, "_maxVisibleItems", -1))
        return limit if val <= 0 else val

    ComboBoxBase.maxVisibleItems = _capped_max_visible_items  # type: ignore[method-assign]


def _apply_theme(app: QApplication, settings: SettingsManager) -> None:
    """Apply the configured Fluent light/dark theme."""
    _apply_default_combobox_max_visible_items(10)
    install_table_cell_hover_fix()
    install_refresh_aware_scrolling()
    theme_name = str(settings.get("theme", _DEFAULT_THEME)).title()
    use_fusion_base_style = bool(settings.get("use_fusion_base_style", False))
    if theme_name not in {"Dark", "Light"}:
        theme_name = _DEFAULT_THEME
        settings.set("theme", theme_name)
    theme = Theme.DARK if theme_name == "Dark" else Theme.LIGHT
    try:
        if use_fusion_base_style:
            app.setStyle("Fusion")
            install_literal_ampersand_style(app)
        app.setProperty("useFusionBaseStyle", use_fusion_base_style)
        setTheme(theme, save=False, lazy=True)
        logger.info(
            "Applied QFluentWidgets theme: %s (Fusion base style: %s)",
            theme_name,
            "on" if use_fusion_base_style else "off",
        )
    except Exception as exc:
        logger.warning("Could not apply QFluentWidgets theme %s: %s", theme_name, exc)


def _show_startup_splash(
    app: QApplication,
    settings: SettingsManager,
) -> StartupSplashScreen:
    """Show a Fluent splash card while heavy startup work runs."""
    theme_name = str(settings.get("theme", _DEFAULT_THEME)).title()
    is_dark = theme_name != "Light"

    splash = StartupSplashScreen(_APP_NAME, __version__, dark=is_dark)
    splash.set_status("Starting…", 5)
    splash.center_on_screen(app)
    splash.show()
    splash.raise_()
    splash.repaint()
    app.processEvents()
    return splash


def _maybe_show_update_changelog(settings: SettingsManager, main_win: MainWindow) -> None:
    """Open the Changelog modal once when running a newly updated version."""
    if not should_show_update_changelog(settings, __version__):
        return
    mark_changelog_seen(settings, __version__)
    dlg = ChangelogDialog(main_win, updated_mode=True, current_version=__version__)
    dlg.exec()


def _check_for_updates_on_startup(app: QApplication, main_win: MainWindow) -> None:
    """Check for updates shortly after startup and surface the result."""
    worker = UpdateCheckWorker()

    def _cleanup() -> None:
        app.setProperty("_startup_update_worker", None)

    def _on_finished(meta_obj: object) -> None:
        _cleanup()
        if not isinstance(meta_obj, ReleaseMetadata):
            return
        latest_version = meta_obj.version
        release_url = meta_obj.url
        release_title = meta_obj.title
        asset_list = list(meta_obj.assets)
        try:
            prune_obsolete_update_cache(__version__)
        except Exception:
            logger.debug("Obsolete update cache prune failed", exc_info=True)

        if not is_update_available(latest_version, __version__, assets=asset_list):
            logger.debug("Startup update check: app is up to date")
            return

        logger.info(
            "Startup update check found update: current=%s latest=%s",
            __version__,
            latest_version,
        )
        tray = getattr(main_win, "_tray", None)
        if tray is not None:
            tray.showMessage(
                "Update Available",
                f"Screen Translate {latest_version} is available.",
                tray.MessageIcon.Information,
                8000,
            )

        method = detect_install_method()
        asset = select_release_asset(asset_list, method)
        dialog = UpdateAvailableDialog(
            main_win,
            current_version=__version__,
            latest_version=latest_version,
            release_title=release_title,
            release_body=meta_obj.body,
            release_url=release_url or releases_url(),
            published_at=meta_obj.published_at,
            install_method=method,
            upgrade_action=describe_upgrade_action(method, latest_version, asset),
            primary_button_text="Upgrade Now",
            show_view_on_github=True,
            is_commit=meta_obj.is_commit,
        )
        if dialog.exec():
            about_page = getattr(getattr(main_win, "controller", None), "about_page", None)
            if about_page is not None and hasattr(about_page, "trigger_in_app_upgrade_from_metadata"):
                if not main_win.isVisible() or main_win.isMinimized():
                    main_win.showNormal()
                main_win.raise_()
                main_win.activateWindow()
                if hasattr(main_win, "_open_about"):
                    main_win._open_about()
                about_page.trigger_in_app_upgrade_from_metadata(meta_obj)
            else:
                QDesktopServices.openUrl(QUrl(release_url or releases_url()))

    def _on_error(error: str) -> None:
        _cleanup()
        logger.debug("Startup update check failed: %s", error)

    worker.signals.finished_with_metadata.connect(_on_finished)
    worker.signals.error.connect(_on_error)
    app.setProperty("_startup_update_worker", worker)
    QThreadPool.globalInstance().start(worker)


@contextmanager
def _terminal_signals(app: QApplication) -> Iterator[None]:
    """Let Qt dispatch terminal interrupts through the tray Exit action."""
    pending: int | None = None

    def _request_quit(signum: int, _frame: object) -> None:
        # Python can interrupt any code here, including Qt and logging callbacks.
        nonlocal pending
        pending = signum

    previous = {sig: signal.signal(sig, _request_quit) for sig in (signal.SIGINT, signal.SIGTERM)}

    if sys.platform == "win32":
        import ctypes

        # A launcher can pass its "ignore Ctrl+C" flag to child processes.
        # Re-enable console interrupts for this process only.
        kernel32 = ctypes.windll.kernel32
        if kernel32.GetConsoleCP() and not kernel32.SetConsoleCtrlHandler(None, False):
            logger.warning("Could not enable console Ctrl+C delivery")

    # An idle Qt event loop can stay in native code indefinitely. Re-enter
    # Python periodically so Ctrl+C also works when only the tray is visible.
    timer = QTimer(app)

    def _dispatch_quit() -> None:
        if pending is None:
            return
        window = getattr(app, "_main_window", None)
        if window is None:
            return
        timer.stop()
        logger.info("Received terminal signal %s, quitting", pending)
        window._quit_app()

    timer.timeout.connect(_dispatch_quit)
    timer.start(150)
    try:
        yield
    finally:
        timer.stop()
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def _schedule_cold_start_ipc(
    controller: AppController,
    request: dict[str, Any],
    *,
    use_json: bool = False,
) -> None:
    """Wait briefly for initial OCR/backend probes, then run the cold-start IPC action."""
    action = str(request.get("action", ""))
    needs_ocr = action in {"snip", "snip-translate", "snip-lens", "snip-ocr", "capture", "capture-lens"}
    needs_translation = action in {
        "snip", "snip-translate", "snip-lens", "capture", "capture-lens", "translate",
    }
    deadline = time.monotonic() + 10.0

    def _poll() -> None:
        from screen_translate.core.ocr.catalog import parse_ocr_model_entry

        active_base, _ = parse_ocr_model_entry(controller.active_ocr_backend_name())
        ocr_ready = (
            not needs_ocr
            or active_base in controller.ocr.status
            or controller.is_vision_ocr_engine()
        )
        trans_ready = not needs_translation or controller.translation_backends_ready()
        if (ocr_ready and trans_ready) or time.monotonic() >= deadline:
            response = handle_ipc_request(controller, request)
            if use_json:
                print(json.dumps(response), flush=True)
            else:
                msg = response.get("message") or response.get("error")
                if msg:
                    print(msg, flush=True)
            return
        QTimer.singleShot(50, _poll)

    QTimer.singleShot(50, _poll)


if __name__ == "__main__":
    os.environ.pop("QT_STYLE_OVERRIDE", None)
    os.environ.pop("QT_QPA_PLATFORMTHEME", None)  # disables KDE/GNOME theme injection
    # ----------------------------------------------------------------
    logger.info("--- Welcome to Screen Translate ---")

    main()
