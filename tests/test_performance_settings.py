"""Tests for PerformanceManager, idle auto-unload, and Settings → Performance UI."""

from __future__ import annotations

import os
import time
from pathlib import Path
from types import SimpleNamespace

from PyQt6.QtCore import QEvent
from PyQt6.QtTest import QTest

import screen_translate.config.settings as settings_module
from screen_translate.config.settings import SettingsManager
from screen_translate.core.performance import (
    PerformanceManager,
    ProcessSample,
    sample_process_metrics,
)


def test_sample_process_metrics_current_process() -> None:
    """Native OS process sampler returns positive RSS for the running Python process."""
    sample = sample_process_metrics(os.getpid())
    assert sample is not None
    assert sample.pid == os.getpid()
    assert sample.rss_bytes > 0


def test_macos_ps_metrics_parsing(monkeypatch) -> None:
    """macOS ps output parses both RSS bytes and cumulative CPU time."""
    import screen_translate.core.performance as perf_mod

    assert perf_mod._parse_ps_cputime("0:01.25") == 1.25
    assert perf_mod._parse_ps_cputime("12:34.50") == 754.5
    assert perf_mod._parse_ps_cputime("1:02:03") == 3723.0
    assert perf_mod._parse_ps_cputime("1-00:01:00") == 86460.0

    monkeypatch.setattr(perf_mod.sys, "platform", "darwin")
    monkeypatch.setattr(perf_mod.subprocess, "check_output", lambda *_a, **_kw: "  512000  0:15.40\n")
    sample = perf_mod.sample_process_metrics(4242)
    assert sample is not None
    assert sample.rss_bytes == 512000 * 1024
    assert sample.cpu_time_seconds == 15.4


def test_performance_manager_auto_unloads_idle_workers_and_respects_busy(
    app, monkeypatch, tmp_path: Path
) -> None:
    """Idle workers past timeout are unloaded; busy or disabled-category workers are left alone."""
    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    s = SettingsManager()
    s.set("perf_auto_unload_enabled", True)
    s.set("perf_idle_timeout_minutes", 5)
    s.set("perf_auto_unload_ocr", True)
    s.set("perf_auto_unload_translation", False)

    closed_keys: list[str] = []

    class _FakeProc:
        def __init__(self, pid: int) -> None:
            self.pid = pid
            self.alive = True

        def poll(self) -> int | None:
            return None if self.alive else 0

    ocr_proc = _FakeProc(99901)
    argos_proc = _FakeProc(99902)

    now = time.monotonic()
    ocr_child = SimpleNamespace(process=ocr_proc, started_at=now - 600, last_used_at=now - 400)
    argos_child = SimpleNamespace(process=argos_proc, started_at=now - 600, last_used_at=now - 400)

    def _close_ocr() -> None:
        ocr_proc.alive = False
        closed_keys.append("ocr_neural")

    def _close_argos() -> None:
        argos_proc.alive = False
        closed_keys.append("argos:Argos Translate")

    fake_ocr_backend = SimpleNamespace(
        name="PaddleOCR",
        config=SimpleNamespace(device="gpu"),
        _child=ocr_child,
        close=_close_ocr,
    )
    fake_argos_backend = SimpleNamespace(
        name="Argos Translate",
        _child=argos_child,
        close=_close_argos,
    )

    fake_ctrl = SimpleNamespace(
        settings=s,
        ocr=SimpleNamespace(_backend=fake_ocr_backend, busy=True, close_worker=_close_ocr),
        _backends={"Argos Translate": fake_argos_backend},
        _libre_server_process=None,
        _translation_warmup_key=None,
        tts=SimpleNamespace(_procs={}, _active_cancel=None, stop_engine=lambda _e: None),
        stop_local_libretranslate_server=lambda: None,
    )

    monkeypatch.setattr(
        "screen_translate.core.performance.sample_process_metrics",
        lambda pid: ProcessSample(pid=pid, rss_bytes=650_000_000 if pid == 99901 else 200_000_000, cpu_time_seconds=1.0),
    )

    mgr = PerformanceManager(fake_ctrl)  # type: ignore[arg-type]
    try:
        # Use synchronous stop for deterministic test verification
        orig_stop = mgr.stop_worker
        monkeypatch.setattr(mgr, "stop_worker", lambda key, *, async_stop=True: orig_stop(key, async_stop=False))

        # 1. OCR is busy -> must NOT unload; Translation auto-unload is disabled -> must NOT unload
        mgr._on_tick()
        assert closed_keys == []

        # 2. OCR becomes idle (still 400s > 300s timeout) -> must unload OCR only
        fake_ctrl.ocr.busy = False
        mgr._on_tick()
        assert closed_keys == ["ocr_neural"]
        assert argos_proc.alive is True

        # 3. Enable translation auto-unload -> next tick unloads Argos
        s.set("perf_auto_unload_translation", True)
        mgr._on_tick()
        assert "argos:Argos Translate" in closed_keys
        assert argos_proc.alive is False
    finally:
        mgr.shutdown()


def test_settings_performance_page_renders_and_persists_policy(
    app, monkeypatch, tmp_path: Path
) -> None:
    """Settings → Performance opens cleanly, shows KPIs & workers, and persists settings."""
    from screen_translate.ui.controller import AppController
    from screen_translate.ui.pages.settings.performance import PerformancePolicyGroup
    from screen_translate.ui.pages.settings_page import SettingsPage

    monkeypatch.setattr(settings_module, "SETTINGS_PATH", str(tmp_path / "settings.ini"))
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.refresh_all", lambda _s: None)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.is_ready", lambda *_a: True)
    monkeypatch.setattr("screen_translate.ui.ocr_controller.OCRController.warmup_active_engine", lambda _s: None)

    s = SettingsManager()
    ctrl = AppController(s)
    assert ctrl.performance.idle_timeout_seconds() == 3600
    s.set("perf_idle_timeout_minutes", 17)
    sp = SettingsPage(ctrl)
    try:
        sp.open_page("Performance")
        QTest.qWait(80)
        app.processEvents()
        perf_widget = sp._pages.currentWidget()
        assert perf_widget is not None
        assert perf_widget.objectName() == "SettingsPerformancePage"
        policy = perf_widget.findChild(PerformancePolicyGroup)
        assert policy.timeout.value() == 17
        assert ctrl.performance.idle_timeout_seconds() == 17 * 60
        policy.timeout.setValue(60)
        assert s.get("perf_idle_timeout_minutes") == 60
        assert hasattr(perf_widget, "mem_kpi")
        assert hasattr(perf_widget, "sparkline")
        assert hasattr(perf_widget, "workers_card")
        assert perf_widget.mem_kpi.value_lbl.text() != "—"
    finally:
        sp.close()
        sp.deleteLater()
        app.sendPostedEvents(sp, QEvent.Type.DeferredDelete)
        ctrl.shutdown()
        app.processEvents()
