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
from typing import Any
from urllib.parse import quote, urlparse

from PyQt6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, QUrl, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QAction, QDesktopServices
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QSizePolicy,
    QStackedWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    FlowLayout,
    HyperlinkLabel,
    IndeterminateProgressBar,
    InfoBar,
    InfoBarPosition,
    PrimaryPushButton,
    PushButton,
    RoundMenu,
    SegmentedWidget,
    StrongBodyLabel,
    SubtitleLabel,
    TableWidget,
    TitleLabel,
    isDarkTheme,
    qconfig,
    themeColor,
)

from screen_translate import __version__
from screen_translate.config.settings import resolve_settings_directory
from screen_translate.ui.screen_capture import captured_dir
from screen_translate.ui.theme.style_sheet import StyleSheet
from screen_translate.ui.theme.utils import load_icon
from screen_translate.ui.update_check import (
    AppUpgradeWorker,
    ReleaseMetadata,
    UpdateCheckWorker,
    describe_upgrade_action,
    detect_git_install_info,
    detect_install_method,
    detect_run_method,
    is_update_available,
    launch_staged_upgrade,
    releases_url,
    restart_application,
    select_release_asset,
)
from screen_translate.ui.widgets import UpdateAvailableDialog, UpgradeProgressCard
from screen_translate.ui.widgets.icons import load_colored_qta_icon, load_primary_qta_icon, load_qta_icon

_SOURCE_FUNDING_FILE = Path(__file__).resolve().parents[3] / ".github" / "FUNDING.yml"
_SOURCE_PYPROJECT_FILE = Path(__file__).resolve().parents[3] / "pyproject.toml"
_REPO_SLUG = "Dadangdut33/Screen-Translate"
_REPO_WEB_URL = f"https://github.com/{_REPO_SLUG}"
_GITHUB_API_BASE = f"https://api.github.com/repos/{_REPO_SLUG}"

_IMPORT_MODULE_MAP: dict[str, str] = {
    "pyqt6": "PyQt6.QtCore",
    "pillow": "PIL",
    "pyqt6-fluent-widgets": "qfluentwidgets",
    "arabic-reshaper": "arabic_reshaper",
}

_FALLBACK_DEPENDENCIES: tuple[tuple[str, str], ...] = (
    ("pyqt6", ">=6.11.0"),
    ("pyqt6-fluent-widgets", ">=1.11.3"),
    ("qtawesome", ">=1.4.2"),
    ("pytesseract", ">=0.3.13"),
    ("Pillow", ">=12.3.0"),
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
    return resolve_settings_directory()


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


@dataclass(frozen=True, slots=True)
class RepoContributor:
    """One GitHub repository contributor."""

    login: str
    contributions: int
    html_url: str


@dataclass(frozen=True, slots=True)
class RepoCommit:
    """One GitHub repository commit."""

    sha: str
    message: str
    author: str
    date: str
    html_url: str


def fetch_repo_contributors_and_commits(
    *,
    repo_slug: str = _REPO_SLUG,
    timeout: float = 12.0,
) -> tuple[list[RepoContributor], list[RepoCommit]]:
    """Dynamically fetch contributors and recent commits from GitHub's REST API."""
    import requests

    api_base = f"https://api.github.com/repos/{repo_slug}"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"ScreenTranslate/{__version__}",
    }

    contrib_resp = requests.get(
        f"{api_base}/contributors",
        params={"per_page": 50},
        headers=headers,
        timeout=timeout,
    )
    contrib_resp.raise_for_status()
    raw_contribs = contrib_resp.json()

    commits_resp = requests.get(
        f"{api_base}/commits",
        params={"per_page": 30},
        headers=headers,
        timeout=timeout,
    )
    commits_resp.raise_for_status()
    raw_commits = commits_resp.json()

    contributors: list[RepoContributor] = []
    if isinstance(raw_contribs, list):
        for item in raw_contribs:
            if not isinstance(item, dict):
                continue
            login = str(item.get("login") or "").strip()
            if not login:
                continue
            contributors.append(
                RepoContributor(
                    login=login,
                    contributions=int(item.get("contributions") or 0),
                    html_url=str(item.get("html_url") or f"https://github.com/{login}"),
                )
            )

    commits: list[RepoCommit] = []
    if isinstance(raw_commits, list):
        for item in raw_commits:
            if not isinstance(item, dict):
                continue
            sha = str(item.get("sha") or "").strip()
            raw_commit = item.get("commit")
            commit_obj: dict[str, Any] = raw_commit if isinstance(raw_commit, dict) else {}
            msg_full = str(commit_obj.get("message") or "").strip()
            subject = msg_full.splitlines()[0].strip() if msg_full else "(no message)"
            raw_author = commit_obj.get("author")
            author_obj: dict[str, Any] = raw_author if isinstance(raw_author, dict) else {}
            raw_gh_author = item.get("author")
            gh_author: dict[str, Any] = raw_gh_author if isinstance(raw_gh_author, dict) else {}
            author_name = str(
                gh_author.get("login") or author_obj.get("name") or "Unknown"
            ).strip()
            date_iso = str(author_obj.get("date") or "").strip()
            date_short = date_iso[:10] if len(date_iso) >= 10 else date_iso
            commits.append(
                RepoCommit(
                    sha=sha[:7] if sha else "",
                    message=subject,
                    author=author_name,
                    date=date_short,
                    html_url=str(item.get("html_url") or f"https://github.com/{repo_slug}/commit/{sha}"),
                )
            )

    return contributors, commits


class _RepoActivitySignals(QObject):
    finished = pyqtSignal(object, object)
    error = pyqtSignal(str)


class _RepoActivityWorker(QRunnable):
    """Fetch GitHub contributors and recent commits off the GUI thread."""

    def __init__(self, repo_slug: str = _REPO_SLUG) -> None:
        super().__init__()
        self.repo_slug = repo_slug
        self.signals = _RepoActivitySignals()
        self.setAutoDelete(True)

    @pyqtSlot()
    def run(self) -> None:
        try:
            contributors, commits = fetch_repo_contributors_and_commits(repo_slug=self.repo_slug)
            self.signals.finished.emit(contributors, commits)
        except Exception as exc:
            self.signals.error.emit(str(exc))


class RepoActivityDialog(QDialog):
    """Modal dialog displaying live GitHub contributors and recent commits."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Contributors & Commits")
        self.resize(840, 540)
        self.setMinimumSize(620, 400)
        StyleSheet.AUXILIARY_WINDOW.apply(self)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        header_row = QHBoxLayout()
        header_row.setContentsMargins(0, 0, 0, 0)
        header_row.addWidget(SubtitleLabel(f"Repository Activity — {_REPO_SLUG}", self))
        header_row.addStretch(1)
        self._btn_refresh = PushButton("Refresh", self)
        self._btn_refresh.setIcon(load_qta_icon("mdi6.refresh"))
        self._btn_refresh.clicked.connect(self.fetch)
        header_row.addWidget(self._btn_refresh)
        layout.addLayout(header_row)

        self._tabs = SegmentedWidget(self)
        self._stack = QStackedWidget(self)

        # Tab 0: Contributors
        self.contrib_table = TableWidget(self)
        self.contrib_table.setColumnCount(3)
        self.contrib_table.setHorizontalHeaderLabels(["Contributor", "Commits", "Profile"])
        self.contrib_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.contrib_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.contrib_table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.contrib_table.setBorderVisible(True)
        self.contrib_table.setBorderRadius(8)
        self.contrib_table.verticalHeader().setVisible(False)
        ch = self.contrib_table.horizontalHeader()
        ch.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        ch.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        ch.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)

        # Tab 1: Recent Commits
        self.commits_table = TableWidget(self)
        self.commits_table.setColumnCount(4)
        self.commits_table.setHorizontalHeaderLabels(["Commit", "Message", "Author", "Date"])
        self.commits_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.commits_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.commits_table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.commits_table.setWordWrap(True)
        self.commits_table.setBorderVisible(True)
        self.commits_table.setBorderRadius(8)
        self.commits_table.verticalHeader().setVisible(False)
        mh = self.commits_table.horizontalHeader()
        mh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        mh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        mh.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        mh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)

        self._stack.addWidget(self.contrib_table)
        self._stack.addWidget(self.commits_table)
        self._tabs.addItem(
            routeKey="contributors",
            text="Contributors",
            onClick=lambda: self._stack.setCurrentIndex(0),
        )
        self._tabs.addItem(
            routeKey="commits",
            text="Recent Commits",
            onClick=lambda: self._stack.setCurrentIndex(1),
        )
        self._tabs.setCurrentItem("contributors")

        layout.addWidget(self._tabs)

        self._progress = IndeterminateProgressBar(self)
        layout.addWidget(self._progress)

        self._status_label = CaptionLabel("Fetching latest data from GitHub…", self)
        self._status_label.setWordWrap(True)
        layout.addWidget(self._status_label)

        layout.addWidget(self._stack, 1)

        footer = QHBoxLayout()
        btn_github = PushButton("Open on GitHub", self)
        btn_github.setIcon(load_qta_icon("mdi6.github"))
        btn_github.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(_REPO_WEB_URL)))
        footer.addWidget(btn_github)
        footer.addStretch(1)
        btn_close = PushButton("Close", self)
        btn_close.clicked.connect(self.accept)
        footer.addWidget(btn_close)
        layout.addLayout(footer)

        self._pool = QThreadPool.globalInstance()
        self.fetch()

    def fetch(self) -> None:
        self._btn_refresh.setEnabled(False)
        self._progress.show()
        self._progress.start()
        self._status_label.setText("Fetching contributors and recent commits from GitHub…")
        worker = _RepoActivityWorker(_REPO_SLUG)
        worker.signals.finished.connect(self._on_loaded)
        worker.signals.error.connect(self._on_error)
        if self._pool is not None:
            self._pool.start(worker)

    @pyqtSlot(object, object)
    def _on_loaded(self, contributors_obj: object, commits_obj: object) -> None:
        self._progress.stop()
        self._progress.hide()
        self._btn_refresh.setEnabled(True)

        contributors: list[RepoContributor] = (
            [c for c in contributors_obj if isinstance(c, RepoContributor)]
            if isinstance(contributors_obj, list)
            else []
        )
        commits: list[RepoCommit] = (
            [c for c in commits_obj if isinstance(c, RepoCommit)]
            if isinstance(commits_obj, list)
            else []
        )

        self.contrib_table.setRowCount(len(contributors))
        for idx, c in enumerate(contributors):
            name_item = QTableWidgetItem(c.login)
            f = name_item.font()
            f.setBold(True)
            name_item.setFont(f)
            self.contrib_table.setItem(idx, 0, name_item)
            self.contrib_table.setItem(idx, 1, QTableWidgetItem(str(c.contributions)))
            link = HyperlinkLabel(f"@{c.login}", self.contrib_table)
            link.setUrl(c.html_url)
            self.contrib_table.setCellWidget(idx, 2, link)
        self.contrib_table.resizeRowsToContents()

        self.commits_table.setRowCount(len(commits))
        for idx, cm in enumerate(commits):
            sha_link = HyperlinkLabel(cm.sha or "view", self.commits_table)
            sha_link.setUrl(cm.html_url)
            self.commits_table.setCellWidget(idx, 0, sha_link)
            self.commits_table.setItem(idx, 1, QTableWidgetItem(cm.message))
            self.commits_table.setItem(idx, 2, QTableWidgetItem(cm.author))
            self.commits_table.setItem(idx, 3, QTableWidgetItem(cm.date))
        self.commits_table.resizeRowsToContents()

        self._status_label.setText(
            f"Loaded {len(contributors)} contributor(s) and {len(commits)} recent commit(s) from GitHub."
        )

    @pyqtSlot(str)
    def _on_error(self, error: str) -> None:
        self._progress.stop()
        self._progress.hide()
        self._btn_refresh.setEnabled(True)
        self._status_label.setText(f"Could not fetch GitHub repository data: {error}")


class _UpdateAvailableBanner(CardWidget):
    """Stable full-width Fluent banner for update availability and actions."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("AboutUpdateBanner")
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self.content = "A newer version is available."

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(8)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        header.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        self._icon_label = QLabel(self)
        self._icon_label.setFixedSize(18, 18)
        self._icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header.addWidget(self._icon_label, 0, Qt.AlignmentFlag.AlignVCenter)

        self.titleLabel = StrongBodyLabel("Update Available", self)
        self.titleLabel.setWordWrap(True)
        self.titleLabel.setMinimumWidth(0)
        header.addWidget(self.titleLabel, 1)
        root.addLayout(header)

        self.contentLabel = BodyLabel(self.content, self)
        self.contentLabel.setWordWrap(True)
        self.contentLabel.setMinimumWidth(0)
        root.addWidget(self.contentLabel)

        self.actions_layout = FlowLayout(needAni=False)
        self.actions_layout.setContentsMargins(0, 2, 0, 0)
        self.actions_layout.setHorizontalSpacing(8)
        self.actions_layout.setVerticalSpacing(6)
        root.addLayout(self.actions_layout)

        self._apply_theme()
        qconfig.themeChanged.connect(self._apply_theme)

    @pyqtSlot()
    def _apply_theme(self) -> None:
        dark = isDarkTheme()
        accent = themeColor()
        accent_hex = accent.name()
        bg = "rgba(255, 255, 255, 0.04)" if dark else "rgba(255, 255, 255, 0.88)"
        border = f"rgba({accent.red()}, {accent.green()}, {accent.blue()}, 110)"
        title_fg = "#f4f4f5" if dark else "#18181b"
        body_fg = "#d4d4d8" if dark else "#3f3f46"
        self.setStyleSheet(
            f"CardWidget#AboutUpdateBanner {{ background-color: {bg}; "
            f"border: 1px solid {border}; border-radius: 10px; }}"
        )
        self.titleLabel.setStyleSheet(f"color: {title_fg}; background: transparent;")
        self.contentLabel.setStyleSheet(f"color: {body_fg}; background: transparent;")
        self._icon_label.setPixmap(
            load_colored_qta_icon("mdi6.information-outline", accent_hex).pixmap(18, 18)
        )

    def set_content(self, text: str) -> None:
        self.content = text
        self.contentLabel.setText(text)


class AboutPage(QWidget):
    """Embedded About page showing app metadata, update status, and paths."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._latest_version = ""
        self._latest_release_url = releases_url()
        self._latest_release_title = ""
        self._latest_release_body = ""
        self._latest_release_published_at = ""
        self._latest_release_assets: list[dict[str, str]] = []
        self._update_worker_running = False
        self._upgrade_worker_running = False
        self._pending_staged_upgrade: dict[str, Any] | None = None
        self._active_upgrade_worker: AppUpgradeWorker | None = None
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
        hero.setMinimumWidth(0)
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
        desc.setMinimumWidth(0)
        title_col.addWidget(desc)
        header_row.addLayout(title_col, 1)
        hero_layout.addLayout(header_row)

        update_row = FlowLayout(needAni=False)
        update_row.setContentsMargins(0, 0, 0, 0)
        update_row.setHorizontalSpacing(10)
        update_row.setVerticalSpacing(8)
        self._btn_check_update = PrimaryPushButton("Check for Updates", hero)
        self._btn_check_update.clicked.connect(self._check_for_updates)
        update_row.addWidget(self._btn_check_update)

        self._btn_funding = PushButton("Support The Project", hero)
        self._btn_funding.setIcon(_funding_icon("custom"))
        self._btn_funding.clicked.connect(self._open_funding)
        self._btn_funding.setEnabled(bool(self._funding_links))
        update_row.addWidget(self._btn_funding)

        self._btn_repo_activity = PushButton("Contributors & Commits", hero)
        self._btn_repo_activity.setObjectName("btn_repo_activity")
        self._btn_repo_activity.setIcon(load_qta_icon("mdi6.source-commit"))
        self._btn_repo_activity.setToolTip("View GitHub contributors and recent commits")
        self._btn_repo_activity.clicked.connect(self._open_repo_activity)
        update_row.addWidget(self._btn_repo_activity)
        hero_layout.addLayout(update_row)

        self._update_status = BodyLabel("Update status: not checked yet", hero)
        self._update_status.setObjectName("AboutUpdateStatus")
        self._update_status.setWordWrap(True)
        self._update_status.setMinimumWidth(0)
        self._update_status.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        hero_layout.addWidget(self._update_status)

        self._update_banner = _UpdateAvailableBanner(hero)

        self._btn_upgrade_now = PrimaryPushButton("Upgrade Now", self._update_banner)
        self._btn_upgrade_now.setObjectName("btn_upgrade_now")
        self._btn_upgrade_now.setIcon(load_primary_qta_icon("mdi6.download-circle-outline"))
        self._btn_upgrade_now.clicked.connect(self._start_in_app_upgrade)
        self._update_banner.actions_layout.addWidget(self._btn_upgrade_now)

        self._btn_restart_now = PrimaryPushButton("Restart Now", self._update_banner)
        self._btn_restart_now.setObjectName("btn_restart_after_upgrade")
        self._btn_restart_now.setIcon(load_primary_qta_icon("mdi6.restart"))
        self._btn_restart_now.clicked.connect(self._restart_now)
        self._btn_restart_now.hide()
        self._update_banner.actions_layout.addWidget(self._btn_restart_now)

        self._btn_open_release = PushButton("Open Release Page", self._update_banner)
        self._btn_open_release.clicked.connect(self._open_release_page)
        self._update_banner.actions_layout.addWidget(self._btn_open_release)

        self._update_banner.hide()
        hero_layout.addWidget(self._update_banner)

        self._upgrade_card = UpgradeProgressCard(hero)
        self._upgrade_card.hide()
        self._upgrade_progress = self._upgrade_card.indeterminate_bar
        self._upgrade_console = self._upgrade_card.console
        hero_layout.addWidget(self._upgrade_card)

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
        credits.setMinimumWidth(0)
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
        credits_intro.setMinimumWidth(0)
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

        ext_tools_label = BodyLabel(
            "Tesseract OCR (UB-Mannheim builds & tessdata_fast), PaddleOCR, EasyOCR, uv",
            credits,
        )
        ext_tools_label.setWordWrap(True)
        ext_tools_label.setMinimumWidth(0)
        credits_form.addRow("External OCR Tools:", ext_tools_label)
        credits_layout.addLayout(credits_form)

        tbl_credits = TableWidget(credits)
        tbl_credits.setObjectName("about_credits_table")
        tbl_credits.setMinimumWidth(0)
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
        note.setMinimumWidth(0)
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
        method = detect_install_method()
        git_info = detect_git_install_info()
        if git_info is not None:
            method = f"{method} (commit {git_info.short_sha})"
        self._install_method_label.setText(method)
        self._run_method_label.setText(detect_run_method())

    @pyqtSlot()
    def _check_for_updates(self) -> None:
        """Fetch the latest release (or commit for git installs) and compare."""
        if self._update_worker_running:
            return
        self._update_worker_running = True
        self._btn_check_update.setEnabled(False)
        if detect_git_install_info() is not None:
            self._update_status.setText("Checking GitHub commits...")
        else:
            self._update_status.setText("Checking GitHub releases...")

        worker = UpdateCheckWorker()
        worker.signals.finished_with_metadata.connect(self._on_update_metadata_finished)
        worker.signals.error.connect(self._on_update_check_error)
        QThreadPool.globalInstance().start(worker)

    @pyqtSlot(object)
    def _on_update_metadata_finished(self, meta_obj: object) -> None:
        """Forward full :class:`ReleaseMetadata` from background worker to the UI handler."""
        if not isinstance(meta_obj, ReleaseMetadata):
            return
        self._on_update_check_finished(
            meta_obj.version,
            meta_obj.url,
            meta_obj.title,
            list(meta_obj.assets),
            release_body=meta_obj.body,
            published_at=meta_obj.published_at,
        )

    @pyqtSlot(str, str, str, object)
    def _on_update_check_finished(
        self,
        latest_version: str,
        release_url: str,
        release_title: str,
        assets: object = None,
        *,
        release_body: str = "",
        published_at: str = "",
    ) -> None:
        """Handle a completed update check."""
        self._update_worker_running = False
        self._btn_check_update.setEnabled(True)
        self._latest_version = latest_version
        self._latest_release_url = release_url
        self._latest_release_title = release_title
        self._latest_release_body = release_body
        self._latest_release_published_at = published_at
        self._latest_release_assets = list(assets) if isinstance(assets, list) else []

        if is_update_available(
            latest_version,
            __version__,
            assets=self._latest_release_assets,
        ):
            is_commit_update = latest_version.startswith("commit-")
            self._update_status.setText(
                f"Update available: {latest_version} ({release_title})"
            )
            banner_prefix = (
                f"New commit {latest_version.removeprefix('commit-')}"
                if is_commit_update
                else f"Version {latest_version}"
            )
            banner_text = f"{banner_prefix} is available ({detect_install_method()})."
            self._update_banner.content = banner_text
            self._update_banner.contentLabel.setText(banner_text)
            self._btn_upgrade_now.show()
            self._btn_restart_now.hide()
            self._update_banner.show()
            method = detect_install_method()
            asset = select_release_asset(self._latest_release_assets, method)
            dialog = UpdateAvailableDialog(
                self.window(),
                current_version=__version__,
                latest_version=latest_version,
                release_title=release_title,
                release_body=release_body,
                release_url=release_url,
                published_at=published_at,
                install_method=method,
                upgrade_action=describe_upgrade_action(method, latest_version, asset),
                primary_button_text="Upgrade Now",
                show_view_on_github=True,
                is_commit=is_commit_update,
            )
            if dialog.exec():
                self._start_in_app_upgrade(skip_confirm=True)
            return

        self._update_banner.hide()
        if detect_git_install_info() is not None:
            self._update_status.setText("You are already on the latest commit.")
            QMessageBox.information(
                self,
                "Up To Date",
                "You are already running the latest commit.",
            )
        else:
            self._update_status.setText("You are already on the latest version.")
            QMessageBox.information(
                self,
                "Up To Date",
                "You are already running the latest available version.",
            )

    def _apply_staged_upgrade(self) -> None:
        """Launch the staged OS installer/updater and exit Screen Translate cleanly."""
        staged = self._pending_staged_upgrade
        if staged is None:
            return
        self._pending_staged_upgrade = None
        self._btn_upgrade_now.setEnabled(False)
        self._update_status.setText("Launching installer and closing Screen Translate…")
        try:
            launch_staged_upgrade(staged)
        except Exception as exc:
            self._pending_staged_upgrade = staged
            self._btn_upgrade_now.setEnabled(True)
            InfoBar.error(
                "Could Not Start Installer",
                str(exc),
                parent=self.window(),
                position=InfoBarPosition.TOP_RIGHT,
                duration=5000,
            )
            return
        QTimer.singleShot(150, self._quit_application)

    def _start_in_app_upgrade(self, *, skip_confirm: bool = False) -> None:
        """Run the install-method-aware in-app upgrade off the GUI thread."""
        if self._pending_staged_upgrade is not None:
            self._apply_staged_upgrade()
            return
        if self._upgrade_worker_running or not self._latest_version:
            return
        method = detect_install_method()
        asset = select_release_asset(self._latest_release_assets, method)
        if not skip_confirm:
            dialog = UpdateAvailableDialog(
                self.window(),
                current_version=__version__,
                latest_version=self._latest_version,
                release_title=self._latest_release_title,
                release_body=self._latest_release_body,
                release_url=self._latest_release_url,
                published_at=self._latest_release_published_at,
                install_method=method,
                upgrade_action=describe_upgrade_action(method, self._latest_version, asset),
                primary_button_text="Upgrade Now",
                show_view_on_github=True,
                is_commit=self._latest_version.startswith("commit-"),
            )
            if not dialog.exec():
                return

        self._upgrade_worker_running = True
        self._btn_check_update.setEnabled(False)
        self._btn_upgrade_now.setEnabled(False)
        self._btn_restart_now.hide()
        self._upgrade_card.start(self._latest_version, asset[0] if asset else method)
        self._upgrade_card.show()
        self._update_status.setText(f"Upgrading to {self._latest_version}…")

        worker = AppUpgradeWorker(
            self._latest_version,
            self._latest_release_assets,
            install_method=method,
            defer_launch=True,
        )
        worker.setAutoDelete(False)
        self._active_upgrade_worker = worker
        worker.signals.progress.connect(self._on_upgrade_progress)
        worker.signals.download_progress.connect(self._upgrade_card.update_download)
        worker.signals.finished.connect(self._on_upgrade_finished)
        QThreadPool.globalInstance().start(worker)

    @pyqtSlot(str)
    def _on_upgrade_progress(self, message: str) -> None:
        self._update_status.setText(message)
        self._upgrade_card.append_log(message)

    def trigger_in_app_upgrade_from_metadata(self, meta: ReleaseMetadata) -> None:
        """Populate update state from an external check (e.g. startup modal) and start upgrading."""
        self._latest_version = meta.version
        self._latest_release_url = meta.url
        self._latest_release_title = meta.title
        self._latest_release_body = meta.body
        self._latest_release_published_at = meta.published_at
        self._latest_release_assets = list(meta.assets)

        is_commit_update = meta.is_commit or meta.version.startswith("commit-")
        self._update_status.setText(f"Update available: {meta.version} ({meta.title})")
        banner_prefix = (
            f"New commit {meta.version.removeprefix('commit-')}"
            if is_commit_update
            else f"Version {meta.version}"
        )
        banner_text = f"{banner_prefix} is available ({detect_install_method()})."
        self._update_banner.content = banner_text
        self._update_banner.contentLabel.setText(banner_text)
        self._btn_upgrade_now.show()
        self._btn_restart_now.hide()
        self._update_banner.show()
        self._start_in_app_upgrade(skip_confirm=True)

    def _quit_application(self) -> None:
        """Close workers, tray, and auxiliary windows cleanly before exiting Qt."""
        ctrl = getattr(self, "controller", None)
        main_win = getattr(ctrl, "main_window", None) if ctrl is not None else None
        if main_win is not None and hasattr(main_win, "_quit_app"):
            main_win._quit_app()
            return
        app = QApplication.instance()
        if app is not None:
            app.quit()

    @pyqtSlot(bool, str, bool)
    def _on_upgrade_finished(self, ok: bool, message: str, needs_exit_to_apply: bool) -> None:
        worker = self._active_upgrade_worker
        self._active_upgrade_worker = None
        staged = getattr(worker, "staged_upgrade", None) if worker is not None else None
        self._upgrade_worker_running = False
        self._btn_check_update.setEnabled(True)
        self._btn_upgrade_now.setEnabled(True)
        self._update_status.setText(message)
        self._upgrade_card.finish(ok, message)

        if ok and needs_exit_to_apply:
            if isinstance(staged, dict):
                self._pending_staged_upgrade = staged
                self._update_banner.show()
                self._btn_upgrade_now.setText("Upgrade Now")
                self._btn_upgrade_now.show()
                InfoBar.success(
                    "Update Ready to Install",
                    message,
                    parent=self.window(),
                    position=InfoBarPosition.TOP_RIGHT,
                    duration=6000,
                )
                return
            InfoBar.success(
                "Applying Update",
                message,
                parent=self.window(),
                position=InfoBarPosition.TOP_RIGHT,
                duration=2500,
            )
            QTimer.singleShot(150, self._quit_application)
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
        ctrl = getattr(self, "controller", None)
        if ctrl is not None:
            for attr in ("ipc_server", "hotkey_manager"):
                svc = getattr(ctrl, attr, None)
                if svc is not None and hasattr(svc, "stop"):
                    try:
                        svc.stop()
                    except Exception:
                        pass
        if restart_application():
            self._quit_application()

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

    def _open_repo_activity(self) -> None:
        dlg = RepoActivityDialog(self.window())
        dlg.exec()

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
