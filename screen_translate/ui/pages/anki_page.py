"""Study flashcards, manage a local collection, and exchange decks with Anki Desktop."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from html import escape
from io import BytesIO
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QObject, QRunnable, QSize, Qt, QThreadPool, QUrl, pyqtSignal
from PyQt6.QtGui import QCloseEvent, QDesktopServices, QIcon, QPixmap, QShowEvent
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListView,
    QListWidgetItem,
    QStackedWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    BodyLabel,
    CaptionLabel,
    CheckBox,
    ComboBox,
    DropDownPushButton,
    LineEdit,
    ListWidget,
    MessageBox,
    MessageBoxBase,
    PrimaryPushButton,
    PushButton,
    RoundMenu,
    SegmentedWidget,
    SimpleCardWidget,
    StrongBodyLabel,
    SubtitleLabel,
    TableWidget,
    TextEdit,
    TitleLabel,
)

from screen_translate.config.settings import SettingsManager, resolve_saved_images_directory
from screen_translate.core.anki import (
    ANKI_ADDON_URL,
    DEFAULT_DECK,
    AnkiConnect,
    AnkiDestination,
    AnkiError,
    CardPreview,
    Flashcard,
    add_collection_cards,
    create_local_deck,
    delete_local_deck,
    load_collection_cards,
    load_local_decks,
    read_package_preview,
    read_text_cards,
    save_anki_card_audio,
    save_anki_card_image,
    save_collection_cards,
    schedule_sm2_review,
    update_collection_card,
    write_package_cards,
    write_text_cards,
)
from screen_translate.core.ocr_images import load_ocr_image_manifest
from screen_translate.core.pronunciation import (
    fetch_pronunciation_audio,
    find_cached_pronunciation_audio,
)
from screen_translate.ui.theme.style_sheet import StyleSheet
from screen_translate.ui.theme.utils import load_icon
from screen_translate.ui.widgets.flashcard_viewer import FlashcardViewer
from screen_translate.ui.widgets.icons import load_primary_qta_icon, load_qta_icon
from screen_translate.ui.windows.anki_card_window import AnkiCardWindow


class _DeckNameDialog(MessageBoxBase):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.viewLayout.addWidget(SubtitleLabel("New Deck", self.widget))
        form = QFormLayout()
        self.name = LineEdit(self.widget)
        self.name.setAccessibleName("Deck name")
        self.name.setPlaceholderText("e.g. Japanese::Core 2k")
        self.name.setMaxLength(120)
        self.name.textChanged.connect(self._validate)
        form.addRow("Name", self.name)
        self.viewLayout.addLayout(form)
        self.widget.setMinimumWidth(360)
        self.yesButton.setText("Create")
        self._validate()
        self.name.setFocus()

    def _validate(self) -> None:
        self.yesButton.setEnabled(bool(self.name.text().strip()))


def _pil_or_path_pixmap(image_obj: Any = None, image_path: str = "") -> QPixmap | None:
    """Convert an in-memory PIL image or local image file into a ``QPixmap``."""
    if image_obj is not None:
        try:
            buf = BytesIO()
            image_obj.convert("RGB").save(buf, format="PNG")
            pm = QPixmap()
            if pm.loadFromData(buf.getvalue(), "PNG") and not pm.isNull():
                return pm
        except Exception:
            return None
    if image_path and Path(image_path).is_file():
        pm = QPixmap(image_path)
        return pm if not pm.isNull() else None
    return None


class _CaptureGalleryDialog(QDialog):
    """Fluent thumbnail picker showing paginated & searchable in-session and saved OCR captures."""

    _PAGE_SIZES: tuple[int, ...] = (12, 24, 48)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        recent_captures: Sequence[tuple[str, Any]] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Choose Screenshot from Captures")
        if not (icon := load_icon()).isNull():
            self.setWindowIcon(icon)
        if parent is not None and bool(parent.windowFlags() & Qt.WindowType.WindowStaysOnTopHint):
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.resize(650, 500)
        self.setMinimumSize(520, 400)
        StyleSheet.AUXILIARY_WINDOW.apply(self)

        self._browsed_path: str = ""
        self._sources: list[Any] = []
        self._thumb_cache: dict[str, QIcon] = {}
        self._all_entries: list[dict[str, Any]] = []
        self._filtered_entries: list[dict[str, Any]] = []
        self._page = 0
        self._page_size = self._PAGE_SIZES[0]

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(10)

        outer.addWidget(SubtitleLabel("Recent App Captures", self))
        outer.addWidget(
            CaptionLabel(
                "Pick a recent screenshot captured by Screen Translate, or browse any image file.",
                self,
            )
        )

        filter_row = QHBoxLayout()
        filter_row.setSpacing(8)
        self.search_edit = LineEdit(self)
        self.search_edit.setAccessibleName("Search captures")
        self.search_edit.setPlaceholderText("Search captures by label, source, date, or filename…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._on_search_changed)
        filter_row.addWidget(self.search_edit, 1)

        self.page_size_combo = ComboBox(self)
        self.page_size_combo.setAccessibleName("Captures per page")
        for size in self._PAGE_SIZES:
            self.page_size_combo.addItem(f"{size} / page", userData=size)
        self.page_size_combo.setCurrentIndex(0)
        self.page_size_combo.currentIndexChanged.connect(self._on_page_size_changed)
        filter_row.addWidget(self.page_size_combo)
        outer.addLayout(filter_row)

        self.gallery = ListWidget(self)
        self.gallery.setAccessibleName("Recent captures gallery")
        self.gallery.setViewMode(QListView.ViewMode.IconMode)
        self.gallery.setResizeMode(QListView.ResizeMode.Adjust)
        self.gallery.setMovement(QListView.Movement.Static)
        self.gallery.setWrapping(True)
        self.gallery.setWordWrap(True)
        self.gallery.setIconSize(QSize(156, 92))
        self.gallery.setGridSize(QSize(184, 134))
        self.gallery.setSpacing(8)
        self.gallery.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.gallery.itemSelectionChanged.connect(self._sync_buttons)
        self.gallery.itemDoubleClicked.connect(lambda _item: self.accept())

        self._empty_label = BodyLabel(
            "No recent app captures found yet.\nCapture a screen area first or choose an image file.",
            self,
        )
        self._empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_label.setWordWrap(True)

        self._content_stack = QStackedWidget(self)
        self._content_stack.addWidget(self.gallery)
        self._content_stack.addWidget(self._empty_label)
        outer.addWidget(self._content_stack, 1)

        pager_row = QHBoxLayout()
        pager_row.setSpacing(8)
        self.summary_label = CaptionLabel("", self)
        pager_row.addWidget(self.summary_label)
        pager_row.addStretch(1)
        self.prev_page_btn = PushButton("Previous", self)
        self.prev_page_btn.clicked.connect(lambda: self._go_page(-1))
        pager_row.addWidget(self.prev_page_btn)
        self.page_label = CaptionLabel("Page 1 / 1", self)
        pager_row.addWidget(self.page_label)
        self.next_page_btn = PushButton("Next", self)
        self.next_page_btn.clicked.connect(lambda: self._go_page(1))
        pager_row.addWidget(self.next_page_btn)
        outer.addLayout(pager_row)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.browse_btn = PushButton(load_qta_icon("mdi6.folder-open-outline"), "Browse file…", self)
        self.browse_btn.clicked.connect(self._browse_file)
        btn_row.addWidget(self.browse_btn)
        btn_row.addStretch(1)
        self.cancel_btn = PushButton("Cancel", self)
        self.cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(self.cancel_btn)
        self.use_btn = PrimaryPushButton("Use Capture", self)
        self.use_btn.clicked.connect(self.accept)
        btn_row.addWidget(self.use_btn)
        outer.addLayout(btn_row)

        self._collect_entries(recent_captures)
        self._apply_filter_and_render(reset_page=True)

    def _collect_entries(self, recent_captures: Sequence[tuple[str, Any]] | None) -> None:
        self._all_entries = []
        for idx, (label, img_obj) in enumerate(recent_captures or ()):
            if img_obj is None:
                continue
            title = str(label or ("Latest capture" if idx == 0 else f"Capture {idx + 1}"))
            self._all_entries.append(
                {
                    "key": f"session:{idx}:{id(img_obj)}",
                    "title": title,
                    "tooltip": title,
                    "search_key": f"{title} session live".casefold(),
                    "image_obj": img_obj,
                    "image_path": "",
                }
            )

        seen_paths: set[str] = set()
        for rec in reversed(load_ocr_image_manifest()):
            raw_path = str(rec.path or "").strip()
            if not raw_path:
                continue
            p = Path(raw_path)
            if not p.is_file():
                continue
            resolved = str(p.resolve())
            if resolved in seen_paths:
                continue
            seen_paths.add(resolved)
            tag_label = rec.tag.replace("_", " ").strip().title() or "Saved OCR"
            time_part = rec.created_at.split("T")[-1][:8] if "T" in rec.created_at else p.name
            title = f"{tag_label} ({time_part})"
            search_key = f"{title} {rec.tag} {rec.source} {rec.created_at} {p.name}".casefold()
            self._all_entries.append(
                {
                    "key": f"file:{resolved}",
                    "title": title,
                    "tooltip": raw_path,
                    "search_key": search_key,
                    "image_obj": None,
                    "image_path": raw_path,
                }
            )

    def _thumbnail_icon_for(self, entry: dict[str, Any]) -> QIcon:
        key = str(entry["key"])
        if key in self._thumb_cache:
            return self._thumb_cache[key]
        pm = _pil_or_path_pixmap(entry["image_obj"], entry["image_path"])
        if pm is None:
            icon = load_qta_icon("mdi6.image-broken-variant")
        else:
            thumb = pm.scaled(156, 92, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            icon = QIcon(thumb)
        self._thumb_cache[key] = icon
        return icon

    def _on_search_changed(self, _text: str) -> None:
        self._apply_filter_and_render(reset_page=True)

    def _on_page_size_changed(self) -> None:
        raw_size = self.page_size_combo.currentData()
        self._page_size = int(raw_size) if raw_size is not None else self._PAGE_SIZES[0]
        self._apply_filter_and_render(reset_page=True)

    def _go_page(self, delta: int) -> None:
        self._page += delta
        self._render_page()

    def _apply_filter_and_render(self, *, reset_page: bool = False) -> None:
        query = self.search_edit.text().strip().casefold()
        if not query:
            self._filtered_entries = list(self._all_entries)
        else:
            self._filtered_entries = [
                e for e in self._all_entries if query in str(e["search_key"])
            ]
        if reset_page:
            self._page = 0
        self._render_page()

    def _render_page(self) -> None:
        total = len(self._filtered_entries)
        page_count = max(1, (total + self._page_size - 1) // self._page_size)
        self._page = max(0, min(self._page, page_count - 1))

        self.gallery.clear()
        self._sources = []

        if total == 0:
            self._empty_label.setText(
                "No captures match your search."
                if self._all_entries
                else "No recent app captures found yet.\nCapture a screen area first or choose an image file."
            )
            self._content_stack.setCurrentWidget(self._empty_label)
            self.summary_label.setText("0 captures")
            self.page_label.setText("Page 1 / 1")
            self.prev_page_btn.setEnabled(False)
            self.next_page_btn.setEnabled(False)
            self._sync_buttons()
            return

        start = self._page * self._page_size
        end = min(total, start + self._page_size)
        for entry in self._filtered_entries[start:end]:
            source = entry["image_obj"] if entry["image_obj"] is not None else entry["image_path"]
            item = QListWidgetItem(self._thumbnail_icon_for(entry), str(entry["title"]))
            self._sources.append(source)
            item.setData(Qt.ItemDataRole.UserRole, len(self._sources) - 1)
            item.setToolTip(str(entry["tooltip"]))
            item.setSizeHint(QSize(176, 126))
            self.gallery.addItem(item)

        self._content_stack.setCurrentWidget(self.gallery)
        if self.gallery.count() > 0:
            self.gallery.setCurrentRow(0)
        self.summary_label.setText(f"Showing {start + 1}-{end} of {total}")
        self.page_label.setText(f"Page {self._page + 1} / {page_count}")
        self.prev_page_btn.setEnabled(self._page > 0)
        self.next_page_btn.setEnabled(self._page + 1 < page_count)
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        if hasattr(self, "use_btn"):
            self.use_btn.setEnabled(self.gallery.currentItem() is not None)

    def _browse_file(self) -> None:
        default_dir = resolve_saved_images_directory()
        start_dir = str(default_dir) if default_dir.is_dir() else ""
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Choose Screenshot Image",
            start_dir,
            "Images (*.png *.jpg *.jpeg *.webp *.bmp)",
        )
        if path:
            self._browsed_path = path
            self.accept()

    def selected_source(self) -> Any:
        """Return the chosen PIL image or image path, or ``None`` if canceled."""
        if self._browsed_path:
            return self._browsed_path
        item = self.gallery.currentItem()
        if item is None:
            return None
        raw_idx = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(raw_idx, int) and 0 <= raw_idx < len(self._sources):
            return self._sources[raw_idx]
        return None


class _CardEditor(QDialog):
    def __init__(
        self,
        card: Flashcard,
        parent: QWidget,
        decks: list[str] | None = None,
        *,
        preview_image: Any = None,
        recent_captures: Sequence[tuple[str, Any]] | None = None,
        audio_url: str = "",
        audio_language: str = "auto",
    ) -> None:
        super().__init__(parent)
        title = "Edit Card" if (card.front or card.back) else "Add Card"
        self.setWindowTitle(title)
        if not (icon := load_icon()).isNull():
            self.setWindowIcon(icon)
        if parent is not None and bool(parent.windowFlags() & Qt.WindowType.WindowStaysOnTopHint):
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.setMinimumSize(500, 520)
        StyleSheet.AUXILIARY_WINDOW.apply(self)

        self._preview_image: Any = preview_image
        self._image_path: str = card.image_path.strip()
        self._audio_url: str = str(audio_url or "").strip()
        self._audio_language: str = str(audio_language or "auto").strip() or "auto"
        self._audio_job: _AnkiJob | None = None
        self._closed: bool = False
        self._audio_path: str = ""
        if card.audio_path and Path(card.audio_path).is_file():
            self._audio_path = card.audio_path.strip()
        elif card.front.strip():
            cached_audio = find_cached_pronunciation_audio(
                card.front.strip(),
                self._audio_language,
                audio_url=self._audio_url,
            )
            if cached_audio is not None:
                self._audio_path = str(cached_audio)
        self._recent_captures: list[tuple[str, Any]] = list(recent_captures or ())

        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 18, 20, 18)
        outer.setSpacing(12)
        outer.addWidget(SubtitleLabel(title, self))

        form = QFormLayout()
        form.setSpacing(10)
        self.deck = ComboBox(self)
        self.deck.setAccessibleName("Deck")
        deck_choices = list(decks or [DEFAULT_DECK])
        current_deck = card.deck.strip() or DEFAULT_DECK
        if current_deck not in deck_choices:
            deck_choices.append(current_deck)
        self.deck.addItems(deck_choices)
        self.deck.setCurrentIndex(max(0, self.deck.findText(current_deck)))
        form.addRow("Deck", self.deck)

        self.front = TextEdit(self)
        self.back = TextEdit(self)
        for field, label, value in ((self.front, "Front", card.front), (self.back, "Back", card.back)):
            field.setAccessibleName(label)
            field.setPlainText(value)
            field.setAcceptRichText(False)
            field.setMinimumHeight(76)
            field.textChanged.connect(self._validate_fields)
            form.addRow(label, field)

        self.sentence = TextEdit(self)
        self.sentence.setAccessibleName("Sentence context")
        self.sentence.setPlaceholderText("Optional example or captured sentence (editable to fix OCR typos)...")
        self.sentence.setAcceptRichText(False)
        self.sentence.setPlainText(card.sentence)
        self.sentence.setMinimumHeight(62)
        self.sentence.setMaximumHeight(92)
        form.addRow("Sentence", self.sentence)

        self.tags = LineEdit(self)
        self.tags.setAccessibleName("Tags")
        self.tags.setPlaceholderText("Separate tags with spaces")
        self.tags.setText(" ".join(card.tags))
        form.addRow("Tags", self.tags)

        img_wrap = QWidget(self)
        img_col = QVBoxLayout(img_wrap)
        img_col.setContentsMargins(0, 0, 0, 0)
        img_col.setSpacing(6)
        img_controls = QHBoxLayout()
        img_controls.setContentsMargins(0, 0, 0, 0)
        img_controls.setSpacing(8)
        self.include_image = CheckBox("Attach screenshot", img_wrap)
        self.include_image.toggled.connect(self._sync_image_preview)
        img_controls.addWidget(self.include_image)
        img_controls.addStretch(1)
        self.pick_capture_btn = PushButton(
            load_qta_icon("mdi6.image-multiple-outline"),
            "From captures…",
            img_wrap,
        )
        self.pick_capture_btn.setToolTip("Pick a screenshot from recent app captures")
        self.pick_capture_btn.clicked.connect(self._choose_from_captures)
        img_controls.addWidget(self.pick_capture_btn)
        self.choose_image_btn = PushButton(load_qta_icon("mdi6.image-plus-outline"), "From file…", img_wrap)
        self.choose_image_btn.clicked.connect(self._choose_image_file)
        img_controls.addWidget(self.choose_image_btn)
        self.clear_image_btn = PushButton(load_qta_icon("mdi6.close"), "Remove", img_wrap)
        self.clear_image_btn.clicked.connect(self._clear_image)
        img_controls.addWidget(self.clear_image_btn)
        img_col.addLayout(img_controls)

        self.image_preview = QLabel(img_wrap)
        self.image_preview.setAccessibleName("Screenshot preview")
        self.image_preview.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.image_preview.setFixedHeight(78)
        img_col.addWidget(self.image_preview)
        form.addRow("Screenshot", img_wrap)

        aud_wrap = QWidget(self)
        aud_row = QHBoxLayout(aud_wrap)
        aud_row.setContentsMargins(0, 0, 0, 0)
        aud_row.setSpacing(8)
        self.include_audio = CheckBox("Attach audio", aud_wrap)
        self.include_audio.toggled.connect(lambda _checked: self._sync_audio_preview())
        aud_row.addWidget(self.include_audio)
        self.audio_label = CaptionLabel("", aud_wrap)
        self.audio_label.setTextFormat(Qt.TextFormat.PlainText)
        aud_row.addWidget(self.audio_label, 1)
        self.fetch_audio_btn = PushButton(load_qta_icon("mdi6.volume-high"), "Fetch", aud_wrap)
        self.fetch_audio_btn.setToolTip("Fetch pronunciation audio clip")
        self.fetch_audio_btn.clicked.connect(self._fetch_audio_clip)
        aud_row.addWidget(self.fetch_audio_btn)
        self.choose_audio_btn = PushButton(load_qta_icon("mdi6.music-note-plus"), "From file…", aud_wrap)
        self.choose_audio_btn.clicked.connect(self._choose_audio_file)
        aud_row.addWidget(self.choose_audio_btn)
        self.clear_audio_btn = PushButton(load_qta_icon("mdi6.close"), "Remove", aud_wrap)
        self.clear_audio_btn.clicked.connect(self._clear_audio)
        aud_row.addWidget(self.clear_audio_btn)
        form.addRow("Audio", aud_wrap)
        outer.addLayout(form, 1)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch(1)
        self.cancelButton = PushButton("Cancel", self)
        self.cancelButton.clicked.connect(self.reject)
        buttons.addWidget(self.cancelButton)
        self.yesButton = PrimaryPushButton("Save Card", self)
        self.yesButton.clicked.connect(self.accept)
        buttons.addWidget(self.yesButton)
        outer.addLayout(buttons)

        has_initial_img = bool(
            self._preview_image is not None
            or (self._image_path and Path(self._image_path).is_file())
        )
        self.include_image.setChecked(has_initial_img)
        self._sync_image_preview()
        has_initial_aud = bool(self._audio_path and Path(self._audio_path).is_file())
        self.include_audio.setChecked(has_initial_aud)
        self._sync_audio_preview()
        self._validate_fields()
        (self.back if card.front else self.front).setFocus()

    def done(self, result: int) -> None:
        self._closed = True
        super().done(result)

    def _validate_fields(self) -> None:
        self.yesButton.setEnabled(bool(self.front.toPlainText().strip() and self.back.toPlainText().strip()))
        if hasattr(self, "fetch_audio_btn"):
            self.fetch_audio_btn.setEnabled(self._audio_job is None and bool(self.front.toPlainText().strip()))

    def resolved_audio_source(self) -> str:
        """Return the active audio file path when audio attachment is enabled."""
        if not self.include_audio.isChecked():
            return ""
        if self._audio_path and Path(self._audio_path).is_file():
            return self._audio_path
        return ""

    def _sync_audio_preview(self, status_override: str = "") -> None:
        has_aud = bool(self._audio_path and Path(self._audio_path).is_file())
        self.include_audio.setEnabled(has_aud)
        self.clear_audio_btn.setEnabled(has_aud)
        self.fetch_audio_btn.setEnabled(self._audio_job is None and bool(self.front.toPlainText().strip()))
        if status_override:
            self.audio_label.setText(status_override)
        elif has_aud and self.include_audio.isChecked():
            self.audio_label.setText(Path(self._audio_path).name)
        elif has_aud:
            self.audio_label.setText("Audio disabled")
        else:
            self.audio_label.setText("No audio")

    def _fetch_audio_clip(self) -> None:
        word = self.front.toPlainText().strip()
        if not word or self._audio_job is not None:
            return
        word_first_line = next((line.strip() for line in word.splitlines() if line.strip()), word)
        job = _AnkiJob(
            lambda: fetch_pronunciation_audio(
                word_first_line,
                self._audio_language,
                audio_url=self._audio_url,
            )
        )
        self._audio_job = job
        job.signals.finished.connect(self._on_audio_fetched)
        self._sync_audio_preview("Fetching audio…")
        pool = QThreadPool.globalInstance()
        if pool is not None:
            pool.start(job)
        else:
            job.run()

    def _on_audio_fetched(self, result: object, error: str) -> None:
        self._audio_job = None
        if self._closed:
            return
        if not error and result is not None and Path(str(result)).is_file():
            self._audio_path = str(result)
            self.include_audio.setChecked(True)
            self._sync_audio_preview()
        else:
            self._sync_audio_preview("Audio unavailable")

    def _choose_audio_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Choose Audio Clip",
            "",
            "Audio files (*.mp3 *.ogg *.wav *.m4a)",
        )
        if not path:
            return
        self._audio_path = path
        self.include_audio.setChecked(True)
        self._sync_audio_preview()

    def _clear_audio(self) -> None:
        self._audio_path = ""
        self.include_audio.setChecked(False)
        self._sync_audio_preview()

    def resolved_image_source(self) -> Any:
        """Return the active PIL Image or file path when screenshot attachment is enabled."""
        if not self.include_image.isChecked():
            return None
        if self._preview_image is not None:
            return self._preview_image
        if self._image_path and Path(self._image_path).is_file():
            return self._image_path
        return None

    def _load_preview_pixmap(self) -> QPixmap | None:
        return _pil_or_path_pixmap(self._preview_image, self._image_path)

    def _sync_image_preview(self) -> None:
        has_img = bool(
            self._preview_image is not None
            or (self._image_path and Path(self._image_path).is_file())
        )
        self.include_image.setEnabled(has_img)
        self.clear_image_btn.setEnabled(has_img)
        pm = self._load_preview_pixmap() if (has_img and self.include_image.isChecked()) else None
        if pm is not None:
            scaled = pm.scaled(144, 74, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            self.image_preview.setPixmap(scaled)
            self.image_preview.show()
        else:
            self.image_preview.clear()
            self.image_preview.hide()

    def _choose_from_captures(self) -> None:
        dlg = _CaptureGalleryDialog(self, recent_captures=self._recent_captures)
        if not dlg.exec():
            return
        src = dlg.selected_source()
        if src is None:
            return
        if isinstance(src, str):
            self._preview_image = None
            self._image_path = src
        else:
            self._preview_image = src
            self._image_path = ""
        self.include_image.setChecked(True)
        self._sync_image_preview()

    def _choose_image_file(self) -> None:
        default_dir = resolve_saved_images_directory()
        start_dir = str(default_dir) if default_dir.is_dir() else ""
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Choose Screenshot Image",
            start_dir,
            "Images (*.png *.jpg *.jpeg *.webp *.bmp)",
        )
        if not path:
            return
        self._preview_image = None
        self._image_path = path
        self.include_image.setChecked(True)
        self._sync_image_preview()

    def _clear_image(self) -> None:
        self._preview_image = None
        self._image_path = ""
        self.include_image.setChecked(False)
        self._sync_image_preview()


def edit_flashcard(
    parent: QWidget,
    card: Flashcard,
    decks: list[str] | None = None,
    *,
    preview_image: Any = None,
    recent_captures: Sequence[tuple[str, Any]] | None = None,
    audio_url: str = "",
    audio_language: str = "auto",
) -> Flashcard | None:
    editor = _CardEditor(
        card,
        parent.window(),
        decks=decks,
        preview_image=preview_image,
        recent_captures=recent_captures,
        audio_url=audio_url,
        audio_language=audio_language,
    )
    if not editor.exec():
        return None
    img_source = editor.resolved_image_source()
    saved_image_path = save_anki_card_image(img_source, card.id) if img_source is not None else ""
    aud_source = editor.resolved_audio_source()
    saved_audio_path = save_anki_card_audio(aud_source, card.id) if aud_source else ""
    edited = Flashcard.create(
        editor.front.toPlainText(),
        editor.back.toPlainText(),
        editor.tags.text(),
        editor.deck.currentText(),
        sentence=editor.sentence.toPlainText(),
        image_path=saved_image_path,
        study_status=card.study_status,
        review_count=card.review_count,
        last_reviewed_at=card.last_reviewed_at,
        audio_path=saved_audio_path,
        due_at=card.due_at,
        interval_days=card.interval_days,
        ease_factor=card.ease_factor,
    )
    return replace(edited, id=card.id)


class _AnkiSignals(QObject):
    finished = pyqtSignal(object, str)


class _AnkiJob(QRunnable):
    def __init__(self, work: Callable[[], Any]) -> None:
        super().__init__()
        self.work = work
        self.signals = _AnkiSignals()

    def run(self) -> None:
        try:
            result = self.work()
        except Exception as exc:
            self.signals.finished.emit(None, str(exc) or type(exc).__name__)
        else:
            self.signals.finished.emit(result, "")


class AnkiPage(QWidget):
    collection_changed = pyqtSignal()

    def __init__(self, settings: SettingsManager) -> None:
        super().__init__()
        self.settings = settings
        self._busy = False
        self._profile = ""
        self._desktop_decks: list[str] = []
        self._local_decks: list[str] = [DEFAULT_DECK]
        self._all_cards: list[Flashcard] = []
        self._cards: list[Flashcard] = []
        self._active_source: tuple[str, str] | None = None
        self._file_source: tuple[str, str, CardPreview, str, bool] | None = None
        self._card_window: AnkiCardWindow | None = None
        self._card_window_is_desktop: bool = False
        self._job: _AnkiJob | None = None
        self._sync_jobs: set[_AnkiJob] = set()
        self._on_success: Callable[[Any], None] | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 14, 20, 16)
        layout.setSpacing(10)

        heading = QHBoxLayout()
        title = QVBoxLayout()
        title.setSpacing(3)
        title.addWidget(TitleLabel("Anki", self))
        description = BodyLabel(
            "Study flashcards, organize local decks, open .apkg / .colpkg packages, or sync with Anki Desktop.",
            self,
        )
        description.setObjectName("PageHeaderSubtitle")
        description.setWordWrap(True)
        title.addWidget(description)
        heading.addLayout(title, 1)
        self.open_file = PrimaryPushButton(
            load_primary_qta_icon("mdi6.folder-open-outline"),
            "Open Deck / Collection…",
            self,
        )
        self.open_file.clicked.connect(self._open_deck_file)
        heading.addWidget(self.open_file)
        layout.addLayout(heading)

        self.sections = SegmentedWidget(self)
        self.pages = QStackedWidget(self)
        layout.addWidget(self.sections)
        self.status = CaptionLabel("", self)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.hide()
        layout.addWidget(self.status)
        layout.addWidget(self.pages, 1)

        # Study Viewer tab
        self.viewer = FlashcardViewer(self.pages)
        self.viewer.save_requested.connect(self._copy_preview_card)
        self.viewer.source_selected.connect(self._open_viewer_source)
        self.viewer.card_window_requested.connect(self.open_card_window)
        self.viewer.open_file_requested.connect(self._open_deck_file)
        self.viewer.add_card_requested.connect(self._new_card)
        self.viewer.connect_desktop_requested.connect(lambda: self._show_section("desktop"))
        self.viewer.review_submitted.connect(self._on_viewer_review_submitted)

        # Anki Desktop tab
        desktop = SimpleCardWidget(self)
        desktop_layout = QVBoxLayout(desktop)
        desktop_layout.setContentsMargins(14, 12, 14, 12)
        connection = QHBoxLayout()
        connection.addWidget(StrongBodyLabel("Anki Desktop", desktop))
        self.connect_button = PushButton("Connect to Anki", desktop)
        self.connect_button.clicked.connect(self._connect)
        connection.addWidget(self.connect_button)
        self.api_key = LineEdit(desktop)
        self.api_key.setEchoMode(LineEdit.EchoMode.Password)
        self.api_key.setAccessibleName("AnkiConnect API key")
        self.api_key.setPlaceholderText("API key, if configured")
        self.api_key.setMaximumWidth(235)
        connection.addWidget(self.api_key)
        connection.addStretch(1)
        setup = PushButton("Get AnkiConnect", desktop)
        setup.setToolTip("Install add-on 2055492159 from Tools → Add-ons in Anki Desktop, then restart Anki.")
        setup.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(ANKI_ADDON_URL)))
        connection.addWidget(setup)
        desktop_layout.addLayout(connection)

        self.desktop_controls = QWidget(desktop)
        controls = QVBoxLayout(self.desktop_controls)
        controls.setContentsMargins(0, 0, 0, 0)
        destinations = QHBoxLayout()
        self.deck = ComboBox(self.desktop_controls)
        self.model = ComboBox(self.desktop_controls)
        self.front = ComboBox(self.desktop_controls)
        self.back = ComboBox(self.desktop_controls)
        self.sentence_field = ComboBox(self.desktop_controls)
        self.picture_field = ComboBox(self.desktop_controls)
        self.audio_field = ComboBox(self.desktop_controls)
        for fields in (
            (("Deck", self.deck), ("Note type", self.model)),
            (("Front field", self.front), ("Back field", self.back)),
            (
                ("Sentence field", self.sentence_field),
                ("Picture field", self.picture_field),
                ("Audio field", self.audio_field),
            ),
        ):
            form = QFormLayout()
            for label, combo in fields:
                combo.setAccessibleName(label)
                form.addRow(label, combo)
            destinations.addLayout(form, 1)
        self.deck.currentIndexChanged.connect(self._destination_changed)
        self.model.currentIndexChanged.connect(self._load_fields)
        self.front.currentIndexChanged.connect(self._destination_changed)
        self.back.currentIndexChanged.connect(self._destination_changed)
        self.sentence_field.currentIndexChanged.connect(self._destination_changed)
        self.picture_field.currentIndexChanged.connect(self._destination_changed)
        self.audio_field.currentIndexChanged.connect(self._destination_changed)
        controls.addLayout(destinations)
        deck_actions = QHBoxLayout()
        self.preview_deck = PushButton("Study in Viewer", self.desktop_controls)
        self.preview_deck.clicked.connect(self._preview_connected_deck)
        deck_actions.addWidget(self.preview_deck)
        browse = PushButton("Browse in Anki", self.desktop_controls)
        browse.clicked.connect(lambda: self._open_deck(study=False))
        deck_actions.addWidget(browse)
        study = PushButton("Study in Anki", self.desktop_controls)
        study.clicked.connect(lambda: self._open_deck(study=True))
        deck_actions.addWidget(study)
        files_button = DropDownPushButton("Import / Export", self.desktop_controls)
        files_menu = RoundMenu(parent=files_button)
        self.import_deck = Action("Import deck notes into Collection", parent=files_menu)
        self.import_deck.triggered.connect(self._copy_deck)
        import_package = Action("Import .apkg into Anki…", parent=files_menu)
        import_package.triggered.connect(self._import_package)
        export_package = Action("Export deck as .apkg…", parent=files_menu)
        export_package.triggered.connect(self._export_package)
        files_menu.addActions([self.import_deck, import_package, export_package])
        files_button.setMenu(files_menu)
        deck_actions.addWidget(files_button)
        deck_actions.addStretch(1)
        controls.addLayout(deck_actions)
        desktop_layout.addWidget(self.desktop_controls)
        desktop_hint = BodyLabel(
            "Connect to browse your Anki Desktop decks in the Study viewer or send local cards to Anki Desktop.",
            desktop,
        )
        desktop_hint.setWordWrap(True)
        desktop_layout.addWidget(desktop_hint)
        desktop_layout.addStretch(1)

        # Collection tab
        collection = SimpleCardWidget(self)
        collection_layout = QVBoxLayout(collection)
        collection_layout.setContentsMargins(14, 12, 14, 12)
        collection_layout.setSpacing(10)

        collection_heading = QHBoxLayout()
        self.collection_count = SubtitleLabel("Collection", collection)
        collection_heading.addWidget(self.collection_count)
        collection_heading.addStretch(1)
        self.collection_deck = ComboBox(collection)
        self.collection_deck.setAccessibleName("Filter collection by deck")
        self.collection_deck.setMinimumWidth(160)
        self.collection_deck.currentIndexChanged.connect(self._on_collection_deck_changed)
        collection_heading.addWidget(self.collection_deck)
        self.new_deck = PushButton(load_qta_icon("mdi6.folder-plus-outline"), "New Deck…", collection)
        self.new_deck.clicked.connect(self._new_deck)
        collection_heading.addWidget(self.new_deck)
        self.delete_deck = PushButton("Delete Deck", collection)
        self.delete_deck.clicked.connect(self._delete_deck)
        collection_heading.addWidget(self.delete_deck)
        self.new = PushButton(load_qta_icon("mdi6.plus"), "Add Card…", collection)
        self.new.clicked.connect(self._new_card)
        collection_heading.addWidget(self.new)
        collection_layout.addLayout(collection_heading)

        self.empty_collection = BodyLabel(
            "Add a card from Translate or History, or import a text file to start building your Collection.",
            collection,
        )
        self.empty_collection.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_collection.setWordWrap(True)
        self.empty_collection.setMinimumHeight(105)
        collection_layout.addWidget(self.empty_collection, 1)

        self.table = TableWidget(collection)
        self.table.setAccessibleName("Collection cards")
        self.table.setColumnCount(4)
        self.table.setHorizontalHeaderLabels(["Front", "Back", "Deck", "Tags"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setBorderVisible(True)
        self.table.setBorderRadius(8)
        self.table.setAlternatingRowColors(True)
        if header := self.table.horizontalHeader():
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
            header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
            header.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
            header.resizeSection(2, 135)
            header.resizeSection(3, 145)
        if header := self.table.verticalHeader():
            header.hide()
        self.table.setMinimumHeight(140)
        self.table.itemSelectionChanged.connect(self._sync_controls)
        self.table.itemActivated.connect(lambda _item: self._edit_selected())

        self.collection_actions = QWidget(collection)
        edit_row = QHBoxLayout(self.collection_actions)
        edit_row.setContentsMargins(0, 0, 0, 0)
        self.study_collection = PushButton(load_qta_icon("mdi6.play-outline"), "Study Deck", self.collection_actions)
        self.study_collection.clicked.connect(self._study_collection_deck)
        edit_row.addWidget(self.study_collection)
        self.open_card_window_btn = PushButton(load_qta_icon("mdi6.card-text-outline"), "Card Window", self.collection_actions)
        self.open_card_window_btn.clicked.connect(lambda: self.open_card_window(from_collection=True))
        edit_row.addWidget(self.open_card_window_btn)
        self.edit = PushButton("Edit…", self.collection_actions)
        self.edit.clicked.connect(self._edit_selected)
        edit_row.addWidget(self.edit)
        self.remove = PushButton("Delete", self.collection_actions)
        self.remove.clicked.connect(self._remove_selected)
        edit_row.addWidget(self.remove)
        edit_row.addStretch(1)
        self.send = PrimaryPushButton(
            load_primary_qta_icon("mdi6.send-outline"),
            "Send to Anki Desktop",
            self.collection_actions,
        )
        self.send.clicked.connect(self._send_selected)
        edit_row.addWidget(self.send)
        collection_layout.addWidget(self.collection_actions)
        collection_layout.addWidget(self.table, 1)

        files = QHBoxLayout()
        self.import_text = PushButton("Import Text File…", collection)
        self.import_text.clicked.connect(self._import_text)
        files.addWidget(self.import_text)
        self.export_text = PushButton("Export as TSV…", collection)
        self.export_text.clicked.connect(self._export_text)
        files.addWidget(self.export_text)
        self.export_apkg = PushButton("Export as .apkg…", collection)
        self.export_apkg.clicked.connect(self._export_collection_package)
        files.addWidget(self.export_apkg)
        files.addStretch(1)
        collection_layout.addLayout(files)

        self.section_pages = {"viewer": self.viewer, "collection": collection, "desktop": desktop}
        for route, label in (("viewer", "Study"), ("collection", "Collection"), ("desktop", "Anki Desktop")):
            self.pages.addWidget(self.section_pages[route])
            self.sections.addItem(route, label, lambda _checked=False, key=route: self._show_section(key))
        self._show_section("viewer")
        self.refresh_collection()

    def showEvent(self, event: QShowEvent | None) -> None:
        super().showEvent(event)
        self.refresh_collection()

    def closeEvent(self, event: QCloseEvent | None) -> None:
        if self._card_window is not None:
            self._card_window.close()
            self._card_window = None
        super().closeEvent(event)

    def open_card_window(self, *, from_collection: bool = False) -> AnkiCardWindow | None:
        """Open the active viewer deck or selected Collection deck in a floating Card Window."""
        if from_collection or not self.viewer._cards.cards:
            deck = self._selected_collection_deck()
            cards = self._collection_cards_for_deck(deck)
            if not cards:
                return None
            selected = self._selected_cards()
            decks = tuple(dict.fromkeys(card.deck for card in cards if card.deck))
            preview = CardPreview(cards, decks=decks)
            title = deck or "Collection"
            selected_id = selected[0].id if selected else ""
            allow_copy = False
            is_desktop = False
        else:
            cards = list(self.viewer._cards.cards)
            decks = tuple(dict.fromkeys(card.deck for card in cards if card.deck))
            preview = CardPreview(cards, decks=decks)
            title = self.viewer.title.text()
            current = self.viewer._current_card()
            selected_id = current.id if current is not None else ""
            allow_copy = not self.viewer.save_to_collection.isHidden()
            is_desktop = bool(self._active_source and self._active_source[0] == "desktop")

        self._card_window_is_desktop = is_desktop
        if self._card_window is None:
            self._card_window = AnkiCardWindow()
            self._card_window.save_requested.connect(self._copy_preview_card)
            self._card_window.study_progress_changed.connect(self._on_card_study_progress)
            self._card_window.review_submitted.connect(self._on_card_window_review_submitted)
        self._card_window.load_cards(title, preview, selected_id=selected_id, allow_copy=allow_copy)
        host = self.window()
        if host is not None and host.isVisible():
            center = host.frameGeometry().center()
            self._card_window.move(
                center.x() - self._card_window.width() // 2,
                center.y() - self._card_window.height() // 2,
            )
        self._card_window.show()
        self._card_window.raise_()
        self._card_window.activateWindow()
        return self._card_window

    def open_card_window_for_cards(
        self,
        title: str,
        cards: list[Flashcard],
        *,
        selected_id: str = "",
    ) -> AnkiCardWindow | None:
        """Open the given Flashcard collection slice in the reusable Card Window."""
        if not cards:
            return None
        decks = tuple(dict.fromkeys(card.deck for card in cards if card.deck))
        preview = CardPreview(list(cards), decks=decks)
        self._card_window_is_desktop = False
        if self._card_window is None:
            self._card_window = AnkiCardWindow()
            self._card_window.save_requested.connect(self._copy_preview_card)
            self._card_window.study_progress_changed.connect(self._on_card_study_progress)
            self._card_window.review_submitted.connect(self._on_card_window_review_submitted)
        self._card_window.load_cards(title, preview, selected_id=selected_id, allow_copy=False)
        host = self.window()
        if host is not None and host.isVisible():
            center = host.frameGeometry().center()
            self._card_window.move(
                center.x() - self._card_window.width() // 2,
                center.y() - self._card_window.height() // 2,
            )
        self._card_window.show()
        self._card_window.raise_()
        self._card_window.activateWindow()
        return self._card_window

    def _selected_cards(self) -> list[Flashcard]:
        selection = self.table.selectionModel()
        rows = selection.selectedRows() if selection else []
        return [self._cards[row.row()] for row in sorted(rows, key=lambda row: row.row()) if row.row() < len(self._cards)]

    def _show_section(self, route: str) -> None:
        self.sections.setCurrentItem(route)
        self.pages.setCurrentWidget(self.section_pages[route])

    def show_collection(self) -> None:
        self.refresh_collection()
        self._show_section("collection")

    def show_drafts(self) -> None:
        self.show_collection()

    def _selected_collection_deck(self) -> str:
        data = self.collection_deck.currentData()
        return str(data) if isinstance(data, str) else ""

    def _collection_cards_for_deck(self, deck: str) -> list[Flashcard]:
        if not deck:
            return list(self._all_cards)
        return [card for card in self._all_cards if card.deck == deck]

    def _sync_viewer_sources(self) -> None:
        sources: list[tuple[str, object]] = [
            (f"Collection — All Decks ({len(self._all_cards):,})", ("collection", "")),
        ]
        for deck in self._local_decks:
            count = sum(1 for card in self._all_cards if card.deck == deck)
            sources.append((f"Collection — {deck} ({count:,})", ("collection", deck)))
        if self._file_source is not None:
            path_str, title, preview, _desc, _allow_copy = self._file_source
            sources.append((f"Deck file — {title} ({len(preview.cards):,})", ("file", path_str)))
        for deck in self._desktop_decks:
            sources.append((f"Anki Desktop — {deck}", ("desktop", deck)))
        self.viewer.set_sources(sources, self._active_source)

    def _load_collection_into_viewer(self, deck: str = "", *, selected_id: str = "") -> None:
        cards = self._collection_cards_for_deck(deck)
        decks = tuple(dict.fromkeys(card.deck for card in cards if card.deck))
        title = deck or "Collection"
        description = (
            f"Cards in your local {deck} deck."
            if deck
            else "All cards in your local Collection."
        )
        self._active_source = ("collection", deck)
        self._sync_viewer_sources()
        self.viewer.show_cards(
            title,
            CardPreview(cards, decks=decks),
            description,
            selected_id=selected_id,
            allow_copy=False,
            empty_title="Your Collection is empty" if not deck else f'"{deck}" has no cards',
            empty_description="Add cards from Translate or History, or open an .apkg / .colpkg / CSV / TSV file.",
        )

    def _open_viewer_source(self, source: object) -> None:
        if not isinstance(source, tuple) or len(source) != 2:
            return
        kind, key = source
        if kind == "collection":
            self._load_collection_into_viewer(str(key))
        elif kind == "file" and self._file_source is not None and self._file_source[0] == key:
            _path_str, title, preview, description, allow_copy = self._file_source
            self._active_source = ("file", str(key))
            self._sync_viewer_sources()
            self.viewer.show_cards(title, preview, description, allow_copy=allow_copy)
        elif kind == "desktop" and self._profile:
            index = self.deck.findText(str(key))
            if index >= 0:
                self.deck.setCurrentIndex(index)
            self._preview_connected_deck()

    def _show_preview(
        self,
        title: str,
        preview: CardPreview,
        description: str,
        *,
        source: tuple[str, str] | None = None,
        selected_id: str = "",
        allow_copy: bool = False,
    ) -> None:
        if source is not None:
            self._active_source = source
        self._sync_viewer_sources()
        self.viewer.show_cards(title, preview, description, selected_id=selected_id, allow_copy=allow_copy)
        self._show_section("viewer")

    def _study_collection_deck(self) -> None:
        selected = self._selected_cards()
        deck = self._selected_collection_deck()
        self._load_collection_into_viewer(deck, selected_id=selected[0].id if selected else "")
        self._show_section("viewer")

    def _copy_preview_card(self, card: Flashcard) -> None:
        target_deck = card.deck.strip() or self._selected_collection_deck() or DEFAULT_DECK
        added = add_collection_cards(
            self.settings,
            [
                Flashcard.create(
                    card.front,
                    card.back,
                    " ".join(card.tags),
                    deck=target_deck,
                    sentence=card.sentence,
                    image_path=card.image_path,
                    audio_path=card.audio_path,
                )
            ],
        )
        self.refresh_collection()
        if added:
            self.collection_changed.emit()
        self._set_status(
            f"Saved card to {target_deck}." if added else f"This card is already in {target_deck}."
        )

    def _on_card_study_progress(self, updated: Flashcard) -> None:
        if update_collection_card(self.settings, updated):
            self._all_cards = [
                updated if c.id == updated.id else c for c in self._all_cards
            ]
            self._populate_table()
            self.viewer.update_card(updated)
            if self._card_window is not None:
                self._card_window.update_card(updated)
            self.collection_changed.emit()

    def _on_viewer_review_submitted(self, card: Flashcard, ease: int) -> None:
        if self._active_source is not None and self._active_source[0] == "desktop":
            self._sync_desktop_review(card, ease)
        elif self._active_source is not None and self._active_source[0] == "collection":
            rating = {1: "again", 3: "good", 4: "easy"}.get(ease, "good")
            updated = schedule_sm2_review(card, rating)
            self._on_card_study_progress(updated)

    def _on_card_window_review_submitted(self, card: Flashcard, ease: int) -> None:
        if self._card_window_is_desktop:
            self._sync_desktop_review(card, ease)

    def _sync_desktop_review(self, card: Flashcard, ease: int) -> None:
        if not self._profile or not card.id.isdigit():
            return
        card_id = int(card.id)
        client = AnkiConnect(self.api_key.text().strip())
        expected = self._profile

        def work() -> list[bool]:
            if client.invoke("getActiveProfile") != expected:
                raise AnkiError("The active Anki profile changed. Connect again before continuing.")
            return client.answer_cards([(card_id, ease)])

        job = _AnkiJob(work)

        def done(result: object, error: str) -> None:
            self._sync_jobs.discard(job)
            if error:
                self._set_status(f"Could not sync review to Anki: {error}")
            elif isinstance(result, list) and result and result[0]:
                self._set_status("Synced review to Anki Desktop.")

        job.signals.finished.connect(done)
        self._sync_jobs.add(job)
        pool = QThreadPool.globalInstance()
        if pool is not None:
            pool.start(job)
        else:
            job.run()

    def _on_collection_deck_changed(self) -> None:
        self._populate_table()

    def refresh_collection(self) -> None:
        self._all_cards = load_collection_cards(self.settings)
        self._local_decks = load_local_decks(self.settings)

        current_deck = self._selected_collection_deck()
        self.collection_deck.blockSignals(True)
        self.collection_deck.clear()
        self.collection_deck.addItem(f"All Decks ({len(self._all_cards)})", userData="")
        for deck in self._local_decks:
            count = sum(1 for card in self._all_cards if card.deck == deck)
            self.collection_deck.addItem(f"{deck} ({count})", userData=deck)
        idx = self.collection_deck.findData(current_deck)
        self.collection_deck.setCurrentIndex(max(0, idx))
        self.collection_deck.blockSignals(False)

        self._populate_table()
        if self._active_source is None:
            if self._all_cards:
                self._load_collection_into_viewer("")
            else:
                self._sync_viewer_sources()
        elif self._active_source[0] == "collection":
            current_id = ""
            if current_card := self.viewer._current_card():
                current_id = current_card.id
            self._load_collection_into_viewer(self._active_source[1], selected_id=current_id)
        else:
            self._sync_viewer_sources()

    def refresh_drafts(self) -> None:
        self.refresh_collection()

    def _populate_table(self) -> None:
        deck_filter = self._selected_collection_deck()
        self._cards = self._collection_cards_for_deck(deck_filter)
        self.collection_count.setText(
            f"{deck_filter} ({len(self._cards)})" if deck_filter else f"Collection ({len(self._cards)})"
        )
        self.empty_collection.setVisible(not self._cards)
        self.table.setVisible(bool(self._cards))
        self.table.blockSignals(True)
        self.table.clearSelection()
        self.table.setRowCount(len(self._cards))
        for row, card in enumerate(self._cards):
            for column, content in enumerate((card.front, card.back, card.deck, " ".join(card.tags))):
                display = content.replace("\n", " ")
                item = QTableWidgetItem(display)
                item.setData(Qt.ItemDataRole.AccessibleTextRole, content)
                tip_parts = [escape(content).replace("\n", "<br>")]
                if column == 0:
                    tip_parts.append(f"<i>Status: {escape(card.study_status.title())}</i>")
                    if card.sentence:
                        tip_parts.append(f"<i>Sentence: {escape(card.sentence)}</i>")
                    if card.image_path and Path(card.image_path).is_file():
                        tip_parts.append("<i>Has screenshot attachment</i>")
                    if card.audio_path and Path(card.audio_path).is_file():
                        tip_parts.append("<i>Has audio attachment</i>")
                    if card.interval_days > 0:
                        tip_parts.append(f"<i>Interval: {card.interval_days}d</i>")
                tooltip = "<br>".join(tip_parts)
                item.setToolTip(f"<p>{tooltip}</p>")
                self.table.setItem(row, column, item)
        self.table.blockSignals(False)
        self._sync_controls()

    def _destination(self) -> AnkiDestination | None:
        deck, model, front, back = (combo.currentText() for combo in (self.deck, self.model, self.front, self.back))
        if all((deck, model, front, back)) and front != back:
            sentence = str(self.sentence_field.currentData() or "")
            picture = str(self.picture_field.currentData() or "")
            audio = str(self.audio_field.currentData() or "")
            return AnkiDestination(
                deck,
                model,
                front,
                back,
                sentence=sentence,
                picture=picture,
                audio=audio,
            )
        return None

    def _sync_controls(self) -> None:
        selected = self._selected_cards()
        enabled = not self._busy
        deck_filter = self._selected_collection_deck()
        self.desktop_controls.setVisible(bool(self._profile))
        self.desktop_controls.setEnabled(enabled)
        self.collection_actions.setEnabled(enabled)
        self.collection_deck.setEnabled(enabled)
        self.new_deck.setEnabled(enabled)
        self.delete_deck.setEnabled(enabled and bool(deck_filter) and deck_filter != DEFAULT_DECK)
        self.new.setEnabled(enabled)
        self.open_file.setEnabled(enabled)
        self.connect_button.setText("Reconnect to Anki" if self._profile else "Connect to Anki")
        self.connect_button.setEnabled(enabled)
        self.api_key.setEnabled(enabled)
        self.table.setEnabled(enabled)
        self.import_text.setEnabled(enabled)
        self.export_text.setEnabled(enabled and bool(self._cards))
        self.export_apkg.setEnabled(enabled and bool(self._cards))
        self.edit.setEnabled(len(selected) == 1)
        self.study_collection.setEnabled(bool(self._cards))
        self.open_card_window_btn.setEnabled(bool(self._cards))
        self.remove.setEnabled(bool(selected))
        mapped = self._destination() is not None
        self.send.setEnabled(bool(self._profile) and mapped and bool(selected))
        self.send.setToolTip(
            f"Send selected cards to {self.deck.currentText()}" if self._profile else "Connect from the Anki Desktop tab first"
        )
        self.import_deck.setEnabled(mapped)
        self.preview_deck.setEnabled(bool(self.deck.currentText()))

    def _run(self, label: str, work: Callable[[], Any], success: Callable[[Any], None]) -> None:
        if self._busy:
            return
        self._busy = True
        self._set_status(label)
        self._sync_controls()
        self._on_success = success
        self._job = _AnkiJob(work)
        self._job.signals.finished.connect(self._finished)
        pool = QThreadPool.globalInstance()
        assert pool is not None
        pool.start(self._job)

    def _set_status(self, message: str) -> None:
        self.status.setText(message)
        self.status.setVisible(bool(message))

    def _finished(self, result: Any, error: str) -> None:
        self._job = None
        self._busy = False
        callback, self._on_success = self._on_success, None
        self._sync_controls()
        if error:
            self._set_status(error)
        elif callback is not None:
            callback(result)

    def _remote(self, label: str, run: Callable[[AnkiConnect], Any], success: Callable[[Any], None]) -> None:
        client = AnkiConnect(self.api_key.text().strip())
        expected = self._profile

        def work() -> Any:
            if not expected or client.invoke("getActiveProfile") != expected:
                raise AnkiError("The active Anki profile changed. Connect again before continuing.")
            return run(client)

        self._run(label, work, success)

    @staticmethod
    def _fill(combo: ComboBox, choices: list[str], preferred: str) -> None:
        combo.blockSignals(True)
        combo.clear()
        combo.addItems(choices)
        combo.setCurrentIndex(max(0, combo.findText(preferred)) if choices else -1)
        combo.blockSignals(False)

    @staticmethod
    def _fill_optional_field(
        combo: ComboBox,
        choices: list[str],
        preferred: str,
        auto_names: frozenset[str],
        excluded: set[str],
    ) -> None:
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("(Append to Back)", userData="")
        for name in choices:
            combo.addItem(name, userData=name)
        selected = ""
        if preferred and preferred in choices:
            selected = preferred
        else:
            for name in choices:
                if name not in excluded and name.strip().casefold() in auto_names:
                    selected = name
                    break
        idx = combo.findData(selected)
        combo.setCurrentIndex(max(0, idx))
        combo.blockSignals(False)

    def _connect(self) -> None:
        client = AnkiConnect(self.api_key.text().strip())
        self._profile = ""

        def discover() -> tuple[str, list[str], list[str]]:
            profile = client.invoke("getActiveProfile")
            if not isinstance(profile, str) or not profile:
                raise AnkiError("Open a profile in Anki Desktop before connecting.")
            return profile, client.names("deckNames"), client.names("modelNames")

        def done(result: tuple[str, list[str], list[str]]) -> None:
            self._profile, decks, models = result
            self._desktop_decks = list(decks)
            saved = self.settings.get("anki_destination", {})
            self._fill(self.deck, decks, saved.get("deck", ""))
            self._fill(self.model, models, saved.get("model", "Basic"))
            self._sync_viewer_sources()
            self._load_fields()

        self._run("Connecting to Anki…", discover, done)

    def _load_fields(self) -> None:
        model = self.model.currentText()
        self._fill(self.front, [], "")
        self._fill(self.back, [], "")
        for optional_combo in (self.sentence_field, self.picture_field, self.audio_field):
            self._fill_optional_field(optional_combo, [], "", frozenset(), set())
        if not model:
            self._set_status(f"Connected to {self._profile}. Create a note type in Anki to continue.")
            self._sync_controls()
            return

        def done(fields: list[str]) -> None:
            saved = self.settings.get("anki_destination", {})
            same_model = saved.get("model") == model
            front = saved.get("front", "Front") if same_model else "Front"
            back = saved.get("back", "Back") if same_model else "Back"
            self._fill(self.front, fields, front)
            remaining = [name for name in fields if name != self.front.currentText()]
            self._fill(self.back, fields, back if back in remaining else (remaining[0] if remaining else ""))
            excluded = {self.front.currentText(), self.back.currentText()}
            self._fill_optional_field(
                self.sentence_field,
                fields,
                saved.get("sentence", "") if same_model else "",
                frozenset({"sentence", "example", "context"}),
                excluded,
            )
            self._fill_optional_field(
                self.picture_field,
                fields,
                saved.get("picture", "") if same_model else "",
                frozenset({"picture", "image", "screenshot"}),
                excluded,
            )
            self._fill_optional_field(
                self.audio_field,
                fields,
                saved.get("audio", "") if same_model else "",
                frozenset({"audio", "sound", "pronunciation"}),
                excluded,
            )
            self._set_status(
                f"Connected to Anki profile {self._profile}." if remaining else "Select a note type with at least two fields."
            )
            self._destination_changed()

        self._remote("Loading note fields…", lambda client: client.names("modelFieldNames", modelName=model), done)

    def _destination_changed(self) -> None:
        if destination := self._destination():
            self.settings.set("anki_destination", vars(destination))
        self._sync_controls()

    def _new_deck(self) -> None:
        dialog = _DeckNameDialog(self.window())
        if not dialog.exec():
            return
        try:
            name = create_local_deck(self.settings, dialog.name.text())
        except AnkiError as exc:
            self._set_status(str(exc))
            return
        self.refresh_collection()
        index = self.collection_deck.findData(name)
        if index >= 0:
            self.collection_deck.setCurrentIndex(index)
        self._set_status(f'Created deck "{name}".')

    def _delete_deck(self) -> None:
        deck = self._selected_collection_deck()
        if not deck or deck == DEFAULT_DECK:
            return
        if not MessageBox(
            f'Delete deck "{deck}"?',
            "All local cards in this deck will be deleted. Cards already in Anki Desktop are unaffected.",
            self.window(),
        ).exec():
            return
        try:
            removed = delete_local_deck(self.settings, deck)
        except AnkiError as exc:
            self._set_status(str(exc))
            return
        self.collection_deck.setCurrentIndex(0)
        if self._active_source == ("collection", deck):
            self._active_source = ("collection", "")
        self.refresh_collection()
        self.collection_changed.emit()
        self._set_status(f'Deleted deck "{deck}" ({removed} card(s) removed).')

    def _recent_captures_for_editor(self) -> list[tuple[str, Any]] | None:
        ctrl = getattr(self.window(), "controller", None)
        captures = getattr(ctrl, "recent_captures", None)
        return list(captures) if captures else None

    def _new_card(self) -> None:
        default_deck = self._selected_collection_deck() or DEFAULT_DECK
        if card := edit_flashcard(
            self,
            Flashcard.create("", "", deck=default_deck),
            decks=self._local_decks,
            recent_captures=self._recent_captures_for_editor(),
        ):
            self._add_imported([card])

    def _edit_selected(self) -> None:
        selected = self._selected_cards()
        if len(selected) != 1 or not (
            edited := edit_flashcard(
                self,
                selected[0],
                decks=self._local_decks,
                recent_captures=self._recent_captures_for_editor(),
            )
        ):
            return
        save_collection_cards(
            self.settings,
            [edited if card.id == edited.id else card for card in load_collection_cards(self.settings)],
        )
        self.refresh_collection()
        self.collection_changed.emit()
        self._set_status("Card saved.")

    def _remove_selected(self) -> None:
        selected = {card.id for card in self._selected_cards()}
        if selected and MessageBox(
            "Delete selected cards?",
            "Cards already sent to Anki Desktop stay in Anki Desktop.",
            self.window(),
        ).exec():
            save_collection_cards(
                self.settings,
                [card for card in load_collection_cards(self.settings) if card.id not in selected],
            )
            self.refresh_collection()
            self.collection_changed.emit()
            self._set_status(f"Deleted {len(selected)} card(s).")

    def _add_imported(self, cards: list[Flashcard]) -> None:
        count = add_collection_cards(self.settings, cards)
        self.refresh_collection()
        if count:
            self.collection_changed.emit()
        self._set_status(
            f"Added {count} card(s) to Collection. {len(cards) - count} already present."
            if cards
            else "No two-sided notes found."
        )

    def _send_selected(self) -> None:
        destination, selected = self._destination(), self._selected_cards()
        if not destination or not selected:
            return

        def done(sent: set[str]) -> None:
            save_collection_cards(
                self.settings,
                [card for card in load_collection_cards(self.settings) if card.id not in sent],
            )
            self.refresh_collection()
            if sent:
                self.collection_changed.emit()
            self._set_status(
                f"Sent {len(sent)} card(s) to {destination.deck}. {len(selected) - len(sent)} kept in Collection."
            )

        self._remote("Sending selected cards…", lambda client: client.add_cards(destination, selected), done)

    def _copy_deck(self) -> None:
        if destination := self._destination():
            self._remote(
                "Reading notes from Anki…",
                lambda client: [replace(card, deck=destination.deck) for card in client.read_deck(destination)],
                self._add_imported,
            )

    def _preview_connected_deck(self) -> None:
        deck = self.deck.currentText()
        if not deck:
            return

        def done(preview: CardPreview) -> None:
            self._set_status("")
            self._show_preview(
                deck,
                preview,
                "Text from cards rendered by Anki Desktop.",
                source=("desktop", deck),
                allow_copy=True,
            )

        self._remote("Loading cards from Anki…", lambda client: client.preview_deck(deck), done)

    def _open_deck(self, *, study: bool) -> None:
        deck = self.deck.currentText()
        if not deck:
            return

        def work(client: AnkiConnect) -> None:
            if study:
                if client.invoke("guiDeckReview", name=deck) is not True:
                    raise AnkiError("Anki could not open this deck for review.")
            else:
                client.invoke("guiBrowse", query=client.deck_query(deck))

        self._remote("Opening Anki…", work, lambda _result: self._set_status("Continue in Anki Desktop."))

    def _import_text(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(self, "Import text flashcards", "", "Text files (*.tsv *.txt *.csv)")
        if filename:
            self._open_text_file(Path(filename))

    def _open_deck_file(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(
            self,
            "Open Anki deck or collection",
            "",
            "Anki files (*.apkg *.colpkg *.tsv *.txt *.csv);;Anki packages (*.apkg *.colpkg);;Text files (*.tsv *.txt *.csv)",
        )
        if not filename:
            return
        path = Path(filename)
        if path.suffix.casefold() in {".apkg", ".colpkg"}:
            def done(preview: CardPreview) -> None:
                self._set_status("")
                description = "Read-only preview from the package. Anki Desktop displays full templates and media."
                self._file_source = (str(path), path.stem, preview, description, True)
                self._show_preview(
                    path.stem,
                    preview,
                    description,
                    source=("file", str(path)),
                    allow_copy=True,
                )

            self._run("Opening Anki package…", lambda: read_package_preview(path), done)
        else:
            self._open_text_file(path)

    def _open_text_file(self, path: Path) -> None:
        target_deck = self._selected_collection_deck()

        def read_with_deck() -> list[Flashcard]:
            cards = read_text_cards(path)
            if target_deck:
                return [replace(card, deck=target_deck) if card.deck == DEFAULT_DECK else card for card in cards]
            return cards

        def done(cards: list[Flashcard]) -> None:
            self._add_imported(cards)
            if cards:
                description = "Added to your Collection for studying or sending to Anki Desktop."
                preview = CardPreview(cards, decks=tuple(dict.fromkeys(card.deck for card in cards if card.deck)))
                self._file_source = (str(path), path.stem, preview, description, False)
                self._show_preview(path.stem, preview, description, source=("file", str(path)))

        self._run("Reading text file…", read_with_deck, done)

    def _export_text(self) -> None:
        filename, _ = QFileDialog.getSaveFileName(self, "Export flashcards as TSV", "flashcards.tsv", "Anki text files (*.tsv)")
        if filename:
            cards = list(self._cards)
            self._run(
                "Writing text file…",
                lambda: write_text_cards(Path(filename), cards),
                lambda _: self._set_status(f"Exported {len(cards)} card(s)."),
            )

    def _export_collection_package(self) -> None:
        if not self._cards:
            return
        box = MessageBox(
            "Export Anki package",
            f"Export {len(self._cards)} card(s) to a standalone .apkg package with images and audio.",
            self.window(),
        )
        scheduling = CheckBox("Include local study progress (SM-2)", box.widget)
        box.textLayout.addWidget(scheduling)
        if not box.exec():
            return
        include = scheduling.isChecked()
        deck_label = self._selected_collection_deck() or "collection"
        safe_name = "".join(ch if ch.isalnum() or ch in {"-", "_"} else "_" for ch in deck_label).strip("_") or "collection"
        filename, _ = QFileDialog.getSaveFileName(
            self,
            "Export Anki package",
            f"{safe_name}.apkg",
            "Anki deck packages (*.apkg)",
        )
        if not filename:
            return
        path = Path(filename).resolve()
        if path.suffix.casefold() != ".apkg":
            path = path.with_name(path.name + ".apkg")
        cards = list(self._cards)
        self._run(
            "Writing Anki package…",
            lambda: write_package_cards(path, cards, include_scheduling=include),
            lambda _: self._set_status(f"Exported {len(cards)} card(s) to {path.name}."),
        )

    def _import_package(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(self, "Import package into Anki", "", "Anki deck packages (*.apkg)")
        if filename:
            path = Path(filename).resolve()
            if path.suffix.casefold() != ".apkg" or path.name.casefold() == "collection.apkg":
                self._set_status("Choose a deck package (.apkg). Collection backups (.colpkg) can be opened to browse or restored in Anki Desktop.")
                return
            self._remote(
                "Opening the import dialog in Anki…",
                lambda client: client.invoke("guiImportFile", path=path.as_posix()),
                lambda _: self._set_status("Review the import in Anki Desktop, then reconnect to refresh the deck list."),
            )

    def _export_package(self) -> None:
        deck = self.deck.currentText()
        if not deck:
            return
        box = MessageBox("Export Anki package", f"Export the deck {deck} using Anki Desktop.", self.window())
        scheduling = CheckBox("Include review history and scheduling", box.widget)
        box.textLayout.addWidget(scheduling)
        if not box.exec():
            return
        include = scheduling.isChecked()
        filename, _ = QFileDialog.getSaveFileName(self, "Export Anki package", "deck.apkg", "Anki deck packages (*.apkg)")
        if filename:
            path = Path(filename).resolve()
            if path.suffix.casefold() != ".apkg":
                path = path.with_name(path.name + ".apkg")
                if path.exists() and not MessageBox(
                    "Replace deck package?", f"Replace {path.name}?", self.window()
                ).exec():
                    return
            self._remote(
                "Exporting deck from Anki…",
                lambda client: client.export_package(deck, path, include_scheduling=include),
                lambda _: self._set_status(f"Saved {path.name}."),
            )
