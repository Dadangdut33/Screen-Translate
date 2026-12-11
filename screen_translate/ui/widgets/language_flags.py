"""Crisp vector-rendered language flag icons for cross-platform dropdowns."""

from __future__ import annotations

from functools import lru_cache

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap

_LANG_TO_COUNTRY: dict[str, str] = {
    "auto": "AUTO",
    "af": "ZA",
    "am": "ET",
    "ar": "SA",
    "as": "IN",
    "az": "AZ",
    "ba": "RU",
    "be": "BY",
    "bg": "BG",
    "bn": "BD",
    "bs": "BA",
    "ca": "ES",
    "ceb": "PH",
    "chi_sim": "CN",
    "chi_tra": "TW",
    "cs": "CZ",
    "cy": "GB",
    "da": "DK",
    "de": "DE",
    "deu": "DE",
    "el": "GR",
    "en": "US",
    "eng": "US",
    "eo": "EO",
    "es": "ES",
    "spa": "ES",
    "et": "EE",
    "eu": "ES",
    "fa": "IR",
    "fi": "FI",
    "fil": "PH",
    "tl": "PH",
    "fr": "FR",
    "fra": "FR",
    "ga": "IE",
    "gl": "ES",
    "gu": "IN",
    "ha": "NG",
    "he": "IL",
    "iw": "IL",
    "hi": "IN",
    "hr": "HR",
    "ht": "HT",
    "hu": "HU",
    "hy": "AM",
    "id": "ID",
    "ind": "ID",
    "ig": "NG",
    "is": "IS",
    "it": "IT",
    "ita": "IT",
    "ja": "JP",
    "jpn": "JP",
    "jpn_vert": "JP",
    "jv": "ID",
    "jw": "ID",
    "ka": "GE",
    "kk": "KZ",
    "km": "KH",
    "kn": "IN",
    "ko": "KR",
    "kor": "KR",
    "ku": "IQ",
    "ky": "KG",
    "la": "VA",
    "lo": "LA",
    "lt": "LT",
    "lv": "LV",
    "mg": "MG",
    "mi": "NZ",
    "mk": "MK",
    "ml": "IN",
    "mn": "MN",
    "mr": "IN",
    "ms": "MY",
    "mt": "MT",
    "my": "MM",
    "ne": "NP",
    "nl": "NL",
    "no": "NO",
    "nb": "NO",
    "nn": "NO",
    "ny": "MW",
    "or": "IN",
    "pa": "IN",
    "pl": "PL",
    "ps": "AF",
    "pt": "PT",
    "pt-br": "BR",
    "pt-pt": "PT",
    "ro": "RO",
    "ru": "RU",
    "rus": "RU",
    "rw": "RW",
    "sd": "PK",
    "si": "LK",
    "sk": "SK",
    "sl": "SI",
    "sm": "WS",
    "sn": "ZW",
    "so": "SO",
    "sq": "AL",
    "sr": "RS",
    "st": "LS",
    "su": "ID",
    "sv": "SE",
    "sw": "KE",
    "ta": "IN",
    "te": "IN",
    "tg": "TJ",
    "th": "TH",
    "tha": "TH",
    "tk": "TM",
    "tr": "TR",
    "tt": "RU",
    "ug": "CN",
    "uk": "UA",
    "ur": "PK",
    "uz": "UZ",
    "vi": "VN",
    "vie": "VN",
    "xh": "ZA",
    "yi": "IL",
    "yo": "NG",
    "zh": "CN",
    "zh-cn": "CN",
    "zh-hans": "CN",
    "zh-sg": "SG",
    "zh-tw": "TW",
    "zh-hant": "TW",
    "zh-hk": "HK",
    "zu": "ZA",
}

_H_STRIPES: dict[str, tuple[str, ...]] = {
    "AM": ("#D90012", "#0033A0", "#F2A800"),
    "AR": ("#74ACDF", "#FFFFFF", "#74ACDF"),
    "AT": ("#ED2939", "#FFFFFF", "#ED2939"),
    "AZ": ("#00B5E2", "#EF3340", "#509E2F"),
    "BG": ("#FFFFFF", "#00966E", "#D62612"),
    "BO": ("#D52B1E", "#F9E300", "#007934"),
    "CO": ("#FCD116", "#FCD116", "#003893", "#CE1126"),
    "DE": ("#111111", "#DD0000", "#FFCE00"),
    "EE": ("#0072CE", "#111111", "#FFFFFF"),
    "EG": ("#CE1126", "#FFFFFF", "#111111"),
    "ES": ("#AA151B", "#F1BF00", "#F1BF00", "#AA151B"),
    "ET": ("#078930", "#FCDD09", "#DA121A"),
    "HU": ("#CE2939", "#FFFFFF", "#477050"),
    "ID": ("#CE1126", "#FFFFFF"),
    "IN": ("#FF9933", "#FFFFFF", "#138808"),
    "IR": ("#239F40", "#FFFFFF", "#DA0000"),
    "LA": ("#CE1126", "#002868", "#002868", "#CE1126"),
    "LT": ("#FDB913", "#006A44", "#C1272D"),
    "LV": ("#9E3039", "#9E3039", "#FFFFFF", "#9E3039", "#9E3039"),
    "NL": ("#AE1C28", "#FFFFFF", "#21468B"),
    "PL": ("#FFFFFF", "#DC143C"),
    "RU": ("#FFFFFF", "#0039A6", "#D52B1E"),
    "TH": ("#A51931", "#F4F5F8", "#2D2A4A", "#2D2A4A", "#F4F5F8", "#A51931"),
    "UA": ("#0057B7", "#FFD700"),
    "UZ": ("#1EB53A", "#FFFFFF", "#0099B5"),
}

_V_STRIPES: dict[str, tuple[str, ...]] = {
    "BE": ("#111111", "#FAE042", "#ED2939"),
    "FR": ("#0055A4", "#FFFFFF", "#EF4135"),
    "IE": ("#169B62", "#FFFFFF", "#FF883E"),
    "IT": ("#009246", "#FFFFFF", "#CE2B37"),
    "MX": ("#006847", "#FFFFFF", "#CE1126"),
    "NG": ("#008751", "#FFFFFF", "#008751"),
    "PE": ("#D91023", "#FFFFFF", "#D91023"),
    "RO": ("#002B7F", "#FCD116", "#CE1126"),
}

_NORDIC_COLORS: dict[str, tuple[str, str, str | None]] = {
    "DK": ("#C60C30", "#FFFFFF", None),
    "FI": ("#FFFFFF", "#003580", None),
    "IS": ("#02529C", "#FFFFFF", "#DC1E35"),
    "NO": ("#BA0C2F", "#FFFFFF", "#00205B"),
    "SE": ("#006AA7", "#FECC00", None),
}


def language_country_code(code: str) -> str:
    """Resolve a language tag such as ``zh-TW`` or ``en-GB`` to an ISO country code."""
    raw = str(code or "").strip().lower().replace("_", "-")
    if not raw or raw == "auto":
        return "AUTO"
    if raw in _LANG_TO_COUNTRY:
        return _LANG_TO_COUNTRY[raw]
    if "-" in raw:
        lang_part, region_part = raw.split("-", 1)
        if len(region_part) == 2 and region_part.isalpha():
            return region_part.upper()
        if lang_part in _LANG_TO_COUNTRY:
            return _LANG_TO_COUNTRY[lang_part]
    return _LANG_TO_COUNTRY.get(raw, raw[:2].upper() if raw[:2].isalpha() else "LG")


def _draw_auto_globe(p: QPainter, w: float, h: float) -> None:
    p.fillRect(QRectF(0, 0, w, h), QColor("#1F4E79"))
    cx, cy = w * 0.5, h * 0.5
    r = min(w, h) * 0.36
    pen = QPen(QColor("#E8F4FD"), 1.2)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(QPointF(cx, cy), r, r)
    p.drawEllipse(QPointF(cx, cy), r * 0.52, r)
    p.drawLine(QPointF(cx - r, cy), QPointF(cx + r, cy))
    p.drawLine(QPointF(cx, cy - r), QPointF(cx, cy + r))


def _draw_uk(p: QPainter, w: float, h: float) -> None:
    p.fillRect(QRectF(0, 0, w, h), QColor("#012169"))
    p.setPen(QPen(QColor("#FFFFFF"), 3.0))
    p.drawLine(QPointF(0, 0), QPointF(w, h))
    p.drawLine(QPointF(w, 0), QPointF(0, h))
    p.setPen(QPen(QColor("#C8102E"), 1.4))
    p.drawLine(QPointF(0, 0), QPointF(w, h))
    p.drawLine(QPointF(w, 0), QPointF(0, h))
    p.setPen(Qt.PenStyle.NoPen)
    p.fillRect(QRectF(0, h * 0.35, w, h * 0.30), QColor("#FFFFFF"))
    p.fillRect(QRectF(w * 0.40, 0, w * 0.20, h), QColor("#FFFFFF"))
    p.fillRect(QRectF(0, h * 0.41, w, h * 0.18), QColor("#C8102E"))
    p.fillRect(QRectF(w * 0.44, 0, w * 0.12, h), QColor("#C8102E"))


def _draw_us(p: QPainter, w: float, h: float) -> None:
    stripe_h = h / 7.0
    for idx in range(7):
        col = "#B22234" if idx % 2 == 0 else "#FFFFFF"
        p.fillRect(QRectF(0, idx * stripe_h, w, stripe_h + 0.5), QColor(col))
    p.fillRect(QRectF(0, 0, w * 0.44, h * 0.57), QColor("#3C3B6E"))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#FFFFFF"))
    for r in range(3):
        for c in range(3):
            p.drawEllipse(QPointF(w * (0.09 + c * 0.125), h * (0.14 + r * 0.14)), 0.75, 0.75)


def _draw_jp(p: QPainter, w: float, h: float) -> None:
    p.fillRect(QRectF(0, 0, w, h), QColor("#FFFFFF"))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#BC002D"))
    p.drawEllipse(QPointF(w * 0.5, h * 0.5), h * 0.29, h * 0.29)


def _draw_cn(p: QPainter, w: float, h: float) -> None:
    p.fillRect(QRectF(0, 0, w, h), QColor("#DE2910"))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#FFDE00"))
    p.drawEllipse(QPointF(w * 0.23, h * 0.30), 2.0, 2.0)
    for sx, sy in ((0.37, 0.16), (0.42, 0.27), (0.41, 0.39), (0.35, 0.48)):
        p.drawEllipse(QPointF(w * sx, h * sy), 0.75, 0.75)


def _draw_tw(p: QPainter, w: float, h: float) -> None:
    p.fillRect(QRectF(0, 0, w, h), QColor("#FE0000"))
    p.fillRect(QRectF(0, 0, w * 0.50, h * 0.52), QColor("#000095"))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#FFFFFF"))
    p.drawEllipse(QPointF(w * 0.25, h * 0.26), 2.1, 2.1)


def _draw_kr(p: QPainter, w: float, h: float) -> None:
    p.fillRect(QRectF(0, 0, w, h), QColor("#FFFFFF"))
    cx, cy = w * 0.5, h * 0.5
    r = h * 0.24
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#CD2E3A"))
    p.drawPie(QRectF(cx - r, cy - r, r * 2, r * 2), 0, 180 * 16)
    p.setBrush(QColor("#0047A0"))
    p.drawPie(QRectF(cx - r, cy - r, r * 2, r * 2), 180 * 16, 180 * 16)
    p.setPen(QPen(QColor("#111111"), 1.0))
    for lx, ly in ((0.18, 0.24), (0.82, 0.24), (0.18, 0.76), (0.82, 0.76)):
        p.drawLine(QPointF(w * lx - 1.5, h * ly), QPointF(w * lx + 1.5, h * ly))


def _draw_flag_pixmap(country: str) -> QPixmap:
    w, h = 20.0, 14.0
    scale = 2
    pm = QPixmap(int(w * scale), int(h * scale))
    pm.setDevicePixelRatio(float(scale))
    pm.fill(Qt.GlobalColor.transparent)

    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    clip = QPainterPath()
    clip.addRoundedRect(QRectF(0.25, 0.25, w - 0.5, h - 0.5), 2.4, 2.4)
    p.setClipPath(clip)

    if country == "AUTO":
        _draw_auto_globe(p, w, h)
    elif country in ("GB", "UK"):
        _draw_uk(p, w, h)
    elif country == "US":
        _draw_us(p, w, h)
    elif country == "JP":
        _draw_jp(p, w, h)
    elif country == "CN":
        _draw_cn(p, w, h)
    elif country == "TW":
        _draw_tw(p, w, h)
    elif country == "KR":
        _draw_kr(p, w, h)
    elif country == "BR":
        p.fillRect(QRectF(0, 0, w, h), QColor("#009B3A"))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#FEDF00"))
        diamond = QPainterPath()
        diamond.moveTo(w * 0.5, h * 0.14)
        diamond.lineTo(w * 0.86, h * 0.5)
        diamond.lineTo(w * 0.5, h * 0.86)
        diamond.lineTo(w * 0.14, h * 0.5)
        diamond.closeSubpath()
        p.drawPath(diamond)
        p.setBrush(QColor("#002776"))
        p.drawEllipse(QPointF(w * 0.5, h * 0.5), 2.3, 2.3)
    elif country == "VN":
        p.fillRect(QRectF(0, 0, w, h), QColor("#DA251D"))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#FFFF00"))
        p.drawEllipse(QPointF(w * 0.5, h * 0.5), 2.7, 2.7)
    elif country == "TR":
        p.fillRect(QRectF(0, 0, w, h), QColor("#E30A17"))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(QPointF(w * 0.40, h * 0.5), 3.1, 3.1)
        p.setBrush(QColor("#E30A17"))
        p.drawEllipse(QPointF(w * 0.47, h * 0.5), 2.4, 2.4)
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(QPointF(w * 0.64, h * 0.5), 1.1, 1.1)
    elif country == "BD":
        p.fillRect(QRectF(0, 0, w, h), QColor("#006A4E"))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#F42A41"))
        p.drawEllipse(QPointF(w * 0.45, h * 0.5), 3.6, 3.6)
    elif country == "CA":
        p.fillRect(QRectF(0, 0, w * 0.26, h), QColor("#FF0000"))
        p.fillRect(QRectF(w * 0.26, 0, w * 0.48, h), QColor("#FFFFFF"))
        p.fillRect(QRectF(w * 0.74, 0, w * 0.26, h), QColor("#FF0000"))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#FF0000"))
        p.drawEllipse(QPointF(w * 0.5, h * 0.5), 2.4, 2.4)
    elif country == "CZ":
        p.fillRect(QRectF(0, 0, w, h * 0.5), QColor("#FFFFFF"))
        p.fillRect(QRectF(0, h * 0.5, w, h * 0.5), QColor("#D7141A"))
        tri = QPainterPath()
        tri.moveTo(0, 0)
        tri.lineTo(w * 0.48, h * 0.5)
        tri.lineTo(0, h)
        tri.closeSubpath()
        p.fillPath(tri, QColor("#11457E"))
    elif country == "GR":
        sh = h / 5.0
        for i in range(5):
            p.fillRect(QRectF(0, i * sh, w, sh + 0.4), QColor("#0D5EAF" if i % 2 == 0 else "#FFFFFF"))
        p.fillRect(QRectF(0, 0, w * 0.45, h * 0.58), QColor("#0D5EAF"))
        p.fillRect(QRectF(w * 0.18, 0, w * 0.09, h * 0.58), QColor("#FFFFFF"))
        p.fillRect(QRectF(0, h * 0.22, w * 0.45, h * 0.14), QColor("#FFFFFF"))
    elif country == "IL":
        p.fillRect(QRectF(0, 0, w, h), QColor("#FFFFFF"))
        p.fillRect(QRectF(0, h * 0.14, w, h * 0.16), QColor("#0038B8"))
        p.fillRect(QRectF(0, h * 0.70, w, h * 0.16), QColor("#0038B8"))
        p.setPen(QPen(QColor("#0038B8"), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(w * 0.5, h * 0.5), 2.1, 2.1)
    elif country == "SA":
        p.fillRect(QRectF(0, 0, w, h), QColor("#006C35"))
        p.fillRect(QRectF(w * 0.25, h * 0.44, w * 0.50, 1.4), QColor("#FFFFFF"))
        p.fillRect(QRectF(w * 0.28, h * 0.65, w * 0.44, 1.0), QColor("#FFFFFF"))
    elif country == "PH":
        p.fillRect(QRectF(0, 0, w, h * 0.5), QColor("#0038A8"))
        p.fillRect(QRectF(0, h * 0.5, w, h * 0.5), QColor("#CE1126"))
        tri = QPainterPath()
        tri.moveTo(0, 0)
        tri.lineTo(w * 0.44, h * 0.5)
        tri.lineTo(0, h)
        tri.closeSubpath()
        p.fillPath(tri, QColor("#FFFFFF"))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#FCD116"))
        p.drawEllipse(QPointF(w * 0.16, h * 0.5), 1.6, 1.6)
    elif country == "PK":
        p.fillRect(QRectF(0, 0, w * 0.26, h), QColor("#FFFFFF"))
        p.fillRect(QRectF(w * 0.26, 0, w * 0.74, h), QColor("#01411C"))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(QPointF(w * 0.62, h * 0.5), 2.8, 2.8)
        p.setBrush(QColor("#01411C"))
        p.drawEllipse(QPointF(w * 0.66, h * 0.44), 2.3, 2.3)
    elif country == "MY":
        sh = h / 6.0
        for i in range(6):
            p.fillRect(QRectF(0, i * sh, w, sh + 0.4), QColor("#CC0001" if i % 2 == 0 else "#FFFFFF"))
        p.fillRect(QRectF(0, 0, w * 0.48, h * 0.55), QColor("#010066"))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#FFCC00"))
        p.drawEllipse(QPointF(w * 0.22, h * 0.27), 2.1, 2.1)
    elif country == "HK":
        p.fillRect(QRectF(0, 0, w, h), QColor("#DE2910"))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(QPointF(w * 0.5, h * 0.5), 2.8, 2.8)
    elif country == "ZA":
        p.fillRect(QRectF(0, 0, w, h * 0.5), QColor("#DE3831"))
        p.fillRect(QRectF(0, h * 0.5, w, h * 0.5), QColor("#002395"))
        p.fillRect(QRectF(0, h * 0.36, w, h * 0.28), QColor("#007A4D"))
        tri = QPainterPath()
        tri.moveTo(0, 0)
        tri.lineTo(w * 0.42, h * 0.5)
        tri.lineTo(0, h)
        tri.closeSubpath()
        p.fillPath(tri, QColor("#111111"))
    elif country == "PT":
        p.fillRect(QRectF(0, 0, w * 0.38, h), QColor("#006600"))
        p.fillRect(QRectF(w * 0.38, 0, w * 0.62, h), QColor("#FF0000"))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#FFCC00"))
        p.drawEllipse(QPointF(w * 0.38, h * 0.5), 2.2, 2.2)
    elif country in _NORDIC_COLORS:
        bg, fg, inner = _NORDIC_COLORS[country]
        p.fillRect(QRectF(0, 0, w, h), QColor(bg))
        p.fillRect(QRectF(0, h * 0.37, w, h * 0.26), QColor(fg))
        p.fillRect(QRectF(w * 0.29, 0, w * 0.18, h), QColor(fg))
        if inner:
            p.fillRect(QRectF(0, h * 0.43, w, h * 0.14), QColor(inner))
            p.fillRect(QRectF(w * 0.33, 0, w * 0.10, h), QColor(inner))
    elif country in _H_STRIPES:
        colors = _H_STRIPES[country]
        sh = h / len(colors)
        for idx, col in enumerate(colors):
            p.fillRect(QRectF(0, idx * sh, w, sh + 0.5), QColor(col))
    elif country in _V_STRIPES:
        colors = _V_STRIPES[country]
        sw = w / len(colors)
        for idx, col in enumerate(colors):
            p.fillRect(QRectF(idx * sw, 0, sw + 0.5, h), QColor(col))
    else:
        p.fillRect(QRectF(0, 0, w, h), QColor("#2D3748"))
        p.setPen(QColor("#E2E8F0"))
        font = QFont()
        font.setPixelSize(8)
        font.setWeight(QFont.Weight.Bold)
        p.setFont(font)
        p.drawText(QRectF(0, 0, w, h), Qt.AlignmentFlag.AlignCenter, country[:2])

    p.setClipping(False)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor(128, 128, 128, 110), 0.7))
    p.drawRoundedRect(QRectF(0.35, 0.35, w - 0.7, h - 0.7), 2.4, 2.4)
    p.end()
    return pm


@lru_cache(maxsize=256)
def language_flag_icon(code: str) -> QIcon:
    """Return a crisp cached QIcon flag for *code* (or globe icon for ``auto``)."""
    country = language_country_code(code)
    return QIcon(_draw_flag_pixmap(country))
