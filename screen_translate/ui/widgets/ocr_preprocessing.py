"""Reusable Fluent UI card for per-engine OCR image preprocessing with live preview."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

from PIL import Image
from PyQt6.QtCore import QSize, Qt, pyqtSignal
from PyQt6.QtGui import QImage, QPixmap
from PyQt6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    CardWidget,
    CheckBox,
    ComboBox,
    PushButton,
    StrongBodyLabel,
    SwitchButton,
    ToolButton,
)

from screen_translate.core.ocr.preprocessing import (
    VALID_BACKGROUNDS,
    VALID_SCALES,
    OCRPreprocessingConfig,
    default_preprocessing_config,
    load_ocr_preprocessing_config,
    make_preprocessing_sample_image,
    preprocess_ocr_image,
    save_ocr_preprocessing_config,
)
from screen_translate.ui.widgets.icons import load_qta_icon


def _pil_to_pixmap(img: Image.Image, target_w: int = 196, target_h: int = 60) -> QPixmap:
    rgb = img.convert("RGB")
    data = rgb.tobytes("raw", "RGB")
    qimg = QImage(data, rgb.width, rgb.height, rgb.width * 3, QImage.Format.Format_RGB888).copy()
    pm = QPixmap.fromImage(qimg)
    return pm.scaled(
        target_w,
        target_h,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )


class OCRPreprocessingCard(CardWidget):
    """Per-engine Fluent preprocessing studio with readiness gate, presets, and live preview."""

    config_changed = pyqtSignal(object)

    def __init__(
        self,
        engine: str,
        settings: Any,
        *,
        on_changed: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.engine = engine
        self.settings = settings
        self._on_changed_cb = on_changed
        self._engine_ready: bool = True
        self._busy: bool = False
        self._loading: bool = False
        self._dark_sample: bool = True
        self._config: OCRPreprocessingConfig = load_ocr_preprocessing_config(settings, engine)

        self.setObjectName(f"OCRPreprocessingCard_{engine.replace(' ', '_')}")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 14)
        root.setSpacing(0)

        # Header row
        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        hdr.setSpacing(10)

        self.icon_btn = ToolButton(load_qta_icon("mdi6.auto-fix"), self)
        self.icon_btn.setFixedSize(28, 28)
        self.icon_btn.setIconSize(QSize(18, 18))
        self.icon_btn.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.icon_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        hdr.addWidget(self.icon_btn)

        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(1)
        self.title_lbl = StrongBodyLabel("Image Preprocessing", self)
        self.status_lbl = CaptionLabel("", self)
        self.status_lbl.setWordWrap(True)
        title_col.addWidget(self.title_lbl)
        title_col.addWidget(self.status_lbl)
        hdr.addLayout(title_col, 1)

        self.enable_switch = SwitchButton(self)
        self.enable_switch.setOnText("On")
        self.enable_switch.setOffText("Off")
        self.enable_switch.checkedChanged.connect(self._on_master_toggled)
        hdr.addWidget(self.enable_switch)
        root.addLayout(hdr)

        # Collapsible body
        self.body_widget = QWidget(self)
        self.body_widget.setStyleSheet("background: transparent;")
        body = QVBoxLayout(self.body_widget)
        body.setContentsMargins(0, 12, 0, 2)
        body.setSpacing(12)

        divider = QFrame(self.body_widget)
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setStyleSheet("color: rgba(128, 128, 128, 0.25);")
        body.addWidget(divider)

        # Quick presets row
        preset_row = QHBoxLayout()
        preset_row.setContentsMargins(0, 0, 0, 0)
        preset_row.setSpacing(6)
        preset_lbl = CaptionLabel("Quick presets:", self.body_widget)
        preset_row.addWidget(preset_lbl)

        self.preset_balanced_btn = PushButton("Balanced", self.body_widget)
        self.preset_balanced_btn.setToolTip("Grayscale + autocontrast and text sharpening at 1.0x")
        self.preset_balanced_btn.clicked.connect(
            lambda: self._apply_preset(
                OCRPreprocessingConfig(
                    enabled=True, grayscale=True, sharpen=True, binarize=False,
                    contour_crop=False, scale=1.0, background_mode="Auto-Detect",
                    save_debug=self._config.save_debug,
                )
            )
        )
        preset_row.addWidget(self.preset_balanced_btn)

        self.preset_small_btn = PushButton("Small / Game Text", self.body_widget)
        self.preset_small_btn.setToolTip("2.0x Lanczos upscale with grayscale and sharpening for small UI fonts")
        self.preset_small_btn.clicked.connect(
            lambda: self._apply_preset(
                OCRPreprocessingConfig(
                    enabled=True, grayscale=True, sharpen=True, binarize=False,
                    contour_crop=False, scale=2.0, background_mode="Auto-Detect",
                    save_debug=self._config.save_debug,
                )
            )
        )
        preset_row.addWidget(self.preset_small_btn)

        self.preset_dark_btn = PushButton("High Contrast / Dark UI", self.body_widget)
        self.preset_dark_btn.setToolTip("Otsu black-on-white binarization tuned for dark backgrounds and HUDs")
        self.preset_dark_btn.clicked.connect(
            lambda: self._apply_preset(
                OCRPreprocessingConfig(
                    enabled=True, grayscale=True, sharpen=False, binarize=True,
                    contour_crop=False, scale=1.5, background_mode="Dark",
                    save_debug=self._config.save_debug,
                )
            )
        )
        preset_row.addWidget(self.preset_dark_btn)
        preset_row.addStretch(1)

        self.reset_btn = ToolButton(load_qta_icon("mdi6.restore"), self.body_widget)
        self.reset_btn.setFixedSize(28, 28)
        self.reset_btn.setToolTip(f"Reset {engine} preprocessing to defaults")
        self.reset_btn.clicked.connect(self.reset_to_defaults)
        preset_row.addWidget(self.reset_btn)
        body.addLayout(preset_row)

        # 2-column controls grid
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)

        self.grayscale_chk = CheckBox("Grayscale + autocontrast", self.body_widget)
        self.grayscale_chk.setToolTip("Convert capture to grayscale and stretch contrast for cleaner text edges.")
        self.grayscale_chk.stateChanged.connect(self._on_control_changed)
        grid.addWidget(self.grayscale_chk, 0, 0)

        self.sharpen_chk = CheckBox("Sharpen text", self.body_widget)
        self.sharpen_chk.setToolTip("Apply mild sharpening to clarify soft or anti-aliased screen text.")
        self.sharpen_chk.stateChanged.connect(self._on_control_changed)
        grid.addWidget(self.sharpen_chk, 1, 0)

        self.binarize_chk = CheckBox("Binarize (Otsu threshold)", self.body_widget)
        self.binarize_chk.setToolTip("Convert image to crisp black-on-white text using automatic Otsu thresholding.")
        self.binarize_chk.stateChanged.connect(self._on_control_changed)
        grid.addWidget(self.binarize_chk, 2, 0)

        self.contour_chk = CheckBox("Contour text isolation", self.body_widget)
        self.contour_chk.setToolTip("Detect text regions via Otsu + dilation contours before OCR.")
        self.contour_chk.stateChanged.connect(self._on_control_changed)
        grid.addWidget(self.contour_chk, 3, 0)

        scale_row = QHBoxLayout()
        scale_row.setContentsMargins(0, 0, 0, 0)
        scale_row.setSpacing(8)
        scale_lbl = CaptionLabel("Upscale:", self.body_widget)
        self.scale_combo = ComboBox(self.body_widget)
        for s in VALID_SCALES:
            self.scale_combo.addItem(f"{s:g}x (Original)" if s == 1.0 else f"{s:g}x", userData=s)
        self.scale_combo.currentIndexChanged.connect(self._on_control_changed)
        scale_row.addWidget(scale_lbl)
        scale_row.addWidget(self.scale_combo, 1)
        grid.addLayout(scale_row, 0, 1)

        bg_row = QHBoxLayout()
        bg_row.setContentsMargins(0, 0, 0, 0)
        bg_row.setSpacing(8)
        bg_lbl = CaptionLabel("Background:", self.body_widget)
        self.bg_combo = ComboBox(self.body_widget)
        for bg in VALID_BACKGROUNDS:
            self.bg_combo.addItem(bg, userData=bg)
        self.bg_combo.currentIndexChanged.connect(self._on_control_changed)
        bg_row.addWidget(bg_lbl)
        bg_row.addWidget(self.bg_combo, 1)
        grid.addLayout(bg_row, 1, 1)

        self.save_debug_chk = CheckBox("Save preprocessed debug image", self.body_widget)
        self.save_debug_chk.setToolTip("Save the preprocessed image into your OCR Images folder for inspection.")
        self.save_debug_chk.stateChanged.connect(self._on_control_changed)
        grid.addWidget(self.save_debug_chk, 2, 1, 2, 1, Qt.AlignmentFlag.AlignTop)

        body.addLayout(grid)

        # Live Before -> After preview strip
        preview_box = QFrame(self.body_widget)
        preview_box.setObjectName("OCRPreprocessPreviewBox")
        preview_box.setStyleSheet(
            "QFrame#OCRPreprocessPreviewBox { border: 1px solid rgba(128, 128, 128, 0.25); "
            "border-radius: 8px; background: rgba(128, 128, 128, 0.06); }"
        )
        p_lay = QVBoxLayout(preview_box)
        p_lay.setContentsMargins(12, 8, 12, 10)
        p_lay.setSpacing(6)

        p_hdr = QHBoxLayout()
        p_hdr.setContentsMargins(0, 0, 0, 0)
        p_hdr.setSpacing(8)
        p_title = CaptionLabel("Live preview (Original → Preprocessed)", preview_box)
        p_hdr.addWidget(p_title, 1)

        self.sample_toggle_btn = PushButton("Dark sample", preview_box)
        self.sample_toggle_btn.setToolTip("Switch preview between a dark UI sample and a light UI sample")
        self.sample_toggle_btn.clicked.connect(self._toggle_sample_theme)
        p_hdr.addWidget(self.sample_toggle_btn)
        p_lay.addLayout(p_hdr)

        p_imgs = QHBoxLayout()
        p_imgs.setContentsMargins(0, 0, 0, 0)
        p_imgs.setSpacing(10)

        self.before_img_lbl = QLabel(preview_box)
        self.before_img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.before_img_lbl.setMinimumSize(160, 56)
        self.before_img_lbl.setStyleSheet("border-radius: 4px; background: transparent;")

        arrow_lbl = StrongBodyLabel("→", preview_box)
        arrow_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.after_img_lbl = QLabel(preview_box)
        self.after_img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.after_img_lbl.setMinimumSize(160, 56)
        self.after_img_lbl.setStyleSheet("border-radius: 4px; background: transparent;")

        p_imgs.addWidget(self.before_img_lbl, 1)
        p_imgs.addWidget(arrow_lbl)
        p_imgs.addWidget(self.after_img_lbl, 1)
        p_lay.addLayout(p_imgs)

        body.addWidget(preview_box)
        root.addWidget(self.body_widget)

        self._sync_ui_from_config()

    def config(self) -> OCRPreprocessingConfig:
        return self._config

    def set_engine_ready(self, ready: bool, *, busy: bool = False) -> None:
        """Gate preprocessing enablement behind whether this OCR engine is installed/ready."""
        self._engine_ready = bool(ready)
        self._busy = bool(busy)
        self._update_availability_state()

    def reload_from_settings(self) -> None:
        self._config = load_ocr_preprocessing_config(self.settings, self.engine)
        self._sync_ui_from_config()

    def reset_to_defaults(self) -> None:
        self._apply_preset(default_preprocessing_config(self.engine))

    def _apply_preset(self, cfg: OCRPreprocessingConfig) -> None:
        self._config = cfg.normalized()
        self._sync_ui_from_config()
        self._persist()

    def _toggle_sample_theme(self) -> None:
        self._dark_sample = not self._dark_sample
        self.sample_toggle_btn.setText("Dark sample" if self._dark_sample else "Light sample")
        self._refresh_preview()

    def _sync_ui_from_config(self) -> None:
        self._loading = True
        try:
            self.enable_switch.setChecked(self._config.enabled)
            self.grayscale_chk.setChecked(self._config.grayscale)
            self.sharpen_chk.setChecked(self._config.sharpen)
            self.binarize_chk.setChecked(self._config.binarize)
            self.contour_chk.setChecked(self._config.contour_crop)
            self.save_debug_chk.setChecked(self._config.save_debug)

            s_idx = self.scale_combo.findData(self._config.scale)
            self.scale_combo.setCurrentIndex(max(0, s_idx))
            b_idx = self.bg_combo.findData(self._config.background_mode)
            self.bg_combo.setCurrentIndex(max(0, b_idx))
        finally:
            self._loading = False
        self._update_availability_state()
        self._refresh_preview()

    def _update_availability_state(self) -> None:
        can_toggle = self._engine_ready and not self._busy
        self.enable_switch.setEnabled(can_toggle)
        if not self._engine_ready:
            tip = f"Install or configure {self.engine} first to enable image preprocessing."
            self.enable_switch.setToolTip(tip)
            self.status_lbl.setText(f"Unavailable · Install or configure {self.engine} first")
            self.body_widget.setVisible(False)
            return

        self.enable_switch.setToolTip(f"Toggle image preprocessing for {self.engine}")
        is_on = self._config.enabled
        self.body_widget.setVisible(is_on)
        self.body_widget.setEnabled(not self._busy)
        if is_on:
            self.status_lbl.setText(f"Active · {self._config.summary_text()}")
        else:
            self.status_lbl.setText(f"Off · Sending original capture directly to {self.engine}")

    def _on_master_toggled(self, checked: bool) -> None:
        if self._loading:
            return
        self._config = replace(self._config, enabled=bool(checked)).normalized()
        self._update_availability_state()
        self._refresh_preview()
        self._persist()

    def _on_control_changed(self, *_args: object) -> None:
        if self._loading:
            return
        scale = float(self.scale_combo.currentData() or 1.0)
        bg = str(self.bg_combo.currentData() or "Auto-Detect")
        self._config = OCRPreprocessingConfig(
            enabled=self.enable_switch.isChecked(),
            grayscale=self.grayscale_chk.isChecked(),
            sharpen=self.sharpen_chk.isChecked(),
            binarize=self.binarize_chk.isChecked(),
            contour_crop=self.contour_chk.isChecked(),
            scale=scale,
            background_mode=bg,
            save_debug=self.save_debug_chk.isChecked(),
        ).normalized()
        self._update_availability_state()
        self._refresh_preview()
        self._persist()

    def _refresh_preview(self) -> None:
        sample = make_preprocessing_sample_image(dark_sample=self._dark_sample)
        processed = preprocess_ocr_image(
            sample,
            replace(self._config, enabled=True),
            engine=self.engine,
            allow_contour_crop=False,
            save_debug=False,
        ).image
        self.before_img_lbl.setPixmap(_pil_to_pixmap(sample))
        self.after_img_lbl.setPixmap(_pil_to_pixmap(processed))

    def _persist(self) -> None:
        save_ocr_preprocessing_config(self.settings, self.engine, self._config)
        self.config_changed.emit(self._config)
        if self._on_changed_cb is not None:
            self._on_changed_cb()
