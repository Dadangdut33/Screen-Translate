"""Page-level UI modules for the Fluent main window shell."""

from typing import Any

from .about_page import AboutPage
from .history_page import HistoryPage
from .log_page import LogPage
from .main_window import MainWindow
from .ocr_images_page import OCRImagesPage
from .tools_page import ToolsPage

__all__ = [
    "AboutPage",
    "HistoryPage",
    "LogPage",
    "MainWindow",
    "OCRImagesPage",
    "SettingsPage",
    "ToolsPage",
]


def __getattr__(name: str) -> Any:
    if name == "SettingsPage":
        from .settings_page import SettingsPage

        return SettingsPage
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
