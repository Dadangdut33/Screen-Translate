"""Tests for persistent update download cache, startup in-app upgrade modal, and Settings → Storage."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PyQt6.QtTest import QTest

import screen_translate.config.settings as settings_module
import screen_translate.ui.update_check as uc
from screen_translate.config.settings import SettingsManager
from screen_translate.core.app_storage import (
    clean_safe_caches,
    clean_storage_target,
    scan_app_storage,
)


def test_persistent_update_cache_reuses_download_and_prunes_obsolete(
    app, monkeypatch, tmp_path: Path
) -> None:
    """Frozen upgrade downloads once to persistent cache, reuses across reopens, and prunes old versions."""
    cache_root = tmp_path / "update_cache"
    monkeypatch.setattr(uc, "update_cache_directory", lambda: cache_root)
    monkeypatch.setattr(uc, "_legacy_temp_upgrade_dirs", lambda: [])
    monkeypatch.setattr(uc.sys, "platform", "win32")
    monkeypatch.setattr(uc, "_is_windows_installer_install", lambda: True)

    payload = b"MZ" + (b"0123456789abcdef" * 1024)
    fetch_count = 0

    class _FakeResp:
        def __init__(self) -> None:
            self.headers = {"content-length": str(len(payload))}

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *_a: object) -> bool:
            return False

        def raise_for_status(self) -> None:
            return None

        def iter_content(self, _chunk_size: int):
            yield payload

    def _fake_get(url: str, **_kwargs: Any) -> _FakeResp:
        nonlocal fetch_count
        fetch_count += 1
        return _FakeResp()

    monkeypatch.setattr(uc.requests, "get", _fake_get)

    assets = [
        {
            "name": "screen-translate-Windows-X64-Setup.exe",
            "download_url": "https://example.invalid/screen-translate-Windows-X64-Setup.exe",
        }
    ]

    # First run downloads into persistent cache
    w1 = uc.AppUpgradeWorker("3.8.0", assets, install_method="Frozen executable", defer_launch=True)
    w1_results: list[tuple[bool, str, bool]] = []
    w1.signals.finished.connect(lambda ok, msg, need: w1_results.append((ok, msg, need)))
    w1.run()
    assert fetch_count == 1
    assert w1_results and w1_results[0][0] is True and w1_results[0][2] is True
    assert w1.staged_upgrade is not None
    cached = uc.find_cached_upgrade_asset(
        "3.8.0",
        "screen-translate-Windows-X64-Setup.exe",
        "https://example.invalid/screen-translate-Windows-X64-Setup.exe",
    )
    assert cached is not None and cached.is_file()
    assert "already downloaded" in uc.describe_upgrade_action(
        "Frozen executable",
        "3.8.0",
        (
            "screen-translate-Windows-X64-Setup.exe",
            "https://example.invalid/screen-translate-Windows-X64-Setup.exe",
        ),
    ).lower()

    # Second run (simulating reopening app before applying) reuses cache without hitting network
    w2 = uc.AppUpgradeWorker("3.8.0", assets, install_method="Frozen executable", defer_launch=True)
    w2_msgs: list[str] = []
    w2.signals.progress.connect(w2_msgs.append)
    w2.run()
    assert fetch_count == 1
    assert any("Using cached download" in m for m in w2_msgs)
    assert w2.staged_upgrade is not None

    # Corrupting cached file invalidates cache hit
    cached.write_bytes(b"short")
    assert (
        uc.find_cached_upgrade_asset(
            "3.8.0",
            "screen-translate-Windows-X64-Setup.exe",
            "https://example.invalid/screen-translate-Windows-X64-Setup.exe",
        )
        is None
    )

    # Restore valid size and verify stats, prune, and clear
    cached.write_bytes(payload)
    total_b, total_c = uc.update_cache_stats()
    assert total_b >= len(payload) and total_c >= 2

    # Pruning against older current_version keeps 3.8.0
    removed, _ = uc.prune_obsolete_update_cache("3.7.1")
    assert removed == 0 and cached.is_file()

    # Pruning against 3.8.0 removes obsolete 3.8.0 cache
    removed2, freed2 = uc.prune_obsolete_update_cache("3.8.0")
    assert removed2 >= 2 and freed2 >= len(payload)
    assert not cached.exists()


def test_startup_update_modal_has_in_app_upgrade_and_github_link(
    app, monkeypatch
) -> None:
    """Startup update check modal offers both View on GitHub and Upgrade Now -> triggers AboutPage upgrade."""
    import screen_translate.__main__ as main_mod

    meta = uc.ReleaseMetadata(
        version="9.9.9",
        url="https://github.com/Dadangdut33/Screen-Translate/releases/tag/v9.9.9",
        title="v9.9.9",
        body="### What's Changed\n- Better updates",
        published_at="2026-12-18T00:00:00Z",
        assets=({"name": "ScreenTranslate-Setup-9.9.9.exe", "download_url": "https://example.invalid/s.exe"},),
        is_commit=False,
    )

    captured_dialog_kwargs: dict[str, Any] = {}

    class _FakeDialog:
        def __init__(self, _parent: Any, **kwargs: Any) -> None:
            captured_dialog_kwargs.update(kwargs)

        def exec(self) -> int:
            return 1

    class _FakeWorker:
        def __init__(self) -> None:
            self.signals = uc.UpdateCheckSignals()

    created_workers: list[_FakeWorker] = []

    def _make_worker() -> _FakeWorker:
        w = _FakeWorker()
        created_workers.append(w)
        return w

    monkeypatch.setattr(main_mod, "UpdateCheckWorker", _make_worker)
    monkeypatch.setattr(main_mod, "UpdateAvailableDialog", _FakeDialog)
    monkeypatch.setattr(main_mod, "prune_obsolete_update_cache", lambda _v: (0, 0))
    monkeypatch.setattr(main_mod, "is_update_available", lambda *_a, **_kw: True)
    monkeypatch.setattr(main_mod, "detect_install_method", lambda: "Frozen executable")
    monkeypatch.setattr(
        main_mod,
        "select_release_asset",
        lambda *_a, **_kw: ("ScreenTranslate-Setup-9.9.9.exe", "https://example.invalid/s.exe"),
    )
    monkeypatch.setattr(main_mod.QThreadPool, "globalInstance", lambda: type("P", (), {"start": lambda _s, _w: None})())

    triggered: list[uc.ReleaseMetadata] = []
    opened_about: list[bool] = []

    class _FakeAbout:
        def trigger_in_app_upgrade_from_metadata(self, m: uc.ReleaseMetadata) -> None:
            triggered.append(m)

    class _FakeMainWin:
        _tray = None
        controller = type("C", (), {"about_page": _FakeAbout()})()

        def isVisible(self) -> bool:
            return True

        def isMinimized(self) -> bool:
            return False

        def raise_(self) -> None:
            return None

        def activateWindow(self) -> None:
            return None

        def _open_about(self) -> None:
            opened_about.append(True)

    main_mod._check_for_updates_on_startup(app, _FakeMainWin())  # type: ignore[arg-type]
    assert len(created_workers) == 1
    created_workers[0].signals.finished_with_metadata.emit(meta)
    app.processEvents()

    assert captured_dialog_kwargs["primary_button_text"] == "Upgrade Now"
    assert captured_dialog_kwargs["show_view_on_github"] is True
    assert opened_about == [True]
    assert triggered == [meta]


def test_app_storage_scan_cleanup_and_settings_storage_page(
    app, monkeypatch, tmp_path: Path
) -> None:
    """App storage scanner measures categories accurately, cleans caches, and renders on Settings → Storage."""
    import screen_translate.core.app_storage as app_storage
    from screen_translate.ui.controller import AppController
    from screen_translate.ui.pages.settings_page import SettingsPage

    settings_dir = tmp_path / "settings"
    settings_dir.mkdir(parents=True)
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(settings_dir / "settings.ini"))
    monkeypatch.setattr(app_storage, "resolve_settings_directory", lambda: settings_dir)
    monkeypatch.setattr(app_storage, "active_settings_path", lambda: settings_dir / "settings.ini")
    monkeypatch.setattr(app_storage, "resolve_database_path", lambda _p: settings_dir / "app_data.db")

    upd_dir = tmp_path / "update_cache"
    (upd_dir / "3.8.0").mkdir(parents=True)
    (upd_dir / "3.8.0" / "installer.exe").write_bytes(b"x" * 4096)
    monkeypatch.setattr(uc, "update_cache_directory", lambda: upd_dir)
    monkeypatch.setattr(uc, "_legacy_temp_upgrade_dirs", lambda: [])
    monkeypatch.setattr(app_storage, "update_cache_directory", lambda: upd_dir)

    log_dir = tmp_path / "logs"
    log_dir.mkdir(parents=True)
    (log_dir / "screen_translate_2026-12-18.log").write_bytes(b"L" * 1024)
    monkeypatch.setattr(app_storage, "resolve_log_directory", lambda: log_dir)

    pron_dir = tmp_path / "pronunciation"
    pron_dir.mkdir(parents=True)
    (pron_dir / "word.mp3").write_bytes(b"P" * 2048)
    monkeypatch.setattr(app_storage, "pronunciation_cache_dir", lambda: pron_dir)

    ocr_dir = tmp_path / "ocr"
    ocr_dir.mkdir(parents=True)
    (ocr_dir / "ocr_versions_cache.json").write_bytes(b"{}" * 512)
    monkeypatch.setattr(app_storage, "default_ocr_directory", lambda: ocr_dir)
    monkeypatch.setattr(app_storage, "uv_directory", lambda _c=None: tmp_path / "uv")
    monkeypatch.setattr(app_storage, "default_runtime_base_directory", lambda: tmp_path / "runtimes")
    monkeypatch.setattr(app_storage, "default_model_base_directory", lambda: tmp_path / "models")
    monkeypatch.setattr(app_storage, "default_tessdata_directory", lambda: tmp_path / "tessdata")
    monkeypatch.setattr(app_storage, "default_tts_directory", lambda: tmp_path / "tts")
    monkeypatch.setattr(app_storage, "default_tts_runtime_base", lambda: tmp_path / "tts_rt")
    monkeypatch.setattr(app_storage, "default_tts_model_base", lambda: tmp_path / "tts_m")
    monkeypatch.setattr(app_storage, "default_argos_package_dir", lambda: tmp_path / "argos")
    monkeypatch.setattr(app_storage, "default_local_libretranslate_dir", lambda: tmp_path / "lt")
    monkeypatch.setattr(app_storage, "resolve_saved_images_directory", lambda: tmp_path / "captured")
    monkeypatch.setattr(app_storage, "resolve_reader_root", lambda _s: tmp_path / "reader")

    s = SettingsManager()
    summary = scan_app_storage(s)
    cat_by_key = {c.key: c for c in summary.categories}
    assert cat_by_key["update_cache"].size_bytes == 4096
    assert cat_by_key["caches"].size_bytes == 1024 + 2048 + 1024
    assert summary.safe_reclaimable_bytes == 4096 + 1024 + 2048 + 1024

    removed, freed = clean_storage_target("update_cache", s)
    assert removed == 1 and freed == 4096
    assert scan_app_storage(s).safe_reclaimable_bytes == 1024 + 2048 + 1024

    removed_all, freed_all = clean_safe_caches(s)
    assert removed_all == 3 and freed_all == 1024 + 2048 + 1024
    assert scan_app_storage(s).safe_reclaimable_bytes == 0

    # Smoke-test SettingsPage -> Storage subpage UI
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.refresh_all", lambda _s: None)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.is_ready", lambda *_a: True)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.warmup_active_engine", lambda _s: None)
    ctrl = AppController(s)
    sp = SettingsPage(ctrl)
    try:
        sp.open_page("Storage")
        QTest.qWait(120)
        app.processEvents()
        storage_widget = sp._pages.currentWidget()
        assert storage_widget is not None
        assert storage_widget.objectName() == "SettingsStoragePage"
        assert hasattr(storage_widget, "overview_card")
        assert hasattr(storage_widget, "cleanup_card")
    finally:
        sp.close()
        ctrl.shutdown()
        app.processEvents()


def test_update_dialog_renders_html_and_markdown_release_images(app, monkeypatch) -> None:
    """UpdateAvailableDialog renders HTML <img> and Markdown ![]() images asynchronously."""
    from io import BytesIO

    from PIL import Image

    from screen_translate.ui.widgets import update_dialog as ud

    img_buf = BytesIO()
    Image.new("RGB", (320, 180), color=(37, 99, 235)).save(img_buf, format="PNG")
    png_bytes = img_buf.getvalue()

    class _FakeResp:
        def __init__(self, payload: bytes) -> None:
            self._payload = payload

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *_a: object) -> bool:
            return False

        def raise_for_status(self) -> None:
            return None

        def iter_content(self, _chunk_size: int):
            yield self._payload

    def _fake_get(url: str, **_kw: Any) -> _FakeResp:
        if "broken" in url:
            raise OSError("network offline")
        return _FakeResp(png_bytes)

    monkeypatch.setattr(ud.requests, "get", _fake_get)

    body = (
        "### What's Changed\n"
        "- Added Performance Monitor\n"
        '<img width="1920" height="1032" alt="image" src="https://github.com/user-attachments/assets/647ff4d4-ed43-40bd-b5f2-d9ca06cf8a5d" />\n'
        "![Dark Theme Preview](https://example.invalid/preview.png)\n"
        "![Broken Image](https://example.invalid/broken.png)\n"
        "![Badge](https://img.shields.io/badge/test-pass-green)\n"
    )

    text_rem, imgs = ud.extract_release_images(
        '<img width="1920" height="1032" alt="image" src="https://github.com/user-attachments/assets/647ff4d4-ed43-40bd-b5f2-d9ca06cf8a5d" />'
    )
    assert text_rem == ""
    assert imgs == [("https://github.com/user-attachments/assets/647ff4d4-ed43-40bd-b5f2-d9ca06cf8a5d", "image")]

    dlg = ud.UpdateAvailableDialog(
        current_version="3.8.0",
        latest_version="3.8.1",
        release_title="v3.8.1",
        release_body=body,
        release_url="https://github.com/Dadangdut33/Screen-Translate/releases/tag/v3.8.1",
    )
    try:
        QTest.qWait(120)
        app.processEvents()
        # 3 real images (HTML img, Markdown preview, broken fallback); shields.io badge ignored
        assert len(dlg.image_widgets) == 3
        assert dlg.image_widgets[0].pixmap() is not None and not dlg.image_widgets[0].pixmap().isNull()
        assert dlg.image_widgets[1].pixmap() is not None and not dlg.image_widgets[1].pixmap().isNull()
        assert "Broken Image" in dlg.image_widgets[2].text()
    finally:
        dlg.close()
        app.processEvents()
