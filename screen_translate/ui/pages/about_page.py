"""About application page."""

from __future__ import annotations

import importlib
import importlib.metadata
import importlib.resources
import re
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlparse

from PyQt6.QtCore import Qt, QThreadPool, QUrl, pyqtSlot
from PyQt6.QtGui import QAction, QDesktopServices
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    Dialog,
    HyperlinkLabel,
    IndeterminateProgressBar,
    InfoBar,
    InfoBarIcon,
    InfoBarPosition,
    PrimaryPushButton,
    PushButton,
    RoundMenu,
    TableWidget,
    TitleLabel,
)

from screen_translate import __version__
from screen_translate.config.settings import SETTINGS_PATH
from screen_translate.ui.pages.settings.common import confirm_action
from screen_translate.ui.screen_capture import captured_dir
from screen_translate.ui.theme.style_sheet import StyleSheet
from screen_translate.ui.theme.utils import load_icon
from screen_translate.ui.update_check import (
    AppUpgradeWorker,
    UpdateCheckWorker,
    describe_upgrade_action,
    detect_install_method,
    detect_run_method,
    is_newer_version,
    releases_url,
    restart_application,
    select_release_asset,
)
from screen_translate.ui.widgets import OCRSetupConsole
from screen_translate.ui.widgets.icons import load_primary_qta_icon, load_qta_icon

_SOURCE_FUNDING_FILE = Path(__file__).resolve().parents[3] / ".github" / "FUNDING.yml"
_SOURCE_PYPROJECT_FILE = Path(__file__).resolve().parents[3] / "pyproject.toml"

_IMPORT_MODULE_MAP: dict[str, str] = {
    "pyqt6": "PyQt6.QtCore",
    "pillow": "PIL",
    "pyqt6-fluent-widgets": "qfluentwidgets",
    "opencv-python": "cv2",
    "arabic-reshaper": "arabic_reshaper",
}

_FALLBACK_DEPENDENCIES: tuple[tuple[str, str], ...] = (
    ("pyqt6", ">=6.11.0"),
    ("pyqt6-fluent-widgets", ">=1.11.3"),
    ("qtawesome", ">=1.4.2"),
    ("pytesseract", ">=0.3.13"),
    ("Pillow", ">=12.3.0"),
    ("opencv-python", ">=5.0.0.93"),
    ("numpy", ">=2.5.2"),
    ("translators", ">=6.0.4"),
    ("argostranslate", ">=1.11.0"),
    ("deepl", ">=1.32.0"),
    ("pynput", ">=1.8.2"),
    ("pyperclip", ">=1.11.0"),
    ("platformdirs", ">=4.11.7"),
    ("requests", ">=2.34.2"),
    ("pycountry", ">=26.2.16"),
    ("arabic-reshaper", ">=3.0.1"),
    ("loguru", ">=0.7.3"),
    ("semver", ">=3.0.4"),
)


@dataclass(frozen=True, slots=True)
class DependencyCredit:
    """Resolved library credit entry with version and project URL."""

    name: str
    version: str
    url: str


def _parse_requirement_line(req: str) -> tuple[str, str] | None:
    cleaned = req.strip()
    if not cleaned:
        return None
    if ";" in cleaned:
        req_part, marker_part = cleaned.split(";", 1)
        if "extra" in marker_part:
            return None
        cleaned = req_part.strip()
    match = re.match(r"^([A-Za-z0-9_.-]+)(?:\[[^\]]+\])?\s*(.*)$", cleaned)
    if not match:
        return None
    return match.group(1), match.group(2).strip()


def _read_pyproject_dependencies() -> list[tuple[str, str]]:
    """Read direct dependencies from pyproject.toml (source/bundled) or installed dist metadata."""
    candidates: list[Path] = [_SOURCE_PYPROJECT_FILE]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "pyproject.toml")

    for path in candidates:
        if path.is_file():
            try:
                data = tomllib.loads(path.read_text(encoding="utf-8"))
                deps = data.get("project", {}).get("dependencies", [])
                if isinstance(deps, list):
                    parsed = [
                        item
                        for raw in deps
                        if isinstance(raw, str) and (item := _parse_requirement_line(raw)) is not None
                    ]
                    if parsed:
                        return parsed
            except Exception:
                pass

    try:
        requires = importlib.metadata.requires("screen-translate") or []
        parsed = [
            item
            for raw in requires
            if (item := _parse_requirement_line(raw)) is not None
        ]
        if parsed:
            return parsed
    except Exception:
        pass

    return list(_FALLBACK_DEPENDENCIES)


def _pick_metadata_url(meta: importlib.metadata.PackageMetadata, pkg_name: str) -> str:
    """Choose the best homepage/repository URL from package metadata."""
    priority = (
        "homepage",
        "home",
        "repository",
        "source",
        "source code",
        "code",
        "documentation",
        "docs",
    )
    labeled: dict[str, str] = {}
    fallback_urls: list[str] = []
    for raw_entry in meta.get_all("Project-URL") or []:
        if "," not in raw_entry:
            continue
        label, url = raw_entry.split(",", 1)
        url_clean = url.strip()
        if url_clean.startswith(("http://", "https://")):
            labeled.setdefault(label.strip().lower(), url_clean)
            fallback_urls.append(url_clean)

    for key in priority:
        if key in labeled:
            return labeled[key]

    homepage = str(meta.get("Home-page", "") or "").strip()
    if homepage.startswith(("http://", "https://")):
        return homepage

    if fallback_urls:
        return fallback_urls[0]
    return f"https://pypi.org/project/{pkg_name}/"


def _resolve_module_version_fallback(pkg_name: str) -> str:
    """Best-effort runtime version lookup when dist-info metadata is absent (e.g. frozen exe)."""
    mod_name = _IMPORT_MODULE_MAP.get(pkg_name.lower(), pkg_name.replace("-", "_"))
    try:
        mod = importlib.import_module(mod_name)
    except Exception:
        return ""
    if pkg_name.lower() == "pyqt6":
        val = getattr(mod, "PYQT_VERSION_STR", "")
        if val:
            return str(val)
    ver = getattr(mod, "__version__", "")
    return str(ver).strip() if ver else ""


def load_dependency_credits() -> list[DependencyCredit]:
    """Resolve dependency names, installed versions, and project URLs across run modes."""
    credits: list[DependencyCredit] = []
    for pkg_name, spec in _read_pyproject_dependencies():
        version = ""
        url = f"https://pypi.org/project/{pkg_name}/"
        try:
            meta = importlib.metadata.metadata(pkg_name)
            version = str(meta.get("Version", "") or "").strip()
            url = _pick_metadata_url(meta, pkg_name)
        except Exception:
            version = _resolve_module_version_fallback(pkg_name)
        if not version:
            version = spec or "installed"
        credits.append(DependencyCredit(name=pkg_name, version=version, url=url))
    return credits
_FUNDING_PLATFORM_URLS: dict[str, str] = {
    "github": "https://github.com/sponsors/{value}",
    "patreon": "https://patreon.com/{value}",
    "open_collective": "https://opencollective.com/{value}",
    "ko_fi": "https://ko-fi.com/{value}",
    "liberapay": "https://liberapay.com/{value}",
    "issuehunt": "https://issuehunt.io/r/{value}",
    "otechie": "https://otechie.com/{value}",
}
_FUNDING_PLATFORM_ICONS: dict[str, str] = {
    "github": "mdi6.github",
    "patreon": "mdi6.patreon",
    "open_collective": "mdi6.hand-heart",
    "ko_fi": "mdi6.coffee-outline",
    "liberapay": "mdi6.currency-usd",
    "issuehunt": "mdi6.bug-outline",
    "otechie": "mdi6.lifebuoy",
    "custom": "mdi6.cash",
    "paypal": "mdi6.cash",
    "buymeacoffee": "mdi6.coffee",
}


def _human_bytes(size: int) -> str:
    """Return a human-friendly size string."""
    units = ["B", "KB", "MB", "GB", "TB"]
    value = float(size)
    for unit in units:
        if value < 1024.0 or unit == units[-1]:
            if unit == "B":
                return f"{int(value)} {unit}"
            return f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{size} B"


def _settings_directory() -> Path:
    """Return the parent directory that stores settings.ini."""
    return Path(SETTINGS_PATH).parent


def _directory_size(path: Path) -> tuple[int, int]:
    """Return (bytes, file_count) for a directory tree."""
    if not path.exists():
        return 0, 0
    total_size = 0
    file_count = 0
    for child in path.rglob("*"):
        if child.is_file():
            file_count += 1
            try:
                total_size += child.stat().st_size
            except OSError:
                continue
    return total_size, file_count


def _parse_funding_value(raw: str) -> list[str]:
    """Parse a single FUNDING.yml scalar or simple list value."""
    value = raw.split("#", 1)[0].strip()
    if not value:
        return []
    if value.startswith("[") and value.endswith("]"):
        inner = value[1:-1].strip()
        if not inner:
            return []
        return [part.strip().strip("'\"") for part in inner.split(",") if part.strip()]
    return [value.strip().strip("'\"")]


def _detect_custom_funding_target(url: str) -> tuple[str, str]:
    """Infer a friendlier label/icon key for custom funding URLs."""
    host = urlparse(url).netloc.lower()
    if "paypal.me" in host or "paypal.com" in host:
        return "PayPal", "paypal"
    if "buymeacoffee.com" in host:
        return "Buy Me a Coffee", "buymeacoffee"
    if "ko-fi.com" in host:
        return "Ko-fi", "ko_fi"
    if "github.com" in host and "/sponsors/" in url.lower():
        return "GitHub Sponsors", "github"
    return "Custom", "custom"


def _funding_icon(icon_key: str) -> object:
    """Return a qtawesome mdi6 icon for a funding entry."""
    icon_name = _FUNDING_PLATFORM_ICONS.get(icon_key, "mdi6.cash")
    return load_qta_icon(icon_name)


def _read_funding_text() -> str:
    """Read funding metadata from source tree or packaged assets."""
    if _SOURCE_FUNDING_FILE.exists():
        try:
            return _SOURCE_FUNDING_FILE.read_text(encoding="utf-8")
        except OSError:
            pass

    try:
        asset = importlib.resources.files("screen_translate.assets").joinpath(
            "FUNDING.yml"
        )
        return asset.read_text(encoding="utf-8")
    except Exception:
        return ""


def _load_funding_links() -> list[tuple[str, str, str]]:
    """Read simple GitHub funding metadata without requiring a YAML dependency."""
    funding_text = _read_funding_text()
    if not funding_text.strip():
        return []

    links: list[tuple[str, str, str]] = []
    try:
        for line in funding_text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or ":" not in stripped:
                continue
            key, raw_value = stripped.split(":", 1)
            key = key.strip()
            values = _parse_funding_value(raw_value)
            if not values:
                continue

            if key == "custom":
                for value in values:
                    if value:
                        label, icon_key = _detect_custom_funding_target(value)
                        links.append((label, value, icon_key))
                continue

            template = _FUNDING_PLATFORM_URLS.get(key)
            if template is None:
                continue
            label = key.replace("_", " ").title()
            for value in values:
                if value:
                    links.append(
                        (
                            label,
                            template.format(value=quote(value, safe="")),
                            key,
                        )
                    )
    except OSError:
        return []

    return links


class AboutPage(QWidget):
    """Embedded About page showing app metadata, update status, and paths."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._latest_version = ""
        self._latest_release_url = releases_url()
        self._latest_release_assets: list[dict[str, str]] = []
        self._update_worker_running = False
        self._upgrade_worker_running = False
        self._funding_links = _load_funding_links()

        self._dependency_credits = load_dependency_credits()

        self.setWindowTitle("About")
        self.setObjectName("AboutPage")
        StyleSheet.AUXILIARY_WINDOW.apply(self)
        self._build_ui()
        self._refresh_runtime_details()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setSpacing(16)

        hero = QFrame(self)
        hero.setObjectName("AboutHeroCard")
        hero_layout = QVBoxLayout(hero)
        hero_layout.setContentsMargins(22, 22, 22, 22)
        hero_layout.setSpacing(12)

        header_row = QHBoxLayout()
        header_row.setSpacing(16)

        icon_label = QLabel(hero)
        icon = load_icon()
        if not icon.isNull():
            pixmap = icon.pixmap(72, 72)
            if not pixmap.isNull():
                icon_label.setPixmap(pixmap)
        header_row.addWidget(icon_label, 0, Qt.AlignmentFlag.AlignTop)

        title_col = QVBoxLayout()
        title_col.setSpacing(6)
        title = TitleLabel("Screen Translate", hero)
        title_col.addWidget(title)

        self._version_label = BodyLabel(f"Version {__version__}", hero)
        self._version_label.setObjectName("AboutVersion")
        title_col.addWidget(self._version_label)

        desc = BodyLabel(
            "A desktop OCR and translation tool for quick screen capture, snipping, "
            "and translation workflows across multiple engines.",
            hero,
        )
        desc.setWordWrap(True)
        title_col.addWidget(desc)
        header_row.addLayout(title_col, 1)
        hero_layout.addLayout(header_row)

        update_row = QHBoxLayout()
        update_row.setSpacing(10)
        self._btn_check_update = PrimaryPushButton("Check for Updates", hero)
        self._btn_check_update.clicked.connect(self._check_for_updates)
        update_row.addWidget(self._btn_check_update)

        self._btn_funding = PushButton("Support The Project", hero)
        self._btn_funding.setIcon(_funding_icon("custom"))
        self._btn_funding.clicked.connect(self._open_funding)
        self._btn_funding.setEnabled(bool(self._funding_links))
        update_row.addWidget(self._btn_funding)

        self._update_status = BodyLabel("Update status: not checked yet", hero)
        self._update_status.setObjectName("AboutUpdateStatus")
        update_row.addWidget(self._update_status, 1)
        hero_layout.addLayout(update_row)

        self._update_banner = InfoBar(
            InfoBarIcon.INFORMATION,
            "Update Available",
            "A newer version is available.",
            duration=-1,
            position=InfoBarPosition.NONE,
            parent=hero,
            isClosable=False,
        )
        self._btn_upgrade_now = PrimaryPushButton("Upgrade Now", self._update_banner)
        self._btn_upgrade_now.setObjectName("btn_upgrade_now")
        self._btn_upgrade_now.setIcon(load_primary_qta_icon("mdi6.download-circle-outline"))
        self._btn_upgrade_now.clicked.connect(self._start_in_app_upgrade)
        self._update_banner.addWidget(self._btn_upgrade_now)

        self._btn_restart_now = PrimaryPushButton("Restart Now", self._update_banner)
        self._btn_restart_now.setObjectName("btn_restart_after_upgrade")
        self._btn_restart_now.setIcon(load_primary_qta_icon("mdi6.restart"))
        self._btn_restart_now.clicked.connect(self._restart_now)
        self._btn_restart_now.hide()
        self._update_banner.addWidget(self._btn_restart_now)

        self._btn_open_release = PushButton("Open Release Page", self._update_banner)
        self._btn_open_release.clicked.connect(self._open_release_page)
        self._update_banner.addWidget(self._btn_open_release)
        self._update_banner.hide()
        hero_layout.addWidget(self._update_banner)

        self._upgrade_progress = IndeterminateProgressBar(hero)
        self._upgrade_progress.hide()
        hero_layout.addWidget(self._upgrade_progress)

        self._upgrade_console = OCRSetupConsole("Upgrade output", hero)
        self._upgrade_console.hide()
        hero_layout.addWidget(self._upgrade_console)

        outer.addWidget(hero)

        info = QFrame(self)
        info.setObjectName("AboutInfoCard")
        info_layout = QVBoxLayout(info)
        info_layout.setContentsMargins(22, 22, 22, 22)
        info_layout.setSpacing(12)

        info_title = TitleLabel("Environment", info)
        info_title.setObjectName("AboutSectionTitle")
        info_layout.addWidget(info_title)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        form.setFormAlignment(Qt.AlignmentFlag.AlignTop)
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(12)

        version_row = QWidget(info)
        version_row_layout = QHBoxLayout(version_row)
        version_row_layout.setContentsMargins(0, 0, 0, 0)
        version_row_layout.setSpacing(10)
        version_row_layout.addWidget(BodyLabel(__version__, version_row), 0)
        version_row_layout.addStretch(1)
        form.addRow("App version:", version_row)

        self._settings_path_label = BodyLabel("", info)
        self._settings_path_label.setWordWrap(True)
        settings_row = self._path_row(
            self._settings_path_label, self._open_settings_dir
        )
        form.addRow("Settings directory:", settings_row)

        self._capture_path_label = BodyLabel("", info)
        self._capture_path_label.setWordWrap(True)
        capture_row = self._path_row(self._capture_path_label, self._open_capture_dir)
        form.addRow("Saved images:", capture_row)

        self._install_method_label = BodyLabel("", info)
        self._install_method_label.setWordWrap(True)
        form.addRow("Install method:", self._install_method_label)

        self._run_method_label = BodyLabel("", info)
        self._run_method_label.setWordWrap(True)
        form.addRow("Run method:", self._run_method_label)

        info_layout.addLayout(form)
        outer.addWidget(info)

        credits = QFrame(self)
        credits.setObjectName("AboutInfoCard")
        credits_layout = QVBoxLayout(credits)
        credits_layout.setContentsMargins(22, 22, 22, 22)
        credits_layout.setSpacing(12)

        credits_title = TitleLabel("Attributions & Credits", credits)
        credits_title.setObjectName("AboutSectionTitle")
        credits_layout.addWidget(credits_title)

        credits_intro = BodyLabel(
            "Screen Translate is powered by open-source libraries, OCR engines, and community assets:",
            credits,
        )
        credits_intro.setWordWrap(True)
        credits_layout.addWidget(credits_intro)

        credits_form = QFormLayout()
        credits_form.setLabelAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        credits_form.setFormAlignment(Qt.AlignmentFlag.AlignTop)
        credits_form.setHorizontalSpacing(16)
        credits_form.setVerticalSpacing(10)

        credits_form.addRow(
            "App Logo Icon:",
            self._attribution_link_row(
                credits,
                "Icons8",
                "https://icons8.com/",
                "— Translate icon used in the logo",
            ),
        )
        credits_form.addRow(
            "Companion Project:",
            self._attribution_link_row(
                credits,
                "Speech Translate",
                "https://github.com/Dadangdut33/Speech-Translate/",
                "— Real-time speech transcription and translation",
            ),
        )

        credits_form.addRow(
            "External OCR Tools:",
            BodyLabel(
                "Tesseract OCR (UB-Mannheim builds & tessdata_fast), PaddleOCR, EasyOCR, uv",
                credits,
            ),
        )
        credits_layout.addLayout(credits_form)

        tbl_credits = TableWidget(credits)
        tbl_credits.setObjectName("about_credits_table")
        tbl_credits.setBorderVisible(True)
        tbl_credits.setBorderRadius(8)
        tbl_credits.setColumnCount(3)
        tbl_credits.setHorizontalHeaderLabels(["Library", "Version", "URL"])
        tbl_credits.verticalHeader().setVisible(False)
        tbl_credits.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        tbl_credits.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        tbl_credits.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        tbl_credits.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        tbl_credits.setMinimumHeight(300)
        c_header = tbl_credits.horizontalHeader()
        c_header.setStretchLastSection(True)
        c_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        c_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        c_header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        tbl_credits.setColumnWidth(0, 185)
        tbl_credits.setColumnWidth(1, 105)

        tbl_credits.setRowCount(len(self._dependency_credits))
        for row_idx, dep in enumerate(self._dependency_credits):
            tbl_credits.setRowHeight(row_idx, 36)
            name_item = QTableWidgetItem(dep.name)
            ver_item = QTableWidgetItem(dep.version)
            tbl_credits.setItem(row_idx, 0, name_item)
            tbl_credits.setItem(row_idx, 1, ver_item)
            url_link = HyperlinkLabel(tbl_credits)
            url_link.setText(dep.url)
            url_link.setUrl(QUrl(dep.url))
            tbl_credits.setCellWidget(row_idx, 2, url_link)

        self._credits_table = tbl_credits
        credits_layout.addWidget(tbl_credits)
        outer.addWidget(credits)
        outer.addStretch(1)

    def _attribution_link_row(
        self,
        parent: QWidget,
        link_text: str,
        url: str,
        suffix: str,
    ) -> QWidget:
        row = QWidget(parent)
        hl = QHBoxLayout(row)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(6)
        link = HyperlinkLabel(row)
        link.setText(link_text)
        link.setUrl(QUrl(url))
        note = BodyLabel(suffix, row)
        note.setWordWrap(True)
        hl.addWidget(link, 0)
        hl.addWidget(note, 1)
        return row

    def _path_row(self, label: BodyLabel, open_slot: object) -> QWidget:
        """Create a path row with an inline open button."""
        row = QWidget(self)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        layout.addWidget(label, 1)
        button = PushButton("Open", row)
        button.clicked.connect(open_slot)
        layout.addWidget(button)
        return row

    def showEvent(self, event: object) -> None:  # type: ignore[override]
        """Refresh path and storage details whenever the page is shown."""
        super().showEvent(event)
        self._refresh_runtime_details()

    def _refresh_runtime_details(self) -> None:
        """Refresh settings/capture paths and runtime metadata."""
        settings_dir = _settings_directory()
        capture_path = captured_dir()
        capture_path.mkdir(parents=True, exist_ok=True)
        total_size, file_count = _directory_size(capture_path)

        self._settings_path_label.setText(str(settings_dir))
        self._capture_path_label.setText(
            f"{capture_path}\n{file_count} file(s), {_human_bytes(total_size)}"
        )
        self._install_method_label.setText(detect_install_method())
        self._run_method_label.setText(detect_run_method())

    @pyqtSlot()
    def _check_for_updates(self) -> None:
        """Fetch the latest release and compare it with the running version."""
        if self._update_worker_running:
            return
        self._update_worker_running = True
        self._btn_check_update.setEnabled(False)
        self._update_status.setText("Checking GitHub releases...")

        worker = UpdateCheckWorker()
        worker.signals.finished_with_assets.connect(self._on_update_check_finished)
        worker.signals.error.connect(self._on_update_check_error)
        QThreadPool.globalInstance().start(worker)

    @pyqtSlot(str, str, str, object)
    def _on_update_check_finished(
        self,
        latest_version: str,
        release_url: str,
        release_title: str,
        assets: object = None,
    ) -> None:
        """Handle a completed update check."""
        self._update_worker_running = False
        self._btn_check_update.setEnabled(True)
        self._latest_version = latest_version
        self._latest_release_url = release_url
        self._latest_release_assets = list(assets) if isinstance(assets, list) else []

        if is_newer_version(latest_version, __version__):
            self._update_status.setText(
                f"Update available: {latest_version} ({release_title})"
            )
            self._update_banner.contentLabel.setText(
                f"Version {latest_version} is available ({detect_install_method()})."
            )
            self._btn_upgrade_now.show()
            self._btn_restart_now.hide()
            self._update_banner.show()
            method = detect_install_method()
            asset = select_release_asset(self._latest_release_assets, method)
            dialog = Dialog(
                "Update Available",
                (
                    f"A newer version is available: {latest_version}\n\n"
                    f"Detected install method:\n{method}\n\n"
                    f"In-app upgrade action:\n{describe_upgrade_action(method, latest_version, asset)}"
                ),
                self.window(),
            )
            dialog.yesButton.setText("Upgrade Now")
            dialog.cancelButton.setText("Later")
            if dialog.exec():
                self._start_in_app_upgrade(skip_confirm=True)
            return

        self._update_banner.hide()
        self._update_status.setText("You are already on the latest version.")
        QMessageBox.information(
            self,
            "Up To Date",
            "You are already running the latest available version.",
        )

    def _start_in_app_upgrade(self, *, skip_confirm: bool = False) -> None:
        """Run the install-method-aware in-app upgrade off the GUI thread."""
        if self._upgrade_worker_running or not self._latest_version:
            return
        method = detect_install_method()
        asset = select_release_asset(self._latest_release_assets, method)
        if not skip_confirm and not confirm_action(
            self,
            f"Upgrade to {self._latest_version}?",
            f"Detected install method: {method}\n\n{describe_upgrade_action(method, self._latest_version, asset)}",
            yes_text="Upgrade Now",
        ):
            return

        self._upgrade_worker_running = True
        self._btn_check_update.setEnabled(False)
        self._btn_upgrade_now.setEnabled(False)
        self._btn_restart_now.hide()
        self._upgrade_progress.show()
        self._upgrade_console.clear()
        self._upgrade_console.show()
        self._upgrade_console.set_expanded(True)
        self._update_status.setText(f"Upgrading to {self._latest_version}…")

        worker = AppUpgradeWorker(
            self._latest_version,
            self._latest_release_assets,
            install_method=method,
        )
        worker.signals.progress.connect(self._on_upgrade_progress)
        worker.signals.finished.connect(self._on_upgrade_finished)
        QThreadPool.globalInstance().start(worker)

    @pyqtSlot(str)
    def _on_upgrade_progress(self, message: str) -> None:
        self._update_status.setText(message)
        self._upgrade_console.append_line(message)

    @pyqtSlot(bool, str, bool)
    def _on_upgrade_finished(self, ok: bool, message: str, needs_exit_to_apply: bool) -> None:
        self._upgrade_worker_running = False
        self._upgrade_progress.hide()
        self._btn_check_update.setEnabled(True)
        self._btn_upgrade_now.setEnabled(True)
        self._update_status.setText(message)
        self._upgrade_console.append_line(f"✓ {message}" if ok else f"ERROR: {message}")

        if ok and needs_exit_to_apply:
            InfoBar.success(
                "Applying Update",
                message,
                parent=self.window(),
                position=InfoBarPosition.TOP_RIGHT,
                duration=2500,
            )
            app = QApplication.instance()
            if app is not None:
                app.quit()
            return

        if ok:
            self._btn_upgrade_now.hide()
            self._btn_restart_now.show()
            InfoBar.success(
                "Upgrade Complete",
                message,
                parent=self.window(),
                position=InfoBarPosition.TOP_RIGHT,
                duration=4500,
            )
        else:
            InfoBar.error(
                "Upgrade Failed",
                message,
                parent=self.window(),
                position=InfoBarPosition.TOP_RIGHT,
                duration=5000,
            )

    def _restart_now(self) -> None:
        """Relaunch Screen Translate and quit the current process."""
        if restart_application():
            app = QApplication.instance()
            if app is not None:
                app.quit()

    @pyqtSlot(str)
    def _on_update_check_error(self, error: str) -> None:
        """Handle update-check failure."""
        self._update_worker_running = False
        self._btn_check_update.setEnabled(True)
        self._update_status.setText("Update check failed.")
        QMessageBox.warning(
            self,
            "Update Check Failed",
            f"Could not check for updates.\n\n{error}",
        )

    def _open_release_page(self) -> None:
        """Open the releases page for the detected update."""
        QDesktopServices.openUrl(QUrl(self._latest_release_url))

    def _open_funding(self) -> None:
        """Open a funding link or present a funding menu when multiple are available."""
        if not self._funding_links:
            return
        if len(self._funding_links) == 1:
            _, url, _ = self._funding_links[0]
            QDesktopServices.openUrl(QUrl(url))
            return

        menu = RoundMenu(parent=self)
        for label, url, icon_key in self._funding_links:
            action = QAction(_funding_icon(icon_key), label, menu)
            action.setStatusTip(url)
            action.triggered.connect(
                lambda _checked=False, target=url: QDesktopServices.openUrl(
                    QUrl(target)
                )
            )
            menu.addAction(action)
        menu.exec(self._btn_funding.mapToGlobal(self._btn_funding.rect().bottomLeft()))

    def _open_settings_dir(self) -> None:
        """Open the settings directory in the system file manager."""
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(_settings_directory())))

    def _open_capture_dir(self) -> None:
        """Open the captured-images directory in the system file manager."""
        path = captured_dir()
        path.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


AboutDialog = AboutPage
