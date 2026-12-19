"""Platform-specific setup instructions and live setup console shared by OCR settings and onboarding."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from datetime import datetime

from PyQt6.QtCore import QEvent, QSize, Qt
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QSizePolicy,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    HyperlinkLabel,
    PushButton,
    SmoothScrollArea,
    StrongBodyLabel,
    SubtitleLabel,
    TableWidget,
    ToolButton,
    TransparentToolButton,
    isDarkTheme,
    qconfig,
)

from .icons import load_colored_qta_icon, load_qta_icon
from .smooth_scroll import attach_wheel_scroller


class OCRSetupFlowBanner(QFrame):
    """Compact horizontal Step 1 → Step 2 → Ready status banner for OCR settings pages."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("OCRSetupFlowBanner")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._steps: list[tuple[str, str, str]] = [
            ("Step 1 · Runtime", "Checking…", "pending"),
            ("Step 2 · Models", "Checking…", "pending"),
            ("Ready", "Checking…", "pending"),
        ]

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(8)

        self._step_widgets: list[tuple[QFrame, QLabel, QLabel, QLabel]] = []
        self._arrows: list[QLabel] = []

        for idx in range(3):
            if idx > 0:
                arrow = QLabel(self)
                arrow.setAlignment(Qt.AlignmentFlag.AlignCenter)
                arrow.setFixedWidth(18)
                layout.addWidget(arrow)
                self._arrows.append(arrow)

            cell = QFrame(self)
            cell.setObjectName("OCRFlowStepCell")
            cell.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            cell_layout = QHBoxLayout(cell)
            cell_layout.setContentsMargins(10, 7, 10, 7)
            cell_layout.setSpacing(8)

            badge = QLabel(str(idx + 1), cell)
            badge.setObjectName("OCRFlowStepBadge")
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            badge.setFixedSize(22, 22)

            text_col = QVBoxLayout()
            text_col.setContentsMargins(0, 0, 0, 0)
            text_col.setSpacing(1)
            title_lbl = QLabel("", cell)
            title_lbl.setObjectName("OCRFlowStepTitle")
            detail_lbl = QLabel("", cell)
            detail_lbl.setObjectName("OCRFlowStepDetail")
            detail_lbl.setWordWrap(True)
            text_col.addWidget(title_lbl)
            text_col.addWidget(detail_lbl)

            cell_layout.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)
            cell_layout.addLayout(text_col, 1)
            layout.addWidget(cell, 1)
            self._step_widgets.append((cell, badge, title_lbl, detail_lbl))

        qconfig.themeChanged.connect(self._apply_styles)
        self._apply_styles()

    def set_steps(self, steps: list[tuple[str, str, str]]) -> None:
        """Update the 3 flow steps.

        Each tuple is ``(title, detail, state)`` where *state* is one of
        ``"done"``, ``"warning"``, ``"active"``, or ``"pending"``.
        """
        self._steps = list(steps[:3])
        while len(self._steps) < 3:
            self._steps.append(("", "", "pending"))
        self._apply_styles()
        self.updateGeometry()
        self.update()

    def _apply_styles(self) -> None:
        dark = isDarkTheme()
        card_bg = "rgba(255, 255, 255, 10)" if dark else "rgba(0, 0, 0, 6)"
        card_border = "rgba(255, 255, 255, 22)" if dark else "rgba(0, 0, 0, 18)"
        title_fg = "#f3f4f6" if dark else "#18181b"
        muted_fg = "#a1a1aa" if dark else "#52525b"
        arrow_color = "#71717a" if dark else "#9ca3af"

        self.setStyleSheet(
            f"QFrame#OCRSetupFlowBanner {{ "
            f"background-color: {card_bg}; "
            f"border: 1px solid {card_border}; "
            f"border-radius: 10px; }}"
        )

        arrow_pm = load_colored_qta_icon("mdi6.arrow-right", arrow_color).pixmap(16, 16)
        for arrow in self._arrows:
            arrow.setPixmap(arrow_pm)

        for idx, (cell, badge, title_lbl, detail_lbl) in enumerate(self._step_widgets):
            title, detail, state = self._steps[idx]
            title_lbl.setText(title)
            detail_lbl.setText(detail)

            if state == "done":
                badge_text = "✓"
                badge_bg = "#16a34a" if not dark else "#22c55e"
                badge_fg = "#ffffff" if not dark else "#052e16"
                cell_bg = "rgba(34, 197, 94, 22)" if dark else "rgba(22, 163, 74, 16)"
                cell_border = "rgba(34, 197, 94, 70)" if dark else "rgba(22, 163, 74, 65)"
                detail_fg = "#86efac" if dark else "#15803d"
            elif state == "warning":
                badge_text = "!"
                badge_bg = "#f59e0b"
                badge_fg = "#1c1917"
                cell_bg = "rgba(245, 158, 11, 24)" if dark else "rgba(245, 158, 11, 20)"
                cell_border = "rgba(245, 158, 11, 95)" if dark else "rgba(217, 119, 6, 85)"
                detail_fg = "#fcd34d" if dark else "#b45309"
            elif state == "active":
                badge_text = str(idx + 1)
                badge_bg = "#38bdf8" if dark else "#0284c7"
                badge_fg = "#082f49" if dark else "#ffffff"
                cell_bg = "rgba(56, 189, 248, 20)" if dark else "rgba(2, 132, 199, 14)"
                cell_border = "rgba(56, 189, 248, 80)" if dark else "rgba(2, 132, 199, 70)"
                detail_fg = "#bae6fd" if dark else "#0369a1"
            else:
                badge_text = str(idx + 1) if idx < 2 else "•"
                badge_bg = "rgba(255, 255, 255, 22)" if dark else "rgba(0, 0, 0, 14)"
                badge_fg = muted_fg
                cell_bg = "transparent"
                cell_border = "rgba(255, 255, 255, 16)" if dark else "rgba(0, 0, 0, 14)"
                detail_fg = muted_fg

            badge.setText(badge_text)
            badge.setStyleSheet(
                f"QLabel#OCRFlowStepBadge {{ "
                f"background-color: {badge_bg}; color: {badge_fg}; "
                f"border-radius: 11px; font-weight: 700; font-size: 11px; }}"
            )
            title_lbl.setStyleSheet(
                f"QLabel#OCRFlowStepTitle {{ color: {title_fg}; font-weight: 600; font-size: 12px; background: transparent; }}"
            )
            detail_lbl.setStyleSheet(
                f"QLabel#OCRFlowStepDetail {{ color: {detail_fg}; font-size: 11px; background: transparent; }}"
            )
            cell.setStyleSheet(
                f"QFrame#OCRFlowStepCell {{ "
                f"background-color: {cell_bg}; "
                f"border: 1px solid {cell_border}; "
                f"border-radius: 8px; }}"
            )


class OCRSystemRequirementsCard(QFrame):
    """Collapsible, Steam-style Minimum / Recommended system requirements table(s) with source links."""

    def __init__(
        self,
        summary: str,
        rows: list[tuple[str, str]] | list[tuple[str, str, str]] | None = None,
        parent: QWidget | None = None,
        *,
        sections: list[tuple[str, list[tuple[str, str, str]]]] | None = None,
        sources: list[tuple[str, str]] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("OCRSystemRequirementsCard")
        self._expanded = False
        self._summary = summary

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.setSpacing(6)

        header_widget = QWidget(self)
        header_widget.setCursor(Qt.CursorShape.PointingHandCursor)
        header = QHBoxLayout(header_widget)
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)

        self.toggle_button = PushButton("System requirements", header_widget)
        self.toggle_button.setIcon(load_qta_icon("mdi6.chip"))
        self.toggle_button.clicked.connect(self.toggle_expanded)
        header.addWidget(self.toggle_button)

        self.summary_label = CaptionLabel(summary, header_widget)
        self.summary_label.setWordWrap(True)
        self.summary_label.mousePressEvent = lambda _e: self.toggle_expanded()  # type: ignore[method-assign]
        header.addWidget(self.summary_label, 1)

        self.chevron_button = TransparentToolButton(header_widget)
        self.chevron_button.setFixedSize(26, 26)
        self.chevron_button.setIconSize(QSize(16, 16))
        self.chevron_button.setToolTip("Expand or collapse system requirements")
        self.chevron_button.clicked.connect(self.toggle_expanded)
        header.addWidget(self.chevron_button)
        layout.addWidget(header_widget)

        self._details = QWidget(self)
        details_layout = QVBoxLayout(self._details)
        details_layout.setContentsMargins(2, 4, 2, 2)
        details_layout.setSpacing(10)

        self._tables: list[TableWidget] = []
        self._section_labels: list[QLabel] = []
        table_specs: list[tuple[str, Sequence[tuple[str, ...]]]] = []
        if sections:
            for title, sec_rows in sections:
                table_specs.append((title, list(sec_rows)))
        elif rows:
            table_specs.append(("", list(rows)))

        for title, table_rows in table_specs:
            if title:
                sec_lbl = QLabel(title, self._details)
                sec_lbl.setObjectName("OCRReqSectionTitle")
                details_layout.addWidget(sec_lbl)
                self._section_labels.append(sec_lbl)

            three_col = bool(table_rows) and len(table_rows[0]) == 3
            tbl = TableWidget(self._details)
            if three_col:
                tbl.setColumnCount(3)
                tbl.setHorizontalHeaderLabels(["Specification", "Minimum", "Recommended"])
            else:
                tbl.setColumnCount(2)
                tbl.setHorizontalHeaderLabels(["Specification", "Details"])
            tbl.setRowCount(len(table_rows))
            tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            tbl.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
            tbl.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            tbl.setWordWrap(True)
            tbl.setBorderVisible(True)
            tbl.setBorderRadius(6)
            tbl.verticalHeader().setVisible(False)
            tbl.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            tbl.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

            hdr = tbl.horizontalHeader()
            hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
            hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
            if three_col:
                hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)

            for row_idx, entry in enumerate(table_rows):
                spec_item = QTableWidgetItem(entry[0])
                spec_font = spec_item.font()
                spec_font.setBold(True)
                spec_item.setFont(spec_font)
                tbl.setItem(row_idx, 0, spec_item)
                tbl.setItem(row_idx, 1, QTableWidgetItem(entry[1]))
                if three_col and len(entry) >= 3:
                    tbl.setItem(row_idx, 2, QTableWidgetItem(entry[2]))

            tbl.resizeRowsToContents()
            details_layout.addWidget(tbl)
            self._tables.append(tbl)

        self.table = self._tables[0] if self._tables else TableWidget(self._details)

        if sources:
            src_row = QHBoxLayout()
            src_row.setContentsMargins(2, 0, 2, 0)
            src_row.setSpacing(10)
            src_lbl = CaptionLabel("Sources:", self._details)
            src_row.addWidget(src_lbl)
            for link_text, url in sources:
                link = HyperlinkLabel(link_text, self._details)
                link.setUrl(url)
                src_row.addWidget(link)
            src_row.addStretch(1)
            details_layout.addLayout(src_row)

        self._details.hide()
        layout.addWidget(self._details)

        qconfig.themeChanged.connect(self._apply_styles)
        self._apply_styles()

    def _fit_table_height(self) -> None:
        for tbl in self._tables:
            tbl.resizeRowsToContents()
            header_h = tbl.horizontalHeader().height() or 32
            rows_h = sum(max(30, tbl.rowHeight(r)) for r in range(tbl.rowCount()))
            tbl.setFixedHeight(header_h + rows_h + 6)

    def resizeEvent(self, event: object) -> None:  # type: ignore[override]
        super().resizeEvent(event)  # type: ignore[arg-type]
        if self._expanded:
            self._fit_table_height()

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = bool(expanded)
        self._details.setVisible(self._expanded)
        if self._expanded:
            self._fit_table_height()
        self._apply_styles()

    def toggle_expanded(self) -> None:
        self.set_expanded(not self._expanded)

    def _apply_styles(self) -> None:
        dark = isDarkTheme()
        card_bg = "rgba(255, 255, 255, 8)" if dark else "rgba(0, 0, 0, 4)"
        card_border = "rgba(255, 255, 255, 20)" if dark else "rgba(0, 0, 0, 16)"
        sec_fg = "#f3f4f6" if dark else "#18181b"

        self.setStyleSheet(
            f"QFrame#OCRSystemRequirementsCard {{ "
            f"background-color: {card_bg}; "
            f"border: 1px solid {card_border}; "
            f"border-radius: 8px; }}"
            f"QLabel#OCRReqSectionTitle {{ color: {sec_fg}; font-weight: 600; font-size: 12px; background: transparent; }}"
        )
        icon_name = "mdi6.chevron-up" if self._expanded else "mdi6.chevron-down"
        self.chevron_button.setIcon(load_qta_icon(icon_name))
        self.toggle_button.setIcon(load_qta_icon("mdi6.chip"))


class OCRRecommendationDialog(QDialog):
    """App recommendation guide separating Local/Offline and Cloud/Server OCR methods with Pros & Cons."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        on_select_engine: object | None = None,
    ) -> None:
        super().__init__(parent)
        self._on_select = on_select_engine if callable(on_select_engine) else None
        self.setWindowTitle("Which OCR Engine Should I Use?")
        self.resize(1160, 660)
        self.setMinimumSize(680, 440)

        from screen_translate.ui.theme.style_sheet import StyleSheet

        StyleSheet.AUXILIARY_WINDOW.apply(self)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        layout.addWidget(SubtitleLabel("OCR Engine Comparison & Recommendations", self))

        scroll = SmoothScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

        content = QWidget(scroll)
        content.setObjectName("OCRRecommendationContent")
        content.setStyleSheet("QWidget#OCRRecommendationContent { background: transparent; }")
        cvl = QVBoxLayout(content)
        cvl.setContentsMargins(0, 0, 8, 8)
        cvl.setSpacing(14)

        local_rows: list[tuple[str, str, str, str, str]] = [
            (
                "PaddleOCR\n(Mobile — Recommended)",
                "Low-Moderate\n(CPU friendly, ~1.5-2 GB)",
                "+ Best accuracy-to-speed balance\n+ Fast even on CPU (~58 ms/img)\n+ Strong Chinese, Japanese, Korean & 100+ languages",
                "- Needs isolated uv runtime (~1.5 GB)\n- Slightly heavier than Tesseract",
                "Most users: everyday desktop text, documents, and multilingual captures.",
            ),
            (
                "PaddleOCR\n(Server Variant)",
                "Moderate\n(4+ GB VRAM ideal)",
                "+ Higher accuracy than Mobile\n+ Handles denser layouts well",
                "- Slower on CPU (~383 ms/img)\n- Larger 84.3 MB text detection model",
                "Users with a GPU who want higher local accuracy than Mobile.",
            ),
            (
                "Tesseract\n(Lightest)",
                "Very Low\n(CPU only, ~100 MB)",
                "+ Lightest & fastest startup\n+ Native C++ (no Python ML stack)\n+ 130+ languages",
                "- Lower accuracy on stylized fonts or busy backgrounds",
                "Low-end PCs, clean printed text, documents, and simple UI labels.",
            ),
            (
                "EasyOCR",
                "Moderate\n(CUDA GPU / MPS ideal)",
                "+ Good natural scene-text accuracy\n+ 80+ scripts via PyTorch",
                "- Slower on CPU for large areas\n- Larger PyTorch runtime (~2.5-3.5 GB)",
                "Natural scene text when you have an NVIDIA CUDA GPU or Apple Silicon.",
            ),
            (
                "Unlimited OCR\n(Local Mode)",
                "Very High\n(8-12+ GB VRAM, ~11 GB)",
                "+ 3.34B VLM for dense layouts\n+ Multi-column & table parsing",
                "- Very heavy (6.23 GB weights)\n- Slow on CPU or low-VRAM GPUs",
                "High-VRAM NVIDIA GPUs parsing dense multi-column pages locally.",
            ),
        ]

        cloud_rows: list[tuple[str, str, str, str, str]] = [
            (
                "Unlimited OCR\n(API Server Mode)",
                "Minimal locally\n(0 MB local models)",
                "+ Full 3.34B VLM accuracy\n+ Zero local GPU/RAM load\n+ Fast on SGLang / vLLM server",
                "- Requires running a GPU server (SGLang/vLLM) or cloud API\n- Needs network access",
                "Dense documents when you have a remote/LAN GPU server or Baidu Cloud.",
            ),
            (
                "LLM Vision\n(Cloud API / Local VLM)",
                "Minimal locally\n(0 MB local OCR models)",
                "+ Reads & translates in one step\n+ Best for manga, art & handwriting\n+ Zero OCR runtime setup",
                "- Cloud APIs send screenshots online & may cost tokens\n- Latency depends on API/server",
                "Comics/manga, stylized fonts, handwriting, or zero-install cloud setup.",
            ),
        ]

        self._tables: list[TableWidget] = []
        for section_title, section_rows in (
            ("Local / Offline OCR Engines (Runs on Your PC)", local_rows),
            ("Cloud / API Server Engines (Offloaded to Server or Cloud)", cloud_rows),
        ):
            cvl.addWidget(StrongBodyLabel(section_title, content))
            tbl = self._build_comparison_table(content, section_rows)
            cvl.addWidget(tbl)
            self._tables.append(tbl)

        cvl.addStretch(1)
        scroll.setWidget(content)
        scroll.enableTransparentBackground()
        layout.addWidget(scroll, 1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        btn_close = PushButton("Close", self)
        btn_close.clicked.connect(self.accept)
        footer.addWidget(btn_close)
        layout.addLayout(footer)

    @staticmethod
    def _build_comparison_table(
        parent: QWidget,
        rows: list[tuple[str, str, str, str, str]],
    ) -> TableWidget:
        min_widths = (175, 180, 250, 250, 225)
        total_min_w = sum(min_widths) + 4
        fg = "#e4e4e7" if isDarkTheme() else "#18181b"

        tbl = TableWidget(parent)
        tbl.setColumnCount(5)
        tbl.setHorizontalHeaderLabels(["Engine", "Resource Use", "Pros (+)", "Cons (-)", "Best For"])
        tbl.setRowCount(len(rows))
        tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        tbl.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        tbl.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        tbl.setWordWrap(True)
        tbl.setTextElideMode(Qt.TextElideMode.ElideNone)
        tbl.setBorderVisible(True)
        tbl.setBorderRadius(8)
        tbl.verticalHeader().setVisible(False)
        tbl.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        tbl.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        tbl.setMinimumWidth(total_min_w)
        tbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        hdr = tbl.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        tbl.setColumnWidth(0, min_widths[0])
        tbl.setColumnWidth(1, min_widths[1])

        for r_idx, cols in enumerate(rows):
            for c_idx, text in enumerate(cols):
                lbl = QLabel(text, tbl)
                lbl.setWordWrap(True)
                lbl.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                lbl.setContentsMargins(10, 8, 10, 8)
                weight = "600" if c_idx == 0 else "400"
                lbl.setStyleSheet(
                    f"QLabel {{ color: {fg}; font-weight: {weight}; font-size: 12px; background: transparent; }}"
                )
                tbl.setCellWidget(r_idx, c_idx, lbl)

        OCRRecommendationDialog._fit_comparison_table(tbl, min_widths)
        return tbl

    @staticmethod
    def _fit_comparison_table(tbl: TableWidget, fallback_widths: tuple[int, ...]) -> None:
        total_rows_h = 0
        for r_idx in range(tbl.rowCount()):
            row_h = 48
            for c_idx in range(tbl.columnCount()):
                lbl = tbl.cellWidget(r_idx, c_idx)
                if isinstance(lbl, QLabel):
                    col_w = tbl.columnWidth(c_idx) or fallback_widths[c_idx]
                    inner_w = max(60, col_w - 20)
                    needed_h = lbl.heightForWidth(inner_w) + 18
                    row_h = max(row_h, needed_h)
            tbl.setRowHeight(r_idx, row_h)
            total_rows_h += row_h
        header_h = tbl.horizontalHeader().height() or 36
        tbl.setFixedHeight(header_h + total_rows_h + 8)

    def resizeEvent(self, event: object) -> None:  # type: ignore[override]
        super().resizeEvent(event)  # type: ignore[arg-type]
        fallback = (175, 180, 250, 250, 225)
        for tbl in getattr(self, "_tables", []):
            self._fit_comparison_table(tbl, fallback)


class OCRSetupConsole(QWidget):
    """Collapsible monospace terminal output panel showing live OCR setup progress."""

    def __init__(self, title: str = "Setup output", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("OCRSetupConsole")
        self.setMinimumWidth(0)
        self._expanded = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(6)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(6)

        self.toggle_button = PushButton(f"Show {title.lower()}", self)
        self.toggle_button.setIcon(load_qta_icon("mdi6.console"))
        self.toggle_button.clicked.connect(self.toggle_expanded)
        header.addWidget(self.toggle_button)

        self._line_count_label = CaptionLabel("0 lines", self)
        header.addWidget(self._line_count_label)
        header.addStretch(1)

        self.copy_button = ToolButton(load_qta_icon("mdi6.content-copy"), self)
        self.copy_button.setFixedSize(28, 28)
        self.copy_button.setToolTip("Copy console output")
        self.copy_button.clicked.connect(self.copy_output)
        self.copy_button.hide()
        header.addWidget(self.copy_button)

        self.clear_button = ToolButton(load_qta_icon("mdi6.broom"), self)
        self.clear_button.setFixedSize(28, 28)
        self.clear_button.setToolTip("Clear console output")
        self.clear_button.clicked.connect(self.clear)
        self.clear_button.hide()
        header.addWidget(self.clear_button)
        layout.addLayout(header)

        self.output = QPlainTextEdit(self)
        self.output.setObjectName("OCRSetupConsoleOutput")
        self.output.setReadOnly(True)
        self.output.setMinimumWidth(0)
        self.output.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.output.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.output.setMaximumBlockCount(400)
        self.output.setMinimumHeight(130)
        self.output.setMaximumHeight(200)
        font = QFont("Consolas" if sys.platform == "win32" else "Monospace")
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setPointSize(9)
        self.output.setFont(font)
        attach_wheel_scroller(self.output)
        self.output.hide()
        layout.addWidget(self.output)

        self._title = title
        self._apply_theme()

    def _apply_theme(self) -> None:
        if isDarkTheme():
            bg, fg, border = "#121318", "#e2e6f0", "rgba(255, 255, 255, 32)"
        else:
            bg, fg, border = "#1c1f26", "#e6eaf2", "rgba(0, 0, 0, 42)"
        self.output.setStyleSheet(
            f"QPlainTextEdit#OCRSetupConsoleOutput {{ "
            f"background-color: {bg}; color: {fg}; "
            f"border: 1px solid {border}; border-radius: 8px; padding: 6px; }}"
        )

    def changeEvent(self, event: QEvent) -> None:  # type: ignore[override]
        super().changeEvent(event)
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.StyleChange):
            if hasattr(self, "output"):
                self._apply_theme()

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = bool(expanded)
        self.output.setVisible(self._expanded)
        self.copy_button.setVisible(self._expanded)
        self.clear_button.setVisible(self._expanded)
        self.toggle_button.setText(
            f"Hide {self._title.lower()}" if self._expanded else f"Show {self._title.lower()}"
        )

    def toggle_expanded(self) -> None:
        self.set_expanded(not self._expanded)

    def append_line(self, message: str, *, auto_expand: bool = True) -> None:
        """Append one timestamped line, auto-expanding and auto-scrolling to the bottom."""
        cleaned = str(message or "").strip()
        if not cleaned:
            return
        if auto_expand and not self._expanded:
            self.set_expanded(True)
        stamp = datetime.now().strftime("%H:%M:%S")
        for line in cleaned.splitlines():
            line_text = line.strip()
            if line_text:
                self.output.appendPlainText(f"[{stamp}] {line_text}")
        sb = self.output.verticalScrollBar()
        if sb is not None:
            sb.setValue(sb.maximum())
        count = self.output.blockCount() if self.output.toPlainText() else 0
        self._line_count_label.setText(f"{count} line{'s' if count != 1 else ''}")

    def copy_output(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self.output.toPlainText())

    def clear(self) -> None:
        self.output.clear()
        self._line_count_label.setText("0 lines")


def tesseract_setup_text() -> str:
    """Return manual setup instructions for the current desktop platform."""
    if sys.platform == "win32":
        install = (
            "Install Tesseract manually via winget:\n"
            "  winget install UB-Mannheim.TesseractOCR\n"
            "Or download the installer from:\n"
            "  https://github.com/UB-Mannheim/tesseract/wiki\n"
            "If it is not on PATH, browse to tesseract.exe below "
            "(usually C:\\Program Files\\Tesseract-OCR\\tesseract.exe)."
        )
    elif sys.platform == "darwin":
        install = (
            "Install Tesseract and language packs manually via Homebrew:\n"
            "  brew install tesseract tesseract-lang"
        )
    else:
        install = (
            "Install Tesseract and language packs manually using your package manager:\n"
            "• Debian / Ubuntu: sudo apt install tesseract-ocr tesseract-ocr-all\n"
            "• Fedora: sudo dnf install tesseract tesseract-langpack-eng\n"
            "• Arch: sudo pacman -S tesseract tesseract-data-eng"
        )
    return install + "\n\nRefresh OCR status after installing manually, or use Download language pack above for extra languages."
