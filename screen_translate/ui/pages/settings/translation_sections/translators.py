"""translators library settings section."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from PyQt6.QtWidgets import QFormLayout, QHBoxLayout, QLabel, QVBoxLayout, QWidget
from qfluentwidgets import CheckBox, ComboBox, DoubleSpinBox, LineEdit, PushButton, SpinBox

from screen_translate.core.translation.translators_backend import (
    TRANSLATORS_HTTP_CLIENTS,
    TRANSLATORS_PROVIDER_SCHEMAS,
    configure_translators_region,
)
from screen_translate.ui.pages.settings.common import Debouncer

from .shared import build_translators_region_combo, refresh_translation_runtime

if TYPE_CHECKING:
    from screen_translate.ui.pages.settings_page import SettingsPage


_PROVIDER_BADGES: dict[str, str] = {
    "google": "CN host / custom URL",
    "bing": "CN host",
    "yandex": "custom URL",
    "lingvanex": "B2C / B2B mode",
    "myMemory": "web / api mode",
    "alibaba": "domain",
    "baidu": "domain",
    "youdao": "domain",
    "caiyun": "domain",
    "elia": "domain",
    "cloudTranslation": "domain",
    "sysTran": "domain",
    "volcEngine": "domain",
}


def _discover_provider_names(region: str) -> list[str]:
    """Return known translators-library providers with specialized providers listed first."""
    special = list(TRANSLATORS_PROVIDER_SCHEMAS.keys())
    others: list[str] = []
    try:
        configure_translators_region(region)
        import translators as ts

        for name in getattr(ts, "translators_pool", ()):
            s = str(name).strip()
            if s and s not in TRANSLATORS_PROVIDER_SCHEMAS:
                others.append(s)
    except Exception:
        pass
    return [*special, *sorted(others)]


def build_translators_section(dialog: SettingsPage) -> QWidget:
    """Build the translators-library global and per-provider settings section."""
    page = QWidget()
    layout = QVBoxLayout(page)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(12)

    grp_translators, fl_translators = dialog._group_form("translators Library (Global)")
    lbl_translators = QLabel(
        "Settings here apply to all web-backed providers from the third-party translators library "
        "unless overridden per provider below."
    )
    lbl_translators.setWordWrap(True)
    fl_translators.addRow(lbl_translators)

    dialog._cb_translators_region = build_translators_region_combo(dialog)
    fl_translators.addRow("Region mode:", dialog._cb_translators_region)

    dialog._cb_translators_http_client = ComboBox()
    dialog._cb_translators_http_client.setObjectName("translators_http_client")
    dialog._cb_translators_http_client.addItem("Default (auto)", userData="")
    for client in TRANSLATORS_HTTP_CLIENTS:
        dialog._cb_translators_http_client.addItem(client, userData=client)
    saved_client = str(dialog.s.get("translators_http_client", "") or "").strip()
    cidx = dialog._cb_translators_http_client.findData(saved_client)
    dialog._cb_translators_http_client.setCurrentIndex(max(0, cidx))

    def _on_http_client_changed(_idx: int) -> None:
        val = str(dialog._cb_translators_http_client.currentData() or "")
        if dialog.s.get("translators_http_client") != val:
            dialog.s.set("translators_http_client", val)
            refresh_translation_runtime(dialog)

    dialog._cb_translators_http_client.currentIndexChanged.connect(_on_http_client_changed)
    fl_translators.addRow("HTTP client:", dialog._cb_translators_http_client)

    pending_globals: dict[str, object] = {}

    def _flush_global_spins() -> None:
        if not pending_globals:
            return
        changed = False
        for key, value in list(pending_globals.items()):
            if dialog.s.get(key) != value:
                dialog.s.set(key, value)
                changed = True
        pending_globals.clear()
        if changed:
            refresh_translation_runtime(dialog)

    global_debouncer = Debouncer(page, 250, _flush_global_spins)

    def _queue_global(key: str, value: object) -> None:
        pending_globals[key] = value
        global_debouncer.trigger()

    dialog._sp_translators_timeout = DoubleSpinBox()
    dialog._sp_translators_timeout.setObjectName("translators_timeout")
    dialog._sp_translators_timeout.setRange(0.0, 300.0)
    dialog._sp_translators_timeout.setDecimals(1)
    dialog._sp_translators_timeout.setSingleStep(1.0)
    dialog._sp_translators_timeout.setSpecialValueText("Default")
    dialog._sp_translators_timeout.setValue(float(dialog.s.get("translators_timeout", 0.0) or 0.0))
    dialog._sp_translators_timeout.valueChanged.connect(lambda v: _queue_global("translators_timeout", float(v)))
    dialog._sp_translators_timeout.editingFinished.connect(global_debouncer.flush)
    fl_translators.addRow("Request timeout (s):", dialog._sp_translators_timeout)

    dialog._sp_translators_sleep = DoubleSpinBox()
    dialog._sp_translators_sleep.setObjectName("translators_sleep_seconds")
    dialog._sp_translators_sleep.setRange(0.0, 30.0)
    dialog._sp_translators_sleep.setDecimals(1)
    dialog._sp_translators_sleep.setSingleStep(0.5)
    dialog._sp_translators_sleep.setValue(float(dialog.s.get("translators_sleep_seconds", 0.0) or 0.0))
    dialog._sp_translators_sleep.valueChanged.connect(lambda v: _queue_global("translators_sleep_seconds", float(v)))
    dialog._sp_translators_sleep.editingFinished.connect(global_debouncer.flush)
    fl_translators.addRow("Delay between requests (s):", dialog._sp_translators_sleep)

    def _save_global(key: str, value: object) -> None:
        if dialog.s.get(key) != value:
            dialog.s.set(key, value)
            refresh_translation_runtime(dialog)

    dialog._chk_translators_preaccel = CheckBox("Use pre-acceleration before requests")
    dialog._chk_translators_preaccel.setObjectName("translators_if_use_preacceleration")
    dialog._chk_translators_preaccel.setChecked(bool(dialog.s.get("translators_if_use_preacceleration", False)))
    dialog._chk_translators_preaccel.toggled.connect(
        lambda checked: _save_global("translators_if_use_preacceleration", bool(checked))
    )
    fl_translators.addRow("", dialog._chk_translators_preaccel)

    dialog._chk_translators_ignore_limit = CheckBox("Ignore query length limit")
    dialog._chk_translators_ignore_limit.setObjectName("translators_if_ignore_limit_of_length")
    dialog._chk_translators_ignore_limit.setChecked(
        bool(dialog.s.get("translators_if_ignore_limit_of_length", False))
    )
    dialog._chk_translators_ignore_limit.toggled.connect(
        lambda checked: _save_global("translators_if_ignore_limit_of_length", bool(checked))
    )
    fl_translators.addRow("", dialog._chk_translators_ignore_limit)

    dialog._sp_translators_limit = SpinBox()
    dialog._sp_translators_limit.setObjectName("translators_limit_of_length")
    dialog._sp_translators_limit.setRange(100, 200000)
    dialog._sp_translators_limit.setSingleStep(1000)
    dialog._sp_translators_limit.setValue(int(dialog.s.get("translators_limit_of_length", 20000) or 20000))
    dialog._sp_translators_limit.valueChanged.connect(lambda v: _queue_global("translators_limit_of_length", int(v)))
    dialog._sp_translators_limit.editingFinished.connect(global_debouncer.flush)
    fl_translators.addRow("Max query length (chars):", dialog._sp_translators_limit)

    dialog._sp_translators_freq = SpinBox()
    dialog._sp_translators_freq.setObjectName("translators_update_session_after_freq")
    dialog._sp_translators_freq.setRange(1, 100000)
    dialog._sp_translators_freq.setSingleStep(100)
    dialog._sp_translators_freq.setValue(int(dialog.s.get("translators_update_session_after_freq", 1000) or 1000))
    dialog._sp_translators_freq.valueChanged.connect(
        lambda v: _queue_global("translators_update_session_after_freq", int(v))
    )
    dialog._sp_translators_freq.editingFinished.connect(global_debouncer.flush)
    fl_translators.addRow("Refresh session every (requests):", dialog._sp_translators_freq)

    dialog._sp_translators_secs = SpinBox()
    dialog._sp_translators_secs.setObjectName("translators_update_session_after_seconds")
    dialog._sp_translators_secs.setRange(10, 86400)
    dialog._sp_translators_secs.setSingleStep(60)
    dialog._sp_translators_secs.setValue(int(dialog.s.get("translators_update_session_after_seconds", 1500) or 1500))
    dialog._sp_translators_secs.valueChanged.connect(
        lambda v: _queue_global("translators_update_session_after_seconds", int(v))
    )
    dialog._sp_translators_secs.editingFinished.connect(global_debouncer.flush)
    fl_translators.addRow("Refresh session every (seconds):", dialog._sp_translators_secs)
    layout.addWidget(grp_translators)

    # Per-Provider customizable options
    grp_provider, fl_provider = dialog._group_form("Per-Provider Options")
    lbl_provider_hint = QLabel(
        "Customize provider-specific settings (CN mirrors, custom host URLs, domain/professional fields, "
        "API modes) or override the global HTTP client / timeout for a single provider."
    )
    lbl_provider_hint.setWordWrap(True)
    fl_provider.addRow(lbl_provider_hint)

    dialog._cb_translators_provider = ComboBox()
    dialog._cb_translators_provider.setObjectName("translators_provider_combo")
    for prov in _discover_provider_names(str(dialog.s.get("translators_region", "EN"))):
        badge = _PROVIDER_BADGES.get(prov)
        label = f"{prov} ({badge})" if badge else prov
        dialog._cb_translators_provider.addItem(label, userData=prov)
    fl_provider.addRow("Provider:", dialog._cb_translators_provider)

    fields_host = QWidget(grp_provider)
    fields_form = QFormLayout(fields_host)
    fields_form.setContentsMargins(0, 4, 0, 0)
    fl_provider.addRow(fields_host)

    state: dict[str, Any] = {"loading": False}

    def _all_provider_options() -> dict[str, dict[str, Any]]:
        raw = dialog.s.get("translators_provider_options", {})
        if not isinstance(raw, dict):
            return {}
        return {str(k): dict(v) for k, v in raw.items() if isinstance(v, dict)}

    def _save_provider_key(provider: str, key: str, value: object) -> None:
        if state["loading"] or not provider:
            return
        all_opts = _all_provider_options()
        cur = dict(all_opts.get(provider, {}))
        remove_key = False
        if key == "timeout":
            try:
                remove_key = float(value) <= 0.0  # type: ignore[arg-type]
            except (TypeError, ValueError):
                remove_key = True
        if remove_key:
            if key not in cur:
                return
            cur.pop(key, None)
        else:
            if cur.get(key) == value:
                return
            cur[key] = value
        if cur:
            all_opts[provider] = cur
        else:
            all_opts.pop(provider, None)
        dialog.s.set("translators_provider_options", all_opts)
        refresh_translation_runtime(dialog)

    def _clear_form_layout(form: QFormLayout) -> None:
        while form.rowCount() > 0:
            form.removeRow(0)

    def _rebuild_provider_fields() -> None:
        provider = str(dialog._cb_translators_provider.currentData() or "").strip()
        _clear_form_layout(fields_form)
        if not provider:
            return
        saved = _all_provider_options().get(provider, {})
        state["loading"] = True
        try:
            cb_client = ComboBox(fields_host)
            cb_client.setObjectName(f"translators_prov_{provider}_http_client")
            cb_client.addItem("Inherit global", userData="")
            for client in TRANSLATORS_HTTP_CLIENTS:
                cb_client.addItem(client, userData=client)
            cur_client = str(saved.get("http_client", "") or "")
            cb_client.setCurrentIndex(max(0, cb_client.findData(cur_client)))
            cb_client.currentIndexChanged.connect(
                lambda _i, p=provider, w=cb_client: _save_provider_key(
                    p, "http_client", str(w.currentData() or "")
                )
            )
            fields_form.addRow("HTTP client override:", cb_client)

            timeout_row = QWidget(fields_host)
            timeout_layout = QHBoxLayout(timeout_row)
            timeout_layout.setContentsMargins(0, 0, 0, 0)
            timeout_layout.setSpacing(6)
            sp_timeout = DoubleSpinBox(timeout_row)
            sp_timeout.setObjectName(f"translators_prov_{provider}_timeout")
            sp_timeout.setRange(0.0, 300.0)
            sp_timeout.setDecimals(1)
            sp_timeout.setSingleStep(1.0)
            sp_timeout.setSpecialValueText("Inherit global")
            cur_timeout = float(saved.get("timeout", 0.0) or 0.0)
            sp_timeout.setValue(cur_timeout)
            btn_timeout_reset = PushButton("Use global", timeout_row)
            btn_timeout_reset.setObjectName(f"translators_prov_{provider}_timeout_reset")
            btn_timeout_reset.setEnabled(cur_timeout > 0.0)

            def _flush_timeout(p: str = provider, w: DoubleSpinBox = sp_timeout) -> None:
                _save_provider_key(p, "timeout", float(w.value()))

            timeout_debouncer = Debouncer(sp_timeout, 250, _flush_timeout)

            def _on_timeout_val_changed(
                val: float,
                btn: PushButton = btn_timeout_reset,
                deb: Debouncer = timeout_debouncer,
            ) -> None:
                btn.setEnabled(float(val) > 0.0)
                if not state["loading"]:
                    deb.trigger()

            def _reset_timeout(
                _checked: bool = False,
                p: str = provider,
                w: DoubleSpinBox = sp_timeout,
                btn: PushButton = btn_timeout_reset,
                deb: Debouncer = timeout_debouncer,
            ) -> None:
                deb.cancel()
                w.blockSignals(True)
                w.setValue(0.0)
                w.blockSignals(False)
                btn.setEnabled(False)
                _save_provider_key(p, "timeout", 0.0)

            sp_timeout.valueChanged.connect(_on_timeout_val_changed)
            sp_timeout.editingFinished.connect(timeout_debouncer.flush)
            btn_timeout_reset.clicked.connect(_reset_timeout)
            timeout_layout.addWidget(sp_timeout, 1)
            timeout_layout.addWidget(btn_timeout_reset)
            fields_form.addRow("Timeout override (s):", timeout_row)

            for field in TRANSLATORS_PROVIDER_SCHEMAS.get(provider, []):
                fkey = str(field["key"])
                ftype = str(field["type"])
                flabel = str(field["label"])
                default = field.get("default")
                val = saved.get(fkey, default)
                if ftype == "bool":
                    chk = CheckBox(flabel, fields_host)
                    chk.setObjectName(f"translators_prov_{provider}_{fkey}")
                    chk.setChecked(bool(val))
                    chk.toggled.connect(
                        lambda checked, p=provider, k=fkey: _save_provider_key(p, k, bool(checked))
                    )
                    fields_form.addRow("", chk)
                elif ftype == "choice":
                    cb = ComboBox(fields_host)
                    cb.setObjectName(f"translators_prov_{provider}_{fkey}")
                    for ch in field.get("choices", ()):
                        ch_str = str(ch)
                        cb.addItem("Default" if not ch_str else ch_str, userData=ch_str)
                    cb.setCurrentIndex(max(0, cb.findData(str(val or ""))))
                    cb.currentIndexChanged.connect(
                        lambda _i, p=provider, k=fkey, w=cb: _save_provider_key(
                            p, k, str(w.currentData() or "")
                        )
                    )
                    fields_form.addRow(flabel, cb)
                else:
                    ed = LineEdit(fields_host)
                    ed.setObjectName(f"translators_prov_{provider}_{fkey}")
                    ed.setPlaceholderText(str(field.get("placeholder", "")))
                    ed.setText(str(val or ""))
                    ed.editingFinished.connect(
                        lambda p=provider, k=fkey, w=ed: _save_provider_key(p, k, w.text().strip())
                    )
                    fields_form.addRow(flabel, ed)

            btn_reset = PushButton("Reset provider to defaults", fields_host)

            def _reset_current(_checked: bool = False, p: str = provider) -> None:
                all_opts = _all_provider_options()
                if p in all_opts:
                    all_opts.pop(p, None)
                    dialog.s.set("translators_provider_options", all_opts)
                    refresh_translation_runtime(dialog)
                _rebuild_provider_fields()

            btn_reset.clicked.connect(_reset_current)
            fields_form.addRow("", btn_reset)
        finally:
            state["loading"] = False

    dialog._cb_translators_provider.currentIndexChanged.connect(lambda _i: _rebuild_provider_fields())
    _rebuild_provider_fields()
    layout.addWidget(grp_provider)
    layout.addStretch()
    return page
