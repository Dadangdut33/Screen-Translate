"""Main application window using QFluentWidgets' FluentWindow shell."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from functools import lru_cache
from typing import TYPE_CHECKING, Any

import pycountry
from PyQt6.QtCore import (
    QEvent,
    QObject,
    QPoint,
    QRectF,
    QRunnable,
    QSize,
    Qt,
    QTimer,
    pyqtSignal,
    pyqtSlot,
)
from PyQt6.QtGui import QCloseEvent, QColor, QIcon, QPainter, QResizeEvent, QShowEvent
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMenu,
    QSizePolicy,
    QSplitter,
    QSplitterHandle,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    ComboBox,
    FluentWindow,
    IndeterminateProgressBar,
    InfoBar,
    InfoBarPosition,
    MessageBox,
    NavigationItemPosition,
    PushButton,
    ToggleToolButton,
    ToolButton,
    isDarkTheme,
    themeColor,
)
from qfluentwidgets import (
    FluentIcon as FIF,
)
from qfluentwidgets.common.router import qrouter

from screen_translate import __version__
from screen_translate.config.capture_presets import load_capture_presets
from screen_translate.core.ocr.catalog import NEURAL_ENGINES, VISION_ENGINE, parse_ocr_model_entry
from screen_translate.ui.pages.anki_page import AnkiPage, edit_flashcard
from screen_translate.ui.theme.style_sheet import StyleSheet
from screen_translate.ui.theme.utils import load_icon
from screen_translate.ui.widgets import (
    DictionaryTextEdit,
    SuggestionComboBox,
    language_flag_icon,
)
from screen_translate.ui.widgets.capture_preset_dialog import format_preset_languages
from screen_translate.ui.widgets.icons import (
    load_colored_qta_icon,
    load_primary_qta_icon,
    load_qta_icon,
)
from screen_translate.ui.widgets.smooth_scroll import SmoothScrollArea
from screen_translate.ui.window_geometry import fit_window, restore_state, save_window

if TYPE_CHECKING:
    from screen_translate.core.translation.base import TranslationBackend
    from screen_translate.ui.controller import AppController
    from screen_translate.ui.windows.ocr_onboarding import OCROnboardingWindow

logger = logging.getLogger(__name__)

_APP_NAME = "Screen Translate"
_COMBOBOX_HEIGHT = 36
_SETTINGS_PLACEHOLDER_ROUTE = "settings_launch"
_LANGUAGE_NAME_OVERRIDES: dict[str, str] = {
    "auto": "Auto Detect",
    "zh-CN": "Chinese (Simplified)",
    "zh-TW": "Chinese (Traditional)",
    "iw": "Hebrew",
    "jw": "Javanese",
    "mni-Mtei": "Manipuri (Meitei)",
    "pa-Arab": "Punjabi (Arabic)",
    "pt-PT": "Portuguese (Portugal)",
    "fr-CA": "French (Canada)",
    "fa-AF": "Dari",
    "ms-Arab": "Malay (Arabic)",
    "iu-Latn": "Inuktitut (Latin)",
    "sat-Latn": "Santali (Latin)",
    "crh-Latn": "Crimean Tatar (Latin)",
    "ber-Latn": "Berber (Latin)",
}
_OCR_INCOMPATIBLE_SUFFIX = "  ⚠"


@lru_cache(maxsize=512)
def _cached_pycountry_language_name(code: str) -> str:
    override = _LANGUAGE_NAME_OVERRIDES.get(code)
    if override:
        return override

    normalized = code.replace("_", "-")
    try:
        if "-" in normalized:
            language_part, script_or_region = normalized.split("-", 1)
            language = pycountry.languages.get(
                alpha_2=language_part
            ) or pycountry.languages.get(alpha_3=language_part)
            if language is not None:
                region = pycountry.countries.get(alpha_2=script_or_region.upper())
                if region is not None:
                    return f"{language.name} ({region.name})"
        language = pycountry.languages.get(
            alpha_2=normalized.lower()
        ) or pycountry.languages.get(alpha_3=normalized.lower())
        if language is not None:
            return str(language.name)
    except KeyError, AttributeError:
        pass

    return code


def language_base_label(code: str, backend: object = None) -> str:
    """Return the human-friendly label for a language code without compatibility suffixes."""
    if backend is not None:
        backend_label = getattr(backend, "language_display_name", None)
        if callable(backend_label):
            try:
                label = str(backend_label(code)).strip()
                if label:
                    return label
            except Exception:
                pass
    return _cached_pycountry_language_name(code)


def language_display_code(code: str, backend: object = None) -> str:
    """Return the short visible code used in UI for a backend language entry."""
    if backend is not None:
        backend_code = getattr(backend, "language_display_code", None)
        if callable(backend_code):
            try:
                label_code = str(backend_code(code)).strip()
                if label_code:
                    return label_code
            except Exception:
                pass
    return code


def format_language_label(
    code: str,
    *,
    backend: object = None,
    prefix_code: bool = True,
    incompatible: bool = False,
) -> str:
    """Format a language entry consistently as ``[CODE] Language Name`` or ``Language Name``."""
    label = language_base_label(code, backend)
    if prefix_code:
        display_code = language_display_code(code, backend)
        label = f"[{display_code.upper()}] {label}"
    if incompatible:
        return f"{label}{_OCR_INCOMPATIBLE_SUFFIX}"
    return label


def sort_language_codes(
    languages: list[str],
    *,
    backend: object = None,
    keep_auto_first: bool = True,
) -> list[str]:
    """Sort language codes by human-readable language name while keeping Auto first."""
    unique = list(dict.fromkeys(languages))
    if not unique:
        return unique

    def sort_key(code: str) -> tuple[str, str]:
        return (
            language_base_label(code, backend).casefold(),
            code.casefold(),
        )

    if keep_auto_first and "auto" in unique:
        return [
            "auto",
            *sorted((code for code in unique if code != "auto"), key=sort_key),
        ]
    if keep_auto_first and "Auto" in unique:
        return [
            "Auto",
            *sorted((code for code in unique if code != "Auto"), key=sort_key),
        ]
    return sorted(unique, key=sort_key)


class _LanguageLoadSignals(QObject):
    """Signals emitted by background language-loading work."""

    finished = pyqtSignal(int, object, object, bool)
    error = pyqtSignal(int, str)


class _LanguageLoadWorker(QRunnable):
    """Load backend language data off the UI thread."""

    def __init__(
        self,
        request_id: int,
        backend: object,
        source_code: str,
        *,
        target_only: bool = False,
    ) -> None:
        super().__init__()
        self.request_id = request_id
        self.backend = backend
        self.source_code = source_code
        self.target_only = target_only
        self.signals = _LanguageLoadSignals()
        self.setAutoDelete(True)

    @pyqtSlot()
    def run(self) -> None:
        try:
            langs = (
                []
                if self.target_only
                else (
                    list(self.backend.available_languages())
                    if self.backend is not None
                    and hasattr(self.backend, "available_languages")
                    else []
                )
            )
            if self.backend is not None and hasattr(
                self.backend, "available_target_languages"
            ):
                targets = list(
                    self.backend.available_target_languages(self.source_code)
                )
            else:
                targets = [lang for lang in langs if lang not in {"auto", "Auto"}]
            self.signals.finished.emit(
                self.request_id, langs, targets, self.target_only
            )
        except Exception as exc:
            self.signals.error.emit(self.request_id, str(exc))


class _DeepLQuotaSignals(QObject):
    """Signals emitted by background DeepL quota lookups."""

    finished = pyqtSignal(dict)
    error = pyqtSignal(str)


class _DeepLQuotaWorker(QRunnable):
    """Fetch DeepL quota off the UI thread."""

    def __init__(self, backend: object) -> None:
        super().__init__()
        self.backend = backend
        self.signals = _DeepLQuotaSignals()
        self.setAutoDelete(True)

    @pyqtSlot()
    def run(self) -> None:
        try:
            getter = getattr(self.backend, "get_usage_info", None)
            if not callable(getter):
                raise RuntimeError("DeepL backend does not support usage lookup.")
            usage = getter()
            self.signals.finished.emit(dict(usage))
        except Exception as exc:
            self.signals.error.emit(str(exc) or type(exc).__name__)


class _WorkspaceSplitterHandle(QSplitterHandle):
    """Theme-aware splitter handle with a centered grip pill instead of a solid bar."""

    def __init__(self, orientation: Qt.Orientation, parent: QSplitter) -> None:
        super().__init__(orientation, parent)
        self._hovered = False
        self._pressed = False
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def enterEvent(self, event: object) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)  # type: ignore[arg-type]

    def leaveEvent(self, event: object) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)  # type: ignore[arg-type]

    def mousePressEvent(self, event: object) -> None:
        self._pressed = True
        self.update()
        super().mousePressEvent(event)  # type: ignore[arg-type]

    def mouseReleaseEvent(self, event: object) -> None:
        self._pressed = False
        self.update()
        super().mouseReleaseEvent(event)  # type: ignore[arg-type]

    def paintEvent(self, event: object) -> None:
        """Draw only a subtle centered grip pill so the handle stays transparent."""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)

        if self._pressed:
            pill_color = themeColor()
        elif isDarkTheme():
            pill_color = QColor(255, 255, 255, 92 if self._hovered else 42)
        else:
            pill_color = QColor(0, 0, 0, 82 if self._hovered else 36)

        painter.setBrush(pill_color)
        if self.orientation() == Qt.Orientation.Vertical:
            grip_w = min(48.0, max(24.0, self.width() * 0.08))
            grip_h = 4.0
        else:
            grip_w = 4.0
            grip_h = min(48.0, max(24.0, self.height() * 0.08))
        rect = QRectF(
            (self.width() - grip_w) / 2.0,
            (self.height() - grip_h) / 2.0,
            grip_w,
            grip_h,
        )
        painter.drawRoundedRect(rect, 2.0, 2.0)


class _WorkspaceSplitter(QSplitter):
    """Vertical workspace splitter using ``_WorkspaceSplitterHandle``."""

    def createHandle(self) -> QSplitterHandle:
        return _WorkspaceSplitterHandle(self.orientation(), self)


class _PageScrollArea(SmoothScrollArea):
    """Simple scroll wrapper used for long stacked pages."""

    def __init__(
        self,
        widget: QWidget,
        parent: QWidget | None = None,
        *,
        horizontal_scroll: bool = False,
    ) -> None:
        super().__init__(parent)
        widget.show()
        container = QWidget(self)
        container.setObjectName("ContentScrollContainer")
        container_layout = QVBoxLayout(container)
        container_layout.setContentsMargins(0, 0, 12, 0)
        container_layout.setSpacing(0)
        container_layout.addWidget(widget)

        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
            if horizontal_scroll
            else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.enableTransparentBackground()
        self.setFrameShape(self.Shape.NoFrame)
        self.viewport().setObjectName("ContentScrollViewport")
        self.setWidget(container)
        self.setObjectName("ContentScrollArea")


class MainWindow(FluentWindow):
    """Primary application shell.

    Contains the query/result text areas, toolbar with language selectors,
    menubar, system tray icon, and status bar.
    """

    def __init__(self, controller: AppController) -> None:
        """Create the main window.

        Args:
            controller: Application controller that owns this window.
        """
        # FluentWindow can deliver resize events during its constructor on Windows.
        # Suppress persistence until our controller and saved geometry are ready.
        self._applying_saved_size = True
        self._initial_size_applied = False
        super().__init__()
        self.controller = controller
        self._size_timer = QTimer(self)
        self._size_timer.setSingleShot(True)
        self._size_timer.timeout.connect(self._save_pending_size)
        self._pending_size = QSize()
        self._notified_hidden = False
        self._is_quitting = False
        self._history_page: QWidget | None = None
        self._log_page: QWidget | None = None
        self._ocr_images_page: QWidget | None = None
        self._about_page: QWidget | None = None
        self._settings_page: QWidget | None = None
        self._ocr_onboarding: OCROnboardingWindow | None = None
        self._capture_nav_items: list[QWidget] = []
        self._lang_request_id = 0
        self._lang_loading = False
        self._deepl_quota_in_flight = False
        self._deepl_quota_refresh_pending = False
        self._deepl_quota_last_fetch = 0.0
        self._active_deepl_quota_worker: _DeepLQuotaWorker | None = None
        self._deepl_quota_refresh_timer = QTimer(self)
        self._deepl_quota_refresh_timer.setSingleShot(True)
        self._deepl_quota_refresh_timer.timeout.connect(
            lambda: self._refresh_deepl_quota(force=True)
        )

        self.setWindowTitle(f"{_APP_NAME} v{__version__}")
        self.setMinimumSize(QSize(700, 300))
        self._apply_initial_size()
        StyleSheet.MAIN_WINDOW.apply(self)

        icon = load_icon()
        if not icon.isNull():
            self.setWindowIcon(icon)

        self._build_ui()
        self._build_tray()
        self._connect_signals()
        self._restore_state()
        # Remain guarded while startup attaches pages and Windows creates the native window.

    def _apply_initial_size(self) -> None:
        """Apply either the saved size or the configured initial size."""
        settings = self.controller.settings
        width = max(700, int(settings.get("main_window_initial_width", 950)))
        height = max(300, int(settings.get("main_window_initial_height", 600)))
        raw_saved = settings.get("main_window_size", "")
        if bool(settings.get("save_main_window_size", True)) and raw_saved:
            try:
                if isinstance(raw_saved, (list, tuple)) and len(raw_saved) >= 2:
                    width = max(700, int(str(raw_saved[0]).strip()))
                    height = max(300, int(str(raw_saved[1]).strip()))
                else:
                    saved = str(raw_saved).strip()
                    sep = "x" if "x" in saved.lower() else ","
                    width_text, height_text = saved.lower().split(sep, 1)
                    width = max(700, int(width_text.strip()))
                    height = max(300, int(height_text.strip()))
            except ValueError, TypeError:
                logger.warning("Invalid main_window_size setting: %r", raw_saved)
        was_applying_saved_size = self._applying_saved_size
        self._applying_saved_size = True
        try:
            fit_window(self, QSize(width, height))
        finally:
            self._applying_saved_size = was_applying_saved_size

    def _save_pending_size(self) -> None:
        self._size_timer.stop()
        size, self._pending_size = self._pending_size, QSize()
        if size.isValid() and self.controller.settings.get("save_main_window_size", True):
            value = f"{size.width()}x{size.height()}"
            if self.controller.settings.get("main_window_size", "") != value:
                self.controller.settings.set("main_window_size", value)

    def _persist_window_size(self) -> None:
        """Persist the current main window size when enabled."""
        if self._applying_saved_size or not self.controller.settings.get("save_main_window_size", True):
            return
        self._save_pending_size()
        save_window(self, self.controller.settings, "main_window")

    def changeEvent(self, event: QEvent | None) -> None:
        super().changeEvent(event)
        if event is not None and event.type() == QEvent.Type.WindowStateChange:
            self._persist_window_size()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        """Create the FluentWindow content and page content."""
        self.widgetLayout.removeWidget(self.stackedWidget)
        self.stackedWidget.setObjectName("MainStackedWidget")
        content_shell = QWidget(self)
        content_shell.setObjectName("MainContentShell")
        content_layout = QVBoxLayout(content_shell)
        content_layout.setContentsMargins(0, 0, 18, 12)
        content_layout.setSpacing(10)
        content_layout.addWidget(self.stackedWidget, 1)
        self.widgetLayout.addWidget(content_shell, 1)

        from screen_translate.ui.pages.tools_page import ToolsPage

        self._workspace_page = self._wrap_scroll_page(self._build_workspace_page())
        self._workspace_page.setObjectName("translate")
        self._tools_content = ToolsPage(self)
        self._tools_page = self._wrap_scroll_page(self._tools_content)
        self._tools_page.setObjectName("tools")

        self.navigationInterface.addItemHeader("Pages", NavigationItemPosition.SCROLL)
        self._add_sub_interface(self._workspace_page, FIF.EDIT, "Translate", position=NavigationItemPosition.SCROLL)
        self._add_sub_interface(self._tools_page, FIF.APPLICATION, "Tools", position=NavigationItemPosition.SCROLL)
        self._anki_host = QVBoxLayout()
        self._anki_host.setContentsMargins(0, 0, 0, 0)
        anki_host = QWidget()
        anki_host.setLayout(self._anki_host)
        self._anki_page = self._embed_page_widget(
            anki_host, "anki", load_qta_icon("mdi6.cards-outline"), "Anki", NavigationItemPosition.SCROLL,
        )
        self._reader_host = QVBoxLayout()
        self._reader_host.setContentsMargins(0, 0, 0, 0)
        reader_host = QWidget()
        reader_host.setLayout(self._reader_host)
        self._reader_page = self._embed_page_widget(
            reader_host,
            "reader",
            load_qta_icon("mdi6.book-open-page-variant-outline"),
            "Reader",
            NavigationItemPosition.SCROLL,
        )
        self.stackedWidget.currentChanged.connect(self._refresh_review_pages)

        self.switchTo(self._workspace_page)
        self.navigationInterface.setCurrentItem("translate")

        status_host = QWidget(content_shell)
        status_layout = QHBoxLayout(status_host)
        status_layout.setContentsMargins(16, 0, 16, 6)
        status_layout.setSpacing(10)
        self._lbl_deepl_quota = QLabel("", status_host)
        self._lbl_deepl_quota.setObjectName("MainDeepLQuotaLabel")
        self._lbl_deepl_quota.setVisible(False)
        status_layout.addWidget(self._lbl_deepl_quota)
        status_layout.addStretch(1)
        self._progress_label = QLabel("Working...", status_host)
        self._progress_label.setVisible(False)
        status_layout.addWidget(self._progress_label)
        self.progress = IndeterminateProgressBar(status_host, start=False)
        self.progress.setVisible(False)
        self.progress.setFixedWidth(180)
        self.progress.setFixedHeight(8)
        self.progress.setStyleSheet("""
            IndeterminateProgressBar {
                background-color: rgba(255, 255, 255, 0.10);
                border: 1px solid rgba(255, 255, 255, 0.08);
                border-radius: 4px;
            }
            IndeterminateProgressBar::chunk {
                background-color: #2de2ff;
                border-radius: 4px;
            }
            """)
        status_layout.addWidget(self.progress)
        content_layout.addWidget(status_host)

    def _build_workspace_page(self) -> QWidget:
        """Build the main translation workspace page."""
        page = QWidget(self)
        page.setObjectName("WorkspacePage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(8)

        controls = QWidget(page)
        controls_layout = QHBoxLayout(controls)
        controls_layout.setContentsMargins(0, 0, 0, 0)
        controls_layout.setSpacing(8)

        self.btn_translate = ToolButton(load_qta_icon("mdi6.translate"), controls)
        self.btn_translate.setObjectName("WorkspaceActionButton")
        self.btn_translate.setToolTip("Translate typed text (no OCR)")
        self.btn_translate.setFixedSize(38, 38)
        self.btn_translate.setIconSize(QSize(18, 18))
        controls_layout.addWidget(self.btn_translate)

        self.btn_capture = ToolButton(load_qta_icon("mdi6.camera-outline"), controls)
        self.btn_capture.setObjectName("WorkspaceActionButton")
        self.btn_capture.setToolTip(
            "Capture the region inside the Capture Window and translate"
        )
        self.btn_capture.setFixedSize(38, 38)
        self.btn_capture.setIconSize(QSize(18, 18))
        controls_layout.addWidget(self.btn_capture)

        self.btn_snip = ToolButton(load_qta_icon("mdi6.crop"), controls)
        self.btn_snip.setObjectName("WorkspaceActionButton")
        self.btn_snip.setToolTip(
            "Draw a selection on any monitor to capture and choose an action"
        )
        self.btn_snip.setFixedSize(36, 36)
        self.btn_snip.setIconSize(QSize(18, 18))
        controls_layout.addWidget(self.btn_snip)

        self.btn_snip_lens = ToolButton(load_qta_icon("mdi6.google-lens"), controls)
        self.btn_snip_lens.setObjectName("WorkspaceActionButton")
        self.btn_snip_lens.setAccessibleName("Area Translate Overlay (Lens)")
        self.btn_snip_lens.setToolTip(
            "Select an area and show translated text overlaid directly on the image"
        )
        self.btn_snip_lens.setFixedSize(36, 36)
        self.btn_snip_lens.setIconSize(QSize(18, 18))
        controls_layout.addWidget(self.btn_snip_lens)

        self.btn_clear = ToolButton(load_qta_icon("mdi6.broom"), controls)
        self.btn_clear.setObjectName("WorkspaceActionButton")
        self.btn_clear.setToolTip("Clear both text areas")
        self.btn_clear.setFixedSize(36, 36)
        self.btn_clear.setIconSize(QSize(18, 18))
        controls_layout.addWidget(self.btn_clear)

        self.btn_ocr_setup = ToolButton(load_qta_icon("mdi6.cog-outline"), controls)
        self.btn_ocr_setup.setAccessibleName("Set up OCR")
        self.btn_ocr_setup.setToolTip("Set up OCR")
        self.btn_ocr_setup.setFixedSize(32, 32)
        controls_layout.addWidget(self.btn_ocr_setup)

        self.cb_ocr = ComboBox(controls)
        self.cb_ocr.setObjectName("main_ocr_engine")
        self.cb_ocr.setPlaceholderText("Not ready")
        self.cb_ocr.setMinimumWidth(135)
        self.cb_ocr.setMaximumWidth(240)
        controls_layout.addWidget(self.cb_ocr, 1)

        self.btn_ocr_model_warning = ToolButton(
            load_colored_qta_icon("mdi6.alert-outline", "#d97706"), controls
        )
        self.btn_ocr_model_warning.setAccessibleName("OCR model warning")
        self.btn_ocr_model_warning.setToolTip("See which OCR model this language needs")
        self.btn_ocr_model_warning.setFixedSize(32, 32)
        self.btn_ocr_model_warning.clicked.connect(self._show_ocr_model_warning)
        self.btn_ocr_model_warning.hide()
        self._ocr_model_warning = ""
        controls_layout.addWidget(self.btn_ocr_model_warning)

        self.cb_engine = SuggestionComboBox()
        self.cb_engine.setMinimumWidth(110)
        self.cb_engine.setMaximumHeight(_COMBOBOX_HEIGHT)
        self.cb_engine.setPlaceholderText("Translation provider")
        self.cb_engine.setToolTip("Translation provider")
        controls_layout.addWidget(self.cb_engine, 2)

        self.btn_ocr_refresh = ToolButton(load_qta_icon("mdi6.refresh"), controls)
        self.btn_ocr_refresh.setAccessibleName("Refresh OCR status")
        self.btn_ocr_refresh.setToolTip("Refresh OCR runtimes and downloaded models")
        self.btn_ocr_refresh.setFixedSize(32, 32)
        controls_layout.addWidget(self.btn_ocr_refresh)

        languages = QWidget(page)
        languages_layout = QHBoxLayout(languages)
        languages_layout.setContentsMargins(0, 0, 0, 0)
        languages_layout.setSpacing(8)
        languages_layout.addWidget(QLabel("From:"))
        self.cb_source = SuggestionComboBox()
        self.cb_source.setMinimumWidth(105)
        self.cb_source.setMaximumHeight(_COMBOBOX_HEIGHT)
        self.cb_source.setPlaceholderText("Source language")
        self.cb_source.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        languages_layout.addWidget(self.cb_source, 1)

        languages_layout.addWidget(QLabel("To:"))
        self.cb_target = SuggestionComboBox()
        self.cb_target.setMinimumWidth(105)
        self.cb_target.setMaximumHeight(_COMBOBOX_HEIGHT)
        self.cb_target.setPlaceholderText("Target language")
        self.cb_target.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        languages_layout.addWidget(self.cb_target, 1)

        self.btn_swap = ToolButton(load_qta_icon("mdi6.swap-horizontal"), controls)
        self.btn_swap.setObjectName("WorkspaceActionButton")
        self.btn_swap.setToolTip("Swap source and target languages and text")
        self.btn_swap.setFixedSize(38, 38)
        self.btn_swap.setIconSize(QSize(18, 18))
        languages_layout.addWidget(self.btn_swap)

        self.btn_language_help = ToolButton(
            load_qta_icon("mdi6.help-circle-outline"), controls
        )
        self.btn_language_help.setObjectName("WorkspaceActionButton")
        self.btn_language_help.setToolTip("Explain OCR compatibility markers")
        self.btn_language_help.setFixedSize(36, 36)
        self.btn_language_help.setIconSize(QSize(18, 18))
        languages_layout.addWidget(self.btn_language_help)

        self.btn_dict_mode = ToggleToolButton(languages)
        self.btn_dict_mode.setObjectName("WorkspaceActionButton")
        self.btn_dict_mode.setFixedSize(36, 36)
        self.btn_dict_mode.setIconSize(QSize(18, 18))
        dict_on = bool(self.controller.settings.get("dictionary_hover_mode", True))
        self.btn_dict_mode.setChecked(dict_on)
        self._refresh_dict_mode_icon(dict_on)
        self._update_dict_mode_tooltip(dict_on)
        languages_layout.addWidget(self.btn_dict_mode)

        self.chk_no_translation = ToggleToolButton(languages)
        self.chk_no_translation.setObjectName("WorkspaceActionButton")
        self.chk_no_translation.setFixedSize(36, 36)
        self.chk_no_translation.setIconSize(QSize(18, 18))
        self._refresh_no_translation_icon(False)
        languages_layout.addWidget(self.chk_no_translation)
        layout.addWidget(controls)
        layout.addWidget(languages)

        splitter = _WorkspaceSplitter(Qt.Orientation.Vertical)
        splitter.setObjectName("WorkspaceSplitter")
        splitter.setHandleWidth(10)

        self.tb_query = DictionaryTextEdit()
        self.tb_query.set_dictionary_hover_mode(dict_on)
        self.tb_query.setPlaceholderText("Paste or type text here to translate…")
        self.tb_query.setAcceptRichText(False)

        self.tb_result = DictionaryTextEdit()
        self.tb_result.set_dictionary_hover_mode(dict_on)
        self.tb_result.setPlaceholderText("Translation result will appear here…")
        self.tb_result.setReadOnly(False)
        self.tb_query.setProperty("allowAnkiCards", True)
        self.tb_result.setProperty("allowAnkiCards", True)
        self.tb_query.anki_card_requested.connect(lambda text: self._save_workspace_pair(as_card=True, source=text))
        self.tb_result.anki_card_requested.connect(lambda text: self._save_workspace_pair(as_card=True, target=text))

        splitter.addWidget(self.tb_query)
        splitter.addWidget(self.tb_result)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 1)
        layout.addWidget(splitter, 1)
        return page

    def _add_navigation_items(self) -> None:
        """Add one-shot capture actions after the pages in the scrollable sidebar."""
        self.navigationInterface.addSeparator(NavigationItemPosition.SCROLL)
        self.navigationInterface.addItemHeader("Capture actions", NavigationItemPosition.SCROLL)

        for route_key, icon, text, slot in [
            ("capture_window", FIF.CAMERA, "Capture Window", self._open_capture_window),
            (
                "snip",
                load_qta_icon("mdi6.crop"),
                "Snip & Translate",
                self._trigger_snip,
            ),
            (
                "snip_lens",
                load_qta_icon("mdi6.google-lens"),
                "Area Translate Overlay",
                self._trigger_snip_lens,
            ),
        ]:
            item = self.navigationInterface.addItem(
                routeKey=route_key,
                icon=icon,
                text=text,
                onClick=slot,
                selectable=False,
                position=NavigationItemPosition.SCROLL,
            )
            self._capture_nav_items.append(item)
        self.refresh_ocr_compatibility_state()

    def register_internal_pages(
        self,
        history_page: QWidget,
        log_page: QWidget,
        ocr_images_page: QWidget,
        about_page: QWidget,
        settings_page: QWidget | None = None,
    ) -> None:
        """Embed auxiliary windows into the main stacked area."""
        self._history_page = self._embed_page_widget(
            history_page, "history", FIF.HISTORY, "History", NavigationItemPosition.SCROLL
        )
        self._ocr_images_page = self._embed_page_widget(
            ocr_images_page,
            "ocr_images",
            FIF.PHOTO,
            "OCR Images",
            NavigationItemPosition.SCROLL,
        )
        self._log_page = self._embed_page_widget(
            log_page,
            "log",
            load_qta_icon("mdi6.console"),
            "Log",
            NavigationItemPosition.SCROLL,
        )
        self._about_page = self._embed_page_widget(
            about_page, "about", FIF.INFO, "About", NavigationItemPosition.BOTTOM
        )
        if settings_page is not None:
            self.register_settings_page(settings_page)
        else:
            self._ensure_settings_placeholder()
        self._add_navigation_items()

    def register_settings_page(self, settings_page: QWidget) -> None:
        """Embed the settings page into the main stacked area."""
        self._remove_settings_placeholder()
        self._settings_page = self._embed_page_widget(
            settings_page,
            "settings",
            FIF.SETTING,
            "Settings",
            NavigationItemPosition.BOTTOM,
            horizontal_scroll=True,
        )

    def _ensure_settings_placeholder(self) -> None:
        """Show a lightweight Settings nav item before the real page is built."""
        if self._settings_page is not None:
            return
        self.navigationInterface.addItem(
            routeKey=_SETTINGS_PLACEHOLDER_ROUTE,
            icon=FIF.SETTING,
            text="Settings",
            onClick=self._open_settings,
            selectable=False,
            position=NavigationItemPosition.BOTTOM,
            tooltip=None,
        )

    def _remove_settings_placeholder(self) -> None:
        """Remove the temporary Settings nav item if it exists."""
        try:
            self.navigationInterface.panel.removeWidget(_SETTINGS_PLACEHOLDER_ROUTE)
        except Exception:
            pass

    def _embed_page_widget(
        self,
        widget: QWidget,
        route_key: str,
        icon: object,
        text: str,
        position: NavigationItemPosition,
        *,
        horizontal_scroll: bool = False,
    ) -> QWidget:
        """Turn an auxiliary widget into a Fluent stacked page."""
        widget.setParent(None)
        widget.setWindowFlags(Qt.WindowType.Widget)
        scroll_page = self._wrap_scroll_page(
            widget, horizontal_scroll=horizontal_scroll
        )
        scroll_page.setObjectName(route_key)
        self._add_sub_interface(scroll_page, icon, text, position=position)
        return scroll_page

    def _add_sub_interface(
        self,
        interface: QWidget,
        icon: object,
        text: str,
        position: NavigationItemPosition = NavigationItemPosition.TOP,
        parent: QWidget | str | None = None,
        *,
        is_transparent: bool = False,
    ) -> QWidget:
        """Add a Fluent sub-interface without enabling the built-in nav tooltip."""
        if not interface.objectName():
            raise ValueError("The object name of `interface` can't be empty string.")

        parent_route_key = parent
        if parent and isinstance(parent, QWidget):
            parent_route_key = parent.objectName()
            if not parent_route_key:
                raise ValueError("The object name of `parent` can't be empty string.")

        interface.setProperty("isStackedTransparent", is_transparent)
        self.stackedWidget.addWidget(interface)

        route_key = interface.objectName()
        self.navigationInterface.addItem(
            routeKey=route_key,
            icon=icon,
            text=text,
            onClick=lambda: self.switchTo(interface),
            position=position,
            tooltip=None,
            parentRouteKey=parent_route_key,
        )

        if self.stackedWidget.count() == 1:
            self.stackedWidget.currentChanged.connect(self._onCurrentInterfaceChanged)
            self.navigationInterface.setCurrentItem(route_key)
            qrouter.setDefaultRouteKey(self.stackedWidget, route_key)

        self._updateStackedBackground()
        return interface

    def _wrap_scroll_page(
        self,
        widget: QWidget,
        *,
        horizontal_scroll: bool = False,
    ) -> _PageScrollArea:
        """Wrap a page widget in a Fluent scroll area."""
        return _PageScrollArea(
            widget, self.stackedWidget, horizontal_scroll=horizontal_scroll
        )

    def _show_stack_page(self, page: QWidget, route_key: str) -> None:
        """Show a stacked page and sync the Fluent navigation indicator."""
        self.switchTo(page)
        self.navigationInterface.setCurrentItem(route_key)

    def open_anki(self) -> None:
        self._show_stack_page(self._anki_page, "anki")
        self._anki_content().show_collection()

    def _anki_content(self) -> AnkiPage:
        item = self._anki_host.itemAt(0)
        if item is not None and isinstance(page := item.widget(), AnkiPage):
            return page
        page = AnkiPage(self.controller.settings)
        page.collection_changed.connect(self._on_main_anki_collection_changed)
        self._anki_host.addWidget(page)
        return page

    def open_reader(self) -> None:
        if self.stackedWidget.currentWidget() is self._reader_page:
            self._reader_content().refresh_library()
        else:
            self._show_stack_page(self._reader_page, "reader")

    def refresh_reader_languages(self) -> None:
        """Refresh an existing Reader without constructing it from the Settings page."""
        item = self._reader_host.itemAt(0)
        if item is not None and (page := item.widget()) is not None:
            page.refresh_language_display()

    def _reader_content(self) -> Any:
        from screen_translate.ui.pages.reader_page import ReaderPage

        item = self._reader_host.itemAt(0)
        if item is not None and isinstance(page := item.widget(), ReaderPage):
            return page
        page = ReaderPage(self.controller)
        page.anki_collection_changed.connect(self._on_reader_anki_collection_changed)
        self._reader_host.addWidget(page)
        return page

    def _on_main_anki_collection_changed(self) -> None:
        item = self._reader_host.itemAt(0)
        if item is not None and (page := item.widget()) is not None and hasattr(page, "refresh_open_anki_panels"):
            page.refresh_open_anki_panels()

    def _on_reader_anki_collection_changed(self) -> None:
        item = self._anki_host.itemAt(0)
        if item is not None and isinstance(page := item.widget(), AnkiPage):
            page.refresh_collection()

    def _refresh_review_pages(self, index: int) -> None:
        page = self.stackedWidget.widget(index)
        if page is self._anki_page:
            self._anki_content().refresh_collection()
        elif page is self._reader_page:
            # The constructor already performs the first library refresh.
            if self._reader_host.count():
                self._reader_content().refresh_library()
            else:
                self._reader_content()

    def _build_tray(self) -> None:
        """Build the system tray icon."""
        icon = load_icon()
        self._tray = QSystemTrayIcon(icon if not icon.isNull() else QIcon(), self)
        self._tray.setToolTip(f"{_APP_NAME} v{__version__}")

        tray_menu = QMenu()
        header_action = tray_menu.addAction(f"{_APP_NAME} v{__version__}")
        if header_action is not None:
            header_action.setEnabled(False)
        tray_menu.addSeparator()
        self._tray_capture_action = tray_menu.addAction(
            "Open Capture Window", self._open_capture_window
        )
        self._tray_snip_action = tray_menu.addAction(
            "Capture Region", self._trigger_snip
        )
        self._tray_presets_menu = tray_menu.addMenu("Capture Presets")
        if self._tray_presets_menu is not None:
            self._tray_presets_menu.aboutToShow.connect(self._populate_tray_presets_menu)
            self._populate_tray_presets_menu()
            preset_sig = getattr(self.controller, "capture_presets_changed", None)
            if preset_sig is not None:
                preset_sig.connect(self._populate_tray_presets_menu)
        tray_menu.addSeparator()
        view_sub = tray_menu.addMenu("View")
        if view_sub is not None:
            view_sub.addAction("Tools", self._open_tools_from_tray)
            view_sub.addAction(
                "History", lambda: self._open_page_from_tray(self._open_history)
            )
            view_sub.addAction(
                "OCR Images", lambda: self._open_page_from_tray(self._open_ocr_images)
            )
            view_sub.addAction("Log", lambda: self._open_page_from_tray(self._open_log))
            view_sub.addAction(
                "Settings", lambda: self._open_page_from_tray(self._open_settings)
            )
            view_sub.addSeparator()
            view_sub.addAction("Query Window", self._toggle_query_window)
            view_sub.addAction("Result Window", self._toggle_result_window)
            view_sub.addAction("Mask Window", self._toggle_mask_window)
        tray_menu.addAction("Toggle Main Window", self._toggle_main_window)
        tray_menu.addSeparator()
        tray_menu.addAction("Exit", self._quit_app)

        self._tray.setContextMenu(tray_menu)
        self._tray.activated.connect(self._on_tray_activated)
        self._tray.show()

    def _connect_signals(self) -> None:
        """Wire all widget signals to slots."""
        self.btn_translate.clicked.connect(self._on_translate_clicked)
        self.btn_capture.clicked.connect(self._on_capture_clicked)
        self.btn_snip.clicked.connect(self._trigger_snip)
        self.btn_snip_lens.clicked.connect(self._trigger_snip_lens)
        self.btn_swap.clicked.connect(self._swap_languages)
        self.btn_clear.clicked.connect(self._clear_text)
        self.btn_language_help.clicked.connect(self._show_language_help)
        self.btn_dict_mode.toggled.connect(self._on_dict_mode_toggled)
        self.tb_query.word_clicked.connect(self._on_query_word_clicked)
        self.tb_result.word_clicked.connect(self._on_result_word_clicked)
        self.cb_engine.committed.connect(self._on_engine_changed)
        self.chk_no_translation.toggled.connect(self._on_no_translation_toggled)
        self.cb_source.committed.connect(self._on_source_changed)
        self.cb_target.committed.connect(self._on_target_changed)
        self.cb_ocr.currentTextChanged.connect(self._on_ocr_engine_changed)
        self.btn_ocr_setup.clicked.connect(self._open_ocr_settings)
        self.btn_ocr_refresh.clicked.connect(self.controller.ocr.refresh_all)

        ctrl = self.controller
        ctrl.ocr_started.connect(self._on_busy)
        ctrl.translation_started.connect(self._on_busy)
        ctrl.status_idle.connect(self._on_idle)
        ctrl.ocr_completed.connect(self._on_ocr_result)
        ctrl.translation_completed.connect(self._on_translation_result)
        ctrl.lens_completed.connect(self._on_lens_completed)
        ctrl.translation_backends_reloaded.connect(self._restore_state)
        ctrl.translation_backends_loading.connect(self._on_backends_loading_changed)

    def _restore_state(self) -> None:
        """Populate comboboxes from settings."""
        s = self.controller.settings
        self.refresh_ocr_engines()

        # Engine list (real translation engines only; OCR-only mode uses chk_no_translation)
        saved_engine = str(s.get("engine", "translators-google"))
        no_translation = saved_engine == "None"
        display_engine = (
            str(s.get("last_translation_engine", "translators-google"))
            if no_translation
            else saved_engine
        )

        self.chk_no_translation.blockSignals(True)
        self.chk_no_translation.setChecked(no_translation)
        self.chk_no_translation.blockSignals(False)
        self._refresh_no_translation_icon(no_translation)

        self.cb_engine.blockSignals(True)
        self.cb_engine.clear()
        for name in self.controller.available_backend_names():
            if name != "None":
                self.cb_engine.addItem(name)
        self.cb_engine.refresh_completer()
        idx = self.cb_engine.findText(display_engine)
        if idx < 0:
            idx = 0
        if self.cb_engine.count() > 0:
            self.cb_engine.setCurrentIndex(max(0, idx))
        self.cb_engine.blockSignals(False)
        self._on_backends_loading_changed(
            not self.controller.translation_backends_ready()
        )
        self._refresh_lang_combos()
        self._refresh_deepl_quota()

    def _refresh_lang_combos(self) -> None:
        """Update source/target language combos for the active backend asynchronously."""
        s = self.controller.settings
        backend = self._language_backend()
        if backend is None:
            self._lang_request_id += 1
            self.cb_source.blockSignals(True)
            self.cb_target.blockSignals(True)
            self.cb_source.clear()
            self.cb_target.clear()
            self.cb_source.blockSignals(False)
            self.cb_target.blockSignals(False)
            self.cb_source.setEnabled(False)
            self.cb_target.setEnabled(False)
            self._set_languages_loading(False)
            self.refresh_ocr_compatibility_state()
            return

        saved_src = str(s.get("sourceLang", "auto"))
        request_source = saved_src or "auto"
        self._lang_request_id += 1
        request_id = self._lang_request_id
        worker = _LanguageLoadWorker(request_id, backend, request_source)
        worker.signals.finished.connect(self._on_languages_loaded)
        worker.signals.error.connect(self._on_languages_load_error)
        self._set_languages_loading(True)
        self.controller._pool.start(worker)

    def _language_backend(self) -> TranslationBackend | None:
        """Vision still needs language choices when typed translation is set to None."""
        backend = self.controller._backends.get(self.cb_engine.currentText())
        is_vision_fn = getattr(self.controller, "is_vision_ocr_engine", None)
        is_vision = (
            bool(is_vision_fn())
            if callable(is_vision_fn)
            else self.controller.active_ocr_backend_name() == VISION_ENGINE
        )
        if backend is None and is_vision:
            from screen_translate.core.translation.openai_compatible_backend import (
                OpenAICompatibleBackend,
                OpenAICompatibleConfig,
            )

            backend = OpenAICompatibleBackend(OpenAICompatibleConfig())
        return backend

    def _refresh_target_combo(
        self,
        target_candidates: list[str],
        *,
        saved_target: str | None = None,
    ) -> None:
        """Refresh the target-language combo for the selected source language."""
        self.cb_target.clear()
        self._populate_language_combo(
            self.cb_target,
            target_candidates,
            prefix_code=bool(
                self.controller.settings.get("show_source_language_codes", True)
            ),
            backend_name=self.cb_engine.currentText().strip(),
        )
        self.cb_target.refresh_completer()

        target_code = saved_target or str(
            self.controller.settings.get("targetLang", "en")
        )
        idx_tgt = self._find_language_index(self.cb_target, target_code)
        if idx_tgt < 0:
            idx_tgt = self._find_language_index(self.cb_target, "en")
        if idx_tgt < 0 and self.cb_target.count() > 0:
            idx_tgt = 0
        if idx_tgt >= 0:
            self.cb_target.setCurrentIndex(idx_tgt)

    def _populate_language_combo(
        self,
        combo: SuggestionComboBox,
        languages: list[str],
        *,
        mark_ocr_compat: bool = False,
        prefix_code: bool = False,
        incompatible_codes: set[str] | None = None,
        backend_name: str | None = None,
    ) -> None:
        """Populate a language combo with display labels while keeping the code as user data."""
        was_updates_enabled = combo.updatesEnabled()
        combo.setUpdatesEnabled(False)
        show_flags = bool(self.controller.settings.get("show_language_flags", True))
        try:
            for code in self._sorted_language_codes(
                languages,
                backend_name=backend_name,
                keep_auto_first=True,
            ):
                combo.addItem(
                    self._language_label(
                        code,
                        mark_ocr_compat=mark_ocr_compat,
                        prefix_code=prefix_code,
                        incompatible_codes=incompatible_codes,
                        backend_name=backend_name,
                    ),
                    icon=language_flag_icon(code) if show_flags else None,
                    userData=code,
                )
        finally:
            combo.setUpdatesEnabled(was_updates_enabled)

    def _language_label(
        self,
        code: str,
        *,
        mark_ocr_compat: bool = False,
        prefix_code: bool = False,
        incompatible_codes: set[str] | None = None,
        backend_name: str | None = None,
    ) -> str:
        """Return a human-friendly label for a backend language code."""
        backend = self.controller._backends.get(backend_name) if backend_name else None
        incompatible = bool(
            mark_ocr_compat
            and incompatible_codes is not None
            and code in incompatible_codes
        )
        return format_language_label(
            code,
            backend=backend,
            prefix_code=prefix_code,
            incompatible=incompatible,
        )

    def _ocr_incompatible_codes(
        self, languages: list[str], backend_name: str
    ) -> set[str]:
        """Return the set of translation language codes incompatible with current OCR settings."""
        return {
            code
            for code in languages
            if self.controller.resolve_ocr_language_for_backend(backend_name, code)
            is None
        }

    def _base_language_label(self, code: str, backend_name: str | None = None) -> str:
        """Return the human-friendly label for a language code without compatibility suffixes."""
        backend = self.controller._backends.get(backend_name) if backend_name else None
        return language_base_label(code, backend)

    def _display_language_code(self, code: str, backend_name: str | None = None) -> str:
        """Return the short visible code used in UI for a backend language entry."""
        backend = self.controller._backends.get(backend_name) if backend_name else None
        return language_display_code(code, backend)

    def _sorted_language_codes(
        self,
        languages: list[str],
        *,
        backend_name: str | None = None,
        keep_auto_first: bool = True,
    ) -> list[str]:
        """Sort codes by their visible language label instead of raw code."""
        backend = self.controller._backends.get(backend_name) if backend_name else None
        return sort_language_codes(
            languages,
            backend=backend,
            keep_auto_first=keep_auto_first,
        )

    def refresh_ocr_compatibility_state(self) -> None:
        """Refresh OCR action availability based on source-language compatibility."""
        selected_source = self.cb_source.currentData()
        disabled_reason = self.controller.capture_unavailable_reason(
            selected_source if isinstance(selected_source, str) else None
        )
        capture_enabled = not disabled_reason
        notice = ""
        engine, _ = parse_ocr_model_entry(self.controller.active_ocr_backend_name())
        if engine in NEURAL_ENGINES and isinstance(selected_source, str):
            notice = self.controller.ocr_source_model_notice(selected_source)
        self._ocr_model_warning = notice
        self.btn_ocr_model_warning.setVisible(bool(notice))

        self.btn_capture.setEnabled(capture_enabled)
        self.btn_snip.setEnabled(capture_enabled)
        self.btn_snip_lens.setEnabled(capture_enabled)
        self.btn_capture.setToolTip(
            disabled_reason
            or "Capture the region inside the Capture Window and translate"
        )
        self.btn_snip.setToolTip(
            disabled_reason
            or "Draw a selection on any monitor to capture and choose an action"
        )
        self.btn_snip_lens.setToolTip(
            disabled_reason
            or "Select an area and show translated text overlaid directly on the image"
        )
        self.cb_ocr.setToolTip(disabled_reason or "OCR engine")
        self.btn_ocr_setup.setToolTip(
            f"Set up OCR\n{disabled_reason}" if disabled_reason else "Set up OCR"
        )
        for name in ("_tray_snip_action", "_tray_capture_action"):
            action = getattr(self, name, None)
            if action is not None:
                action.setEnabled(capture_enabled)
        for item in self._capture_nav_items:
            item.setEnabled(capture_enabled)
        if self.controller.capture_window is not None:
            self.controller.capture_window.refresh_ocr_readiness()

    def set_ocr_busy(self, busy: bool) -> None:
        self.cb_ocr.setEnabled(not busy and self.cb_ocr.count() > 0)
        self.refresh_ocr_compatibility_state()

    def refresh_ocr_engines(self) -> None:
        """Offer only engines with a ready runtime and default-language model."""
        active = self.controller.active_ocr_backend_name()
        previous = getattr(self, "_language_ocr_engine", active)
        self._language_ocr_engine = active
        is_vision_fn = getattr(self.controller, "is_vision_ocr_engine", None)
        is_vision_pair = (
            bool(is_vision_fn(previous) or is_vision_fn(active))
            if callable(is_vision_fn)
            else VISION_ENGINE in {previous, active}
        )
        if (
            previous != active
            and is_vision_pair
            and self.controller._backends.get(self.cb_engine.currentText()) is None
        ):
            self._refresh_lang_combos()
        selectable_fn = getattr(self.controller.ocr, "selectable_engines", None)
        selectable_raw = selectable_fn() if callable(selectable_fn) else None
        if isinstance(selectable_raw, list) and all(
            isinstance(item, tuple) and len(item) == 2 for item in selectable_raw
        ):
            entries: list[tuple[str, str]] = selectable_raw
        else:
            entries = [(eng, "") for eng in self.controller.ocr.ready_engines()]

        self.cb_ocr.blockSignals(True)
        self.cb_ocr.clear()
        self.cb_ocr.setPlaceholderText("Choose OCR" if entries else "Not ready")
        for eng, warn in entries:
            label = f"{eng}{_OCR_INCOMPATIBLE_SUFFIX} ({warn})" if warn else eng
            self.cb_ocr.addItem(label, userData=eng)
        # Call setCurrentIndex AFTER setPlaceholderText: qfluentwidgets' setPlaceholderText
        # overwrites button text whenever currentIndex() <= 0 (e.g. Tesseract at index 0).
        idx = self.cb_ocr.findData(active)
        if idx < 0:
            idx = self.cb_ocr.findText(active)
        self.cb_ocr.setCurrentIndex(idx)
        self.cb_ocr.blockSignals(False)
        self.cb_ocr.setEnabled(bool(entries) and not self.controller.ocr.busy)
        # Update cached labels without requesting provider languages again for OCR-only changes.
        if self.cb_source.count() > 0:
            changed = False
            self.cb_source.blockSignals(True)
            self.cb_source.setUpdatesEnabled(False)
            try:
                backend_name = self.controller.active_backend_name()
                for index in range(self.cb_source.count()):
                    code = self.cb_source.itemData(index)
                    if not isinstance(code, str):
                        continue
                    prev_text = self.cb_source.itemText(index)
                    label = prev_text.removesuffix(_OCR_INCOMPATIBLE_SUFFIX)
                    if (
                        self.controller.resolve_ocr_language_for_backend(
                            backend_name, code
                        )
                        is None
                    ):
                        label += _OCR_INCOMPATIBLE_SUFFIX
                    if label != prev_text:
                        self.cb_source.setItemText(index, label)
                        changed = True
                if changed:
                    self.cb_source.refresh_completer()
            finally:
                self.cb_source.setUpdatesEnabled(True)
                self.cb_source.blockSignals(False)

    def _on_ocr_engine_changed(self, name: str) -> None:
        engine = str(self.cb_ocr.currentData() or name or "").strip()
        if engine:
            self.controller.set_active_ocr_backend(engine)

    def open_onboarding(self, *, reset_to_start: bool = False) -> None:
        """Open or raise the standalone setup & onboarding wizard without blocking translation."""
        from screen_translate.ui.windows.ocr_onboarding import OCROnboardingWindow

        if self._ocr_onboarding is None:
            self._ocr_onboarding = OCROnboardingWindow(self.controller, self)
        if reset_to_start:
            self._ocr_onboarding.reset_to_start()
        else:
            self._ocr_onboarding.refresh_status()
        self._ocr_onboarding.showNormal()
        self._ocr_onboarding.raise_()
        self._ocr_onboarding.activateWindow()

    def _show_ocr_setup(self) -> None:
        """Open or raise the standalone setup window without blocking translation."""
        self.open_onboarding(reset_to_start=False)

    def _maybe_show_ocr_onboarding(self) -> None:
        """Check persistent completion on the first visible launch (including tray startup)."""
        if (
            self.isVisible()
            and not self._is_quitting
            and not self.controller.settings.get("ocr_onboarding_completed", False)
        ):
            self._show_ocr_setup()

    def _find_language_index(self, combo: SuggestionComboBox, code: str) -> int:
        """Find the combobox index for a language code stored as user data."""
        for idx in range(combo.count()):
            if combo.itemData(idx) == code:
                return idx
        return -1

    def _persist_selected_language(self, combo: SuggestionComboBox, key: str) -> None:
        """Persist the currently selected language code."""
        code = combo.currentData()
        if isinstance(code, str) and code:
            self.controller.settings.set(key, code)

    # ------------------------------------------------------------------
    # Slots
    # ------------------------------------------------------------------

    @pyqtSlot()
    def _on_translate_clicked(self) -> None:
        """Translate typed text (no OCR)."""
        text = self.tb_query.toPlainText()
        if not text.strip():
            return
        self.controller.translate_text(text)

    @pyqtSlot()
    def _on_capture_clicked(self) -> None:
        """Trigger capture-window OCR."""
        if not self.btn_capture.isEnabled():
            return
        if self.controller.capture_window:
            self.controller.capture_window.trigger_capture()

    @pyqtSlot()
    def _trigger_snip(self) -> None:
        """Launch snip-and-translate mode across all monitors."""
        if not self.btn_snip.isEnabled():
            return
        self.controller._apply_pre_capture_visibility()
        self.controller.start_snip_capture()

    @pyqtSlot()
    def _trigger_snip_lens(self) -> None:
        """Launch direct area-translate overlay (Google Lens mode) across all monitors."""
        if not self.btn_snip_lens.isEnabled():
            return
        self.controller._apply_pre_capture_visibility()
        self.controller.start_snip_capture(mode="lens")

    @pyqtSlot(int)
    def _on_engine_changed(self, _: int) -> None:
        """React to engine combobox change."""
        name = self.cb_engine.currentText().strip()
        if not name or self.chk_no_translation.isChecked():
            return
        self.controller.set_active_backend(name)
        self._refresh_lang_combos()
        self._refresh_deepl_quota()
        if self.controller.capture_window is not None:
            self.controller.capture_window.refresh_appearance()

    def _refresh_no_translation_icon(self, no_translation: bool) -> None:
        icon_name = "mdi6.translate-off"
        self.chk_no_translation.setIcon(
            load_primary_qta_icon(icon_name)
            if no_translation
            else load_qta_icon(icon_name)
        )
        self.chk_no_translation.setToolTip(
            "OCR Only (No Translation): ON (click to re-enable translation)"
            if no_translation
            else "OCR Only (No Translation): OFF (click to skip translation and extract text only)"
        )

    @pyqtSlot(bool)
    def _on_no_translation_toggled(self, checked: bool) -> None:
        """Toggle OCR-only (no translation) mode from the workspace toggle button."""
        self._refresh_no_translation_icon(bool(checked))
        if checked:
            self.controller.set_translation_disabled(True)
        else:
            selected = self.cb_engine.currentText().strip()
            if selected and selected != "None":
                self.controller.set_active_backend(selected)
            else:
                self.controller.set_translation_disabled(False)
        self._on_backends_loading_changed(
            not self.controller.translation_backends_ready()
        )
        self._refresh_lang_combos()
        self._refresh_deepl_quota()
        if self.controller.capture_window is not None:
            self.controller.capture_window.refresh_appearance()

    def _apply_deepl_quota_label(self, usage: dict[str, object]) -> None:
        """Render formatted DeepL quota summary into the main window status bar."""
        from screen_translate.core.translation.deepl_official_backend import (
            format_deepl_quota_short,
        )

        compact, detailed, severity = format_deepl_quota_short(usage)
        if severity == "error":
            self._lbl_deepl_quota.setStyleSheet("color: #ef4444; font-weight: 600;")
        elif severity == "warning":
            self._lbl_deepl_quota.setStyleSheet("color: #f59e0b; font-weight: 600;")
        else:
            self._lbl_deepl_quota.setStyleSheet("")
        self._lbl_deepl_quota.setText(compact)
        self._lbl_deepl_quota.setToolTip(detailed)
        self._lbl_deepl_quota.setVisible(True)

    def _active_deepl_quota_backend(self) -> object | None:
        if self.chk_no_translation.isChecked():
            return None
        name = self.cb_engine.currentText().strip()
        backend = self.controller._backends.get(name)
        if backend is None or not callable(getattr(backend, "get_usage_info", None)):
            return None
        has_key = bool(
            getattr(backend, "has_api_key", getattr(backend, "_api_key", ""))
        )
        return backend if has_key else None

    def _schedule_deepl_quota_refresh(self, delay_ms: int = 800) -> None:
        """Schedule a single-shot DeepL quota refresh after translation usage."""
        if self._active_deepl_quota_backend() is not None:
            self._deepl_quota_refresh_timer.start(max(0, delay_ms))

    def _refresh_deepl_quota(self, *, force: bool = False) -> None:
        """Update the DeepL quota status indicator when any DeepL backend is active."""
        backend = self._active_deepl_quota_backend()
        if backend is None:
            self._lbl_deepl_quota.setVisible(False)
            return

        cached = getattr(backend, "_last_usage", None)
        if isinstance(cached, dict):
            self._apply_deepl_quota_label(cached)

        if self._deepl_quota_in_flight:
            if force:
                self._deepl_quota_refresh_pending = True
            return
        if (
            not force
            and isinstance(cached, dict)
            and (time.monotonic() - self._deepl_quota_last_fetch) < 10.0
        ):
            return

        pool = getattr(self.controller, "_pool", None)
        if pool is None or not callable(getattr(backend, "get_usage_info", None)):
            return

        self._deepl_quota_in_flight = True
        self._deepl_quota_refresh_pending = False
        worker = _DeepLQuotaWorker(backend)
        self._active_deepl_quota_worker = worker

        def _finish_pending() -> None:
            if self._deepl_quota_refresh_pending:
                self._deepl_quota_refresh_pending = False
                QTimer.singleShot(0, lambda: self._refresh_deepl_quota(force=True))

        def _on_done(usage: dict[str, object]) -> None:
            try:
                self._deepl_quota_in_flight = False
                self._active_deepl_quota_worker = None
                self._deepl_quota_last_fetch = time.monotonic()
                if self._active_deepl_quota_backend() is None:
                    self._lbl_deepl_quota.setVisible(False)
                    self._deepl_quota_refresh_pending = False
                    return
                self._apply_deepl_quota_label(usage)
                _finish_pending()
            except RuntimeError:
                return

        def _on_err(_err: str) -> None:
            try:
                self._deepl_quota_in_flight = False
                self._active_deepl_quota_worker = None
                if getattr(backend, "_last_usage", None) is None:
                    self._lbl_deepl_quota.setVisible(False)
                _finish_pending()
            except RuntimeError:
                return

        worker.signals.finished.connect(_on_done)
        worker.signals.error.connect(_on_err)
        pool.start(worker)

    @pyqtSlot(int)
    def _on_source_changed(self, _: int) -> None:
        """Persist new source language."""
        self._persist_selected_language(self.cb_source, "sourceLang")
        backend = self._language_backend()
        if backend is not None and hasattr(backend, "available_target_languages"):
            selected_source = self.cb_source.currentData()
            source_code = (
                selected_source if isinstance(selected_source, str) else "auto"
            )
            self._lang_request_id += 1
            request_id = self._lang_request_id
            worker = _LanguageLoadWorker(
                request_id, backend, source_code, target_only=True
            )
            worker.signals.finished.connect(self._on_languages_loaded)
            worker.signals.error.connect(self._on_languages_load_error)
            self._set_languages_loading(True)
            self.controller._pool.start(worker)
        self.refresh_ocr_compatibility_state()

    @pyqtSlot(int)
    def _on_target_changed(self, _: int) -> None:
        """Persist new target language."""
        self._persist_selected_language(self.cb_target, "targetLang")
        self.refresh_ocr_compatibility_state()

    @pyqtSlot()
    def _swap_languages(self) -> None:
        """Swap source/target languages and text."""
        src = self.cb_source.currentData()
        tgt = self.cb_target.currentData()
        if isinstance(tgt, str):
            tgt_idx = self._find_language_index(self.cb_source, tgt)
            if tgt_idx >= 0:
                self.cb_source.setCurrentIndex(tgt_idx)
        if isinstance(src, str):
            src_idx = self._find_language_index(self.cb_target, src)
            if src_idx >= 0:
                self.cb_target.setCurrentIndex(src_idx)
        q = self.tb_query.toPlainText()
        r = self.tb_result.toPlainText()
        self.tb_query.setPlainText(r)
        self.tb_result.setPlainText(q)
        self._persist_selected_language(self.cb_source, "sourceLang")
        self._persist_selected_language(self.cb_target, "targetLang")
        self.refresh_ocr_compatibility_state()

    def _refresh_dict_mode_icon(self, enabled: bool) -> None:
        icon_name = "mdi6.book-open-page-variant-outline"
        self.btn_dict_mode.setIcon(
            load_primary_qta_icon(icon_name) if enabled else load_qta_icon(icon_name)
        )

    def sync_dictionary_hover_mode(self, enabled: bool) -> None:
        """Keep Main Window's dictionary toggle and text boxes synced with external changes."""
        flag = bool(enabled)
        self.btn_dict_mode.blockSignals(True)
        self.btn_dict_mode.setChecked(flag)
        self.btn_dict_mode.blockSignals(False)
        self.tb_query.set_dictionary_hover_mode(flag)
        self.tb_result.set_dictionary_hover_mode(flag)
        self._refresh_dict_mode_icon(flag)
        self._update_dict_mode_tooltip(flag)

    def _update_dict_mode_tooltip(self, enabled: bool) -> None:
        if enabled:
            self.btn_dict_mode.setToolTip(
                "Dictionary hover mode: ON (hover to underline & click any word for definition; "
                "click to turn off and use Ctrl+Click instead)"
            )
        else:
            self.btn_dict_mode.setToolTip(
                "Dictionary hover mode: OFF (hold Ctrl+Click or right-click any word for definition; "
                "click to enable hover-underline)"
            )

    @pyqtSlot(bool)
    def _on_dict_mode_toggled(self, checked: bool) -> None:
        enabled = bool(checked)
        if hasattr(self.controller, "set_dictionary_hover_mode"):
            self.controller.set_dictionary_hover_mode(enabled)
        else:
            self.controller.settings.set("dictionary_hover_mode", enabled)
            self.sync_dictionary_hover_mode(enabled)

    @pyqtSlot(str, QPoint)
    def _on_query_word_clicked(self, word: str, global_pos: QPoint) -> None:
        lang = str(
            self.cb_source.currentData()
            or self.controller.settings.get("sourceLang", "auto")
        )
        if hasattr(self.controller, "lookup_dictionary_word"):
            self.controller.lookup_dictionary_word(
                word,
                language=lang,
                anchor_pos=global_pos,
                sentence=self.tb_query.toPlainText(),
                image=getattr(self.controller, "last_captured_image", None),
            )

    @pyqtSlot(str, QPoint)
    def _on_result_word_clicked(self, word: str, global_pos: QPoint) -> None:
        lang = str(
            self.cb_target.currentData()
            or self.controller.settings.get("targetLang", "en")
        )
        if hasattr(self.controller, "lookup_dictionary_word"):
            self.controller.lookup_dictionary_word(
                word,
                language=lang,
                anchor_pos=global_pos,
                sentence=self.tb_result.toPlainText(),
                image=getattr(self.controller, "last_captured_image", None),
            )

    @pyqtSlot()
    def _clear_text(self) -> None:
        """Clear both text areas."""
        self.tb_query.clear()
        self.tb_result.clear()
        if self.controller.query_window:
            self.controller.query_window.set_text("")
        if self.controller.result_window:
            self.controller.result_window.set_text("")

    @pyqtSlot()
    def _on_busy(self) -> None:
        """Show busy indicator."""
        self._progress_label.setVisible(True)
        self.progress.setVisible(True)
        self.progress.start()

    @pyqtSlot(bool)
    def _on_backends_loading_changed(self, loading: bool) -> None:
        """Reflect backend-loading state in the main translation controls."""
        no_trans = self.chk_no_translation.isChecked()
        self.cb_engine.setEnabled(not loading and not no_trans)
        is_vision_fn = getattr(self.controller, "is_vision_ocr_engine", None)
        is_vision = (
            bool(is_vision_fn())
            if callable(is_vision_fn)
            else self.controller.active_ocr_backend_name() == VISION_ENGINE
        )
        languages_blocked = loading and not is_vision
        self.cb_source.setEnabled(
            not languages_blocked
            and not self._lang_loading
            and self.cb_source.count() > 0
        )
        self.cb_target.setEnabled(
            not languages_blocked
            and not self._lang_loading
            and not no_trans
            and self.cb_target.count() > 0
        )
        self.btn_swap.setEnabled(not no_trans)
        self.btn_translate.setEnabled(
            not loading and not self._lang_loading and not no_trans
        )
        if loading:
            self._progress_label.setText("Loading backends…")
            self._progress_label.setVisible(True)
            self.progress.setVisible(True)
            self.progress.start()
        elif not self._lang_loading:
            self._progress_label.setText("Working...")
            self._progress_label.setVisible(False)
            self.progress.setVisible(False)
            self.progress.stop()

    def _set_languages_loading(self, loading: bool) -> None:
        """Reflect active language-list loading in the main controls."""
        self._lang_loading = loading
        no_trans = self.chk_no_translation.isChecked()
        backends_loading = not self.controller.translation_backends_ready()
        is_vision_fn = getattr(self.controller, "is_vision_ocr_engine", None)
        is_vision = (
            bool(is_vision_fn())
            if callable(is_vision_fn)
            else self.controller.active_ocr_backend_name() == VISION_ENGINE
        )
        languages_blocked = backends_loading and not is_vision
        self.cb_source.setEnabled(
            not loading and not languages_blocked and self.cb_source.count() > 0
        )
        self.cb_target.setEnabled(
            not loading
            and not languages_blocked
            and not no_trans
            and self.cb_target.count() > 0
        )
        self.btn_swap.setEnabled(not no_trans)
        self.btn_translate.setEnabled(
            not loading and not backends_loading and not no_trans
        )
        if loading:
            self._progress_label.setText("Loading languages…")
            self._progress_label.setVisible(True)
            self.progress.setVisible(True)
            self.progress.start()
        elif not backends_loading:
            self._progress_label.setText("Working...")
            self._progress_label.setVisible(False)
            self.progress.setVisible(False)
            self.progress.stop()

    @pyqtSlot(int, object, object, bool)
    def _on_languages_loaded(
        self,
        request_id: int,
        langs_obj: object,
        targets_obj: object,
        target_only: bool = False,
    ) -> None:
        """Populate language combos after background loading completes."""
        if request_id != self._lang_request_id:
            return
        langs = list(langs_obj) if isinstance(langs_obj, list) else []
        targets = list(targets_obj) if isinstance(targets_obj, list) else []
        s = self.controller.settings
        backend_name = self.cb_engine.currentText().strip()

        self.cb_source.blockSignals(True)
        self.cb_target.blockSignals(True)
        if not target_only:
            incompatible_codes = self._ocr_incompatible_codes(langs, backend_name)
            self.cb_source.clear()
            self._populate_language_combo(
                self.cb_source,
                langs,
                mark_ocr_compat=True,
                prefix_code=bool(
                    self.controller.settings.get("show_source_language_codes", True)
                ),
                incompatible_codes=incompatible_codes,
                backend_name=backend_name,
            )
            self.cb_source.refresh_completer()

            saved_src = str(s.get("sourceLang", "auto"))
            idx_src = self._find_language_index(self.cb_source, saved_src)
            if idx_src < 0:
                idx_src = self._find_language_index(self.cb_source, "auto")
            if idx_src < 0 and self.cb_source.count() > 0:
                idx_src = 0
            if idx_src >= 0:
                self.cb_source.setCurrentIndex(idx_src)

        self._refresh_target_combo(targets, saved_target=str(s.get("targetLang", "en")))
        self.cb_source.blockSignals(False)
        self.cb_target.blockSignals(False)

        self._persist_selected_language(self.cb_source, "sourceLang")
        self._persist_selected_language(self.cb_target, "targetLang")
        self.refresh_ocr_compatibility_state()
        self._set_languages_loading(False)

    @pyqtSlot(int, str)
    def _on_languages_load_error(self, request_id: int, error: str) -> None:
        """Handle background language-loading failure."""
        if request_id != self._lang_request_id:
            return
        logger.warning("Failed to load backend languages: %s", error)
        self.cb_source.blockSignals(True)
        self.cb_target.blockSignals(True)
        self.cb_source.clear()
        self.cb_target.clear()
        self.cb_source.blockSignals(False)
        self.cb_target.blockSignals(False)
        self.refresh_ocr_compatibility_state()
        self._set_languages_loading(False)

    @pyqtSlot()
    def _show_ocr_model_warning(self) -> None:
        if not self._ocr_model_warning:
            return
        box = MessageBox(
            "Recognition model for this language",
            f"{self._ocr_model_warning}",
            self,
        )
        box.yesButton.setText("OK")
        box.cancelButton.hide()
        box.exec()

    @pyqtSlot()
    def _show_language_help(self) -> None:
        """Explain the OCR compatibility warning marker in the source-language list."""
        box = MessageBox(
            "OCR Compatibility",
            (
                "A ⚠ marker means that the selected translation language does not currently "
                "map / match into the OCR languages.\n\n"
                "When using OCR, capture and snipping are disabled for those "
                "source languages until you either choose a compatible language or add an "
                "OCR Key Override in Settings."
            ),
            self,
        )
        box.yesButton.setText("OK")
        box.cancelButton.hide()
        box.exec()

    @pyqtSlot()
    def _on_idle(self) -> None:
        """Hide busy indicator."""
        self._progress_label.setVisible(False)
        self.progress.setVisible(False)
        self.progress.stop()

    @pyqtSlot(str)
    def _on_ocr_result(self, text: str) -> None:
        """Populate query area with recognised text and apply window visibility rules."""
        if self.controller.should_update_main_window():
            self.tb_query.setPlainText(text)
            if self.controller.query_window:
                self.controller.query_window.set_text(text)
        # Restore hidden windows according to task visibility overrides or global defaults
        if self.controller.should_restore_main_after_capture():
            self.show_and_raise()
        if (
            self.controller.query_window
            and self.controller.should_show_query_after_capture()
        ):
            self.controller.query_window.setVisible(bool(text.strip()))
        if (
            self.controller.result_window
            and self.controller.should_show_result_after_capture()
        ):
            self.controller.result_window.setVisible(True)

    @pyqtSlot(str)
    def _on_translation_result(self, text: str) -> None:
        """Populate result area with translated text."""
        if self.controller.should_update_main_window():
            self.tb_result.setPlainText(text)
            if self.controller.result_window:
                self.controller.result_window.set_text(text)
        self._schedule_deepl_quota_refresh()

    @pyqtSlot(str, str)
    def _on_lens_completed(self, original_text: str, translated_text: str) -> None:
        """Store Lens OCR/translation results without showing independent floating windows."""
        if self.controller.should_update_main_window():
            if original_text:
                self.tb_query.setPlainText(original_text)
            if translated_text:
                self.tb_result.setPlainText(translated_text)
            else:
                self.tb_result.clear()
        if translated_text:
            self._schedule_deepl_quota_refresh()

    # ------------------------------------------------------------------
    # Navigation helpers
    # ------------------------------------------------------------------

    def _open_settings(self) -> None:
        if self.controller.settings_page is None and hasattr(
            self.controller, "create_settings_page"
        ):
            self.controller.create_settings_page()  # type: ignore[attr-defined]
        if self.controller.settings_page and self._settings_page is not None:
            self._show_stack_page(self._settings_page, "settings")

    def _save_workspace_pair(self, *, as_card: bool = True, source: str = "", target: str = "") -> None:
        query = self.tb_query.toPlainText().strip()
        result = self.tb_result.toPlainText().strip()
        if not source and not target:
            source = self.tb_query.textCursor().selectedText().replace("\u2029", "\n").strip()
            target = self.tb_result.textCursor().selectedText().replace("\u2029", "\n").strip()
            if not source and not target:
                source, target = query, result
        if source and not target:
            target = self.tb_result.textCursor().selectedText().replace("\u2029", "\n").strip()
            if not target and source == query:
                target = result
        if target and not source:
            source = self.tb_query.textCursor().selectedText().replace("\u2029", "\n").strip()
            if not source and target == result:
                source = query
        self.save_translation_for_review(self, source, target, as_card=as_card)

    def save_translation_for_review(
        self,
        parent: QWidget,
        source: str,
        target: str,
        *,
        as_card: bool = True,
        languages: tuple[str, str] | None = None,
        sentence: str = "",
        image: Any = None,
        image_path: str = "",
        audio_url: str = "",
        audio_language: str = "auto",
        tags: str = "",
        on_card_saved: Callable[[str], None] | None = None,
    ) -> bool:
        del as_card, languages
        if not (source.strip() or target.strip()):
            return False
        from screen_translate.core.anki import Flashcard, add_collection_cards, load_local_decks

        decks = load_local_decks(self.controller.settings)
        draft = Flashcard.create(
            source,
            target,
            tags=tags,
            sentence=sentence,
            image_path=image_path,
        )
        card = edit_flashcard(
            parent,
            draft,
            decks=decks,
            preview_image=image,
            recent_captures=getattr(self.controller, "recent_captures", None),
            audio_url=audio_url,
            audio_language=audio_language,
        )
        if card is None:
            return False
        added = add_collection_cards(self.controller.settings, [card])
        if on_card_saved is not None:
            from screen_translate.core.anki import load_collection_cards

            # The editor may change the deck, text or ID. A duplicate keeps the existing ID.
            saved = card if added else next((
                row for row in load_collection_cards(self.controller.settings)
                if (row.deck, row.front, row.back) == (card.deck, card.front, card.back)
            ), None)
            if saved:
                on_card_saved(saved.id)
        if (item := self._anki_host.itemAt(0)) is not None and isinstance(anki_page := item.widget(), AnkiPage):
            anki_page.refresh_collection()
        host = self if self.isVisible() else parent.window()
        title = f"Card saved to {card.deck}" if added else f"Already in {card.deck}"
        detail = "Open Anki to study it or send it to Anki Desktop."
        notice = InfoBar.success(title, detail, parent=host, position=InfoBarPosition.TOP_RIGHT, duration=5500)
        button = PushButton("Open Anki", notice)
        button.clicked.connect(lambda: self._open_page_from_tray(self.open_anki))
        button.clicked.connect(notice.close)
        notice.addWidget(button)
        return True

    def _open_ocr_settings(self) -> None:
        """Open Settings -> OCR directly instead of relaunching the full onboarding wizard."""
        self._open_settings()
        if self.controller.settings_page is not None:
            self.controller.settings_page.open_ocr_setup(
                self.controller.active_ocr_backend_name()
            )

    def _open_history(self) -> None:
        if self.controller.history_window and self._history_page is not None:
            self.controller.history_window._load()
            self._show_stack_page(self._history_page, "history")

    def _open_log(self) -> None:
        if self.controller.log_window and self._log_page is not None:
            self._show_stack_page(self._log_page, "log")

    def _open_ocr_images(self) -> None:
        if self.controller.ocr_images_page and self._ocr_images_page is not None:
            self.controller.ocr_images_page.refresh_gallery()
            self._show_stack_page(self._ocr_images_page, "ocr_images")

    def _open_about(self) -> None:
        if self.controller.about_page and self._about_page is not None:
            self._show_stack_page(self._about_page, "about")

    def _open_capture_window(self) -> None:
        if self.controller.capture_unavailable_reason():
            return
        if self.controller.capture_window:
            self.controller.capture_window.show_and_raise()

    def _close_capture_window(self) -> None:
        if self.controller.capture_window:
            self.controller.capture_window.hide()

    def _open_page_from_tray(self, opener: Callable[[], None]) -> None:
        opener()
        self.show_and_raise()

    def _populate_tray_presets_menu(self) -> None:
        """Populate the system tray Capture Presets submenu."""
        menu = getattr(self, "_tray_presets_menu", None)
        if menu is None:
            return
        menu.clear()
        presets = load_capture_presets(self.controller.settings)
        cap_win = getattr(self.controller, "capture_window", None)
        active_id = cap_win.active_preset_id() if cap_win is not None and hasattr(cap_win, "active_preset_id") else None
        if presets:
            for preset in presets:
                w, h = preset.region[2], preset.region[3]
                langs = format_preset_languages(preset.source, preset.target, preset.output)
                act = menu.addAction(
                    f"{preset.name}  ({w}x{h} · {langs})",
                    lambda _c=False, pid=preset.id: self._apply_preset_from_tray(pid),
                )
                if act is not None and active_id == preset.id:
                    act.setCheckable(True)
                    act.setChecked(True)
        else:
            empty_act = menu.addAction("No saved presets yet")
            if empty_act is not None:
                empty_act.setEnabled(False)
        menu.addSeparator()
        menu.addAction("Manage Presets…", self._open_capture_presets)

    def _apply_preset_from_tray(self, preset_id: str) -> None:
        presets = load_capture_presets(self.controller.settings)
        preset = next((p for p in presets if p.id == preset_id), None)
        cap_win = getattr(self.controller, "capture_window", None)
        if preset is not None and cap_win is not None and hasattr(cap_win, "apply_capture_preset"):
            cap_win.apply_capture_preset(preset)

    def _open_capture_presets(self) -> None:
        self._open_settings()
        sp = self.controller.settings_page
        if sp is not None:
            sp.open_page("Capture")
            sec = getattr(sp, "_capture_presets_section", None)
            if sec is not None and hasattr(sec, "refresh_presets"):
                sec.refresh_presets()
        self.show_and_raise()

    def _open_capture_toolbar_settings(self) -> None:
        self._open_settings()
        sp = self.controller.settings_page
        if sp is not None:
            sp.open_page("Capture Toolbar")
        self.show_and_raise()

    def _open_tools_from_tray(self) -> None:
        self._show_stack_page(self._tools_page, "tools")
        self.show_and_raise()

    def _toggle_main_window(self) -> None:
        if self.isVisible() and not self.isMinimized():
            self.hide()
        else:
            self.show_and_raise()

    def _open_mask_window(self) -> None:
        if self.controller.mask_window:
            self.controller.mask_window.show_and_raise()

    def _close_mask_window(self) -> None:
        if self.controller.mask_window:
            self.controller.mask_window.hide()

    def _toggle_mask_window(self) -> None:
        win = self.controller.mask_window
        if win is not None:
            if win.isVisible() and not win.isMinimized():
                win.hide()
            else:
                self._open_mask_window()

    def _open_query_window(self) -> None:
        if self.controller.query_window:
            self.controller.query_window.show_and_raise()

    def _close_query_window(self) -> None:
        if self.controller.query_window:
            self.controller.query_window.hide()

    def _toggle_query_window(self) -> None:
        win = self.controller.query_window
        if win is not None:
            if win.isVisible() and not win.isMinimized():
                win.hide()
            else:
                self._open_query_window()

    def _open_result_window(self) -> None:
        if self.controller.result_window:
            self.controller.result_window.show_and_raise()

    def _close_result_window(self) -> None:
        if self.controller.result_window:
            self.controller.result_window.hide()

    def _toggle_result_window(self) -> None:
        win = self.controller.result_window
        if win is not None:
            if win.isVisible() and not win.isMinimized():
                win.hide()
            else:
                self._open_result_window()

    def _open_captured_dir(self) -> None:
        import os
        import subprocess
        import sys

        from platformdirs import user_data_dir

        d = os.path.join(user_data_dir("screen-translate", "Dadangdut33"), "captured")
        os.makedirs(d, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(d)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", d])
        else:
            subprocess.Popen(["xdg-open", d])

    def _open_tesseract_link(self) -> None:
        self._open_url("https://github.com/UB-Mannheim/tesseract/wiki")

    def _open_libre_link(self) -> None:
        self._open_url("https://libretranslate.com")

    def _open_changelog(self) -> None:
        self._open_url(
            "https://github.com/Dadangdut33/Screen-Translate/blob/main/CHANGELOG.md"
        )

    def _open_url(self, url: str) -> None:
        from PyQt6.QtCore import QUrl
        from PyQt6.QtGui import QDesktopServices

        QDesktopServices.openUrl(QUrl(url))

    # ------------------------------------------------------------------
    # Window management
    # ------------------------------------------------------------------

    def show_and_raise(self) -> None:
        """Show the window and bring it to the foreground."""
        if self.isMinimized():
            self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()

    def show_translate_page(self) -> None:
        """Show the main window and switch directly to the Translate page."""
        self.switchTo(self._workspace_page)
        self.navigationInterface.setCurrentItem("translate")
        self.show_and_raise()

    def _hide_to_tray(self) -> None:
        """Minimise to tray (optionally show notification once)."""
        self.hide()
        if not self._notified_hidden and bool(
            self.controller.settings.get("notify_on_minimize_to_tray", True)
        ):
            self._tray.showMessage(
                _APP_NAME,
                "Screen Translate is still running in the background.",
                QSystemTrayIcon.MessageIcon.Information,
                2000,
            )
            self._notified_hidden = True

    def _quit_app(self) -> None:
        """Exit the application cleanly."""
        from PyQt6.QtWidgets import QApplication

        if self._is_quitting:
            return
        self._is_quitting = True
        self._tray.hide()
        self._close_auxiliary_windows_for_quit()
        # The application runs controller.shutdown once via aboutToQuit.
        self.close()
        QApplication.quit()

    def _close_auxiliary_windows_for_quit(self) -> None:
        """Close or hide all app-owned top-level helper windows before quitting."""
        controller = self.controller

        for overlay in controller.snip_overlays:
            overlay.hide()
            overlay.close()
        for overlay in controller.capture_region_overlays:
            overlay.hide()
            overlay.close()

        for window in (
            self._ocr_onboarding,
            controller.capture_window,
            controller.query_window,
            controller.result_window,
            controller.mask_window,
        ):
            if window is None:
                continue
            window.hide()
            window.close()
        if (item := self._anki_host.itemAt(0)) is not None and isinstance(anki_page := item.widget(), AnkiPage):
            anki_page.close()
        self._shutdown_reader_page()

    @pyqtSlot(QSystemTrayIcon.ActivationReason)
    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        """Toggle main window visibility on plain tray icon left-click."""
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            if self.isVisible() and not self.isMinimized():
                self._hide_to_tray()
            else:
                self.show_and_raise()

    def closeEvent(self, event: QCloseEvent) -> None:  # type: ignore[override]
        """Hide to tray instead of closing."""
        if self._is_quitting:
            self._deepl_quota_refresh_timer.stop()
            if (item := self._anki_host.itemAt(0)) is not None and isinstance(anki_page := item.widget(), AnkiPage):
                anki_page.close()
            self._shutdown_reader_page()
            self._persist_window_size()
            event.accept()
            return
        event.ignore()
        self._persist_window_size()
        self._hide_to_tray()

    def _shutdown_reader_page(self) -> None:
        reader_host = getattr(self, "_reader_host", None)
        if reader_host is None or reader_host.count() == 0:
            return
        if (item := reader_host.itemAt(0)) is not None and (widget := item.widget()) is not None:
            shutdown_fn = getattr(widget, "shutdown", None)
            if callable(shutdown_fn):
                shutdown_fn()
            widget.close()

    def resizeEvent(self, event: QResizeEvent | None) -> None:
        """Coalesce synchronous settings writes while the resize handle is moving."""
        super().resizeEvent(event)
        if not self._applying_saved_size and self.isVisible() and self.windowState() == Qt.WindowState.WindowNoState:
            self._pending_size = self.size()
            self._size_timer.start(200)

    def showEvent(self, event: QShowEvent | None) -> None:
        super().showEvent(event)
        if not self._initial_size_applied:
            self._initial_size_applied = True
            QTimer.singleShot(0, self._finish_initial_size)

    def _finish_initial_size(self) -> None:
        """Restore geometry after FluentWindow/native Windows show-time sizing."""
        if not self.isMaximized() and not self.isFullScreen():
            self._apply_initial_size()
            if self.controller.settings.get("save_main_window_size", True):
                restore_state(self, str(self.controller.settings.get("main_window_state", "normal")))
        self._applying_saved_size = False
        self._maybe_show_ocr_onboarding()
